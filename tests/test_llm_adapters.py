import httpx
import pytest
import json
from app.services.llm.openai_compat import OpenAICompatibleProvider
from app.services.llm.anthropic_api import AnthropicProvider
from app.services.llm.google_genai import GoogleGenAIProvider
from app.services.llm.base import strip_think, extract_json
from app.services.llm.factory import create_provider
from app.models.schemas import LLMConfig

@pytest.mark.parametrize("text,expected", [("<think>secret reasoning</think>{\"ok\":true}", '{"ok":true}'), ("</think> answer", "answer")])
def test_think_sanitization(text, expected): assert strip_think(text) == expected

def test_think_sanitization_strips_gemma_thought_channel():
    assert strip_think("<|channel>thought hidden reasoning<channel|>{\"ok\":true}") == '{"ok":true}'

def test_json_extractor_handles_fence_and_prefix(): assert extract_json('result: ```json\n{"a":1}\n```') == {"a":1}

def test_factory_uses_server_environment_key_when_browser_key_empty(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "server-side-key")
    provider = create_provider(LLMConfig(provider="openai", model="gpt-5-mini", api_key=""))
    assert provider.api_key == "server-side-key"

@pytest.mark.asyncio
async def test_nvidia_nemotron_map_disables_thinking_and_json_mode():
    captured = {}
    def handler(req):
        captured.update(__import__("json").loads(req.content))
        return httpx.Response(200, json={"choices":[{"message":{"content":"<think>hidden</think>{\"ok\":true}"}}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider("key", "nvidia/nemotron-3.5-lightning-30b-a3b", client=client, provider="nvidia_nim")
    result = await provider.generate("system", "prompt", json_mode=True, temperature=0, max_tokens=100)
    await client.aclose()
    assert captured["chat_template_kwargs"] == {"enable_thinking":False}
    assert captured["response_format"] == {"type":"json_object"}
    assert captured["stream"] is True
    assert "max_tokens" in captured and result == '{"ok":true}'


@pytest.mark.asyncio
async def test_nim_remote_protocol_error_retries_with_streaming(monkeypatch):
    import app.services.llm.openai_compat as openai_compat
    monkeypatch.setattr(openai_compat, "TRANSPORT_RETRY_DELAYS", (0.0, 0.0, 0.0))
    attempts = {"count": 0}
    payloads = []

    def handler(req):
        attempts["count"] += 1
        payloads.append(json.loads(req.content))
        if attempts["count"] == 1:
            raise httpx.RemoteProtocolError("gateway closed the connection")
        body = (
            'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"world"},"finish_reason":"stop"}]}\n\n'
            'data: [DONE]\n\n'
        ).encode()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider("key", "nvidia/nemotron-3.5-lightning-30b-a3b", client=client, provider="nvidia_nim")
    result = await provider.generate("system", "prompt", max_tokens=100)
    await client.aclose()

    assert attempts["count"] == 2
    assert result == "Hello world"
    assert all(item["stream"] is True for item in payloads)
    # Reasoning stays off by default for fast Nemotron Reduce reports.
    assert payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.asyncio
async def test_nim_incomplete_stream_is_discarded_and_retried(monkeypatch):
    import app.services.llm.openai_compat as openai_compat
    monkeypatch.setattr(openai_compat, "TRANSPORT_RETRY_DELAYS", (0.0, 0.0, 0.0))
    attempts = {"count": 0}

    def handler(req):
        attempts["count"] += 1
        if attempts["count"] == 1:
            body = b'data: {"choices":[{"delta":{"content":"partial answer"}}]}\n\n'
        else:
            body = (
                b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
                b'data: {"choices":[{"delta":{"content":"world"},"finish_reason":"stop"}]}\n\n'
                b'data: [DONE]\n\n'
            )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider("key", "nvidia/nemotron-3.5-lightning-30b-a3b", client=client, provider="nvidia_nim")
    result = await provider.generate("system", "prompt", max_tokens=100)
    await client.aclose()

    assert attempts["count"] == 2
    assert result == "Hello world"

@pytest.mark.asyncio
async def test_anthropic_payload_omits_sampling_parameters():
    captured = {}
    def handler(req):
        captured.update(__import__("json").loads(req.content)); captured["headers"] = dict(req.headers)
        return httpx.Response(200, json={"content":[{"type":"text","text":"ok"}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await AnthropicProvider("key", "claude-sonnet-5-5", client=client).generate("sys", "user", temperature=0)
    await client.aclose()
    assert result == "ok" and captured["system"] == "sys"
    assert not {"temperature","top_p","top_k"}.intersection(captured)
    assert captured["headers"]["anthropic-version"] == "2026-10-21"

@pytest.mark.asyncio
async def test_gemma_embeds_system_and_never_forces_json_mime():
    captured = {}
    def handler(req):
        captured.update(__import__("json").loads(req.content)); return httpx.Response(200, json={"candidates":[{"content":{"parts":[{"text":"ok"}]}}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await GoogleGenAIProvider("key", "gemma-3-27b-it", client=client).generate("SYS", "USER", json_mode=True)
    await client.aclose()
    assert result == "ok" and "systemInstruction" not in captured
    assert "responseMimeType" not in captured["generationConfig"]
    assert "[System Instructions]\nSYS" in captured["contents"][0]["parts"][0]["text"]

@pytest.mark.asyncio
async def test_gemma_4_skips_thought_parts_and_sets_minimal_thinking():
    captured = {}
    def handler(req):
        captured.update(__import__("json").loads(req.content))
        return httpx.Response(200, json={"candidates":[{"content":{"parts":[
            {"text": "the model's private monologue", "thought": True},
            {"text": '{"sentiment":{"positive":1,"neutral":0,"negative":0}}'},
        ]}}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await GoogleGenAIProvider("key", "gemma-4-26b-a4b-it", client=client).generate("SYS", "USER", json_mode=True)
    await client.aclose()
    assert result == '{"sentiment":{"positive":1,"neutral":0,"negative":0}}'
    assert captured["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert "thinkingBudget" not in captured["generationConfig"]
    assert "systemInstruction" not in captured  # Gemma still receives system text inline.

@pytest.mark.asyncio
async def test_gemini_json_batches_use_minimal_thinking():
    captured = {}
    def handler(req):
        captured.update(__import__("json").loads(req.content)); return httpx.Response(200, json={"candidates":[{"content":{"parts":[{"text":"{\"ok\":true}"}]}}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await GoogleGenAIProvider("key", "gemini-3.8-flash", client=client).generate("SYS", "USER", json_mode=True)
    await client.aclose()
    assert captured["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert captured["generationConfig"]["responseMimeType"] == "application/json"
