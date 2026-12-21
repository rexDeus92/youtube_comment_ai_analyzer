"""Transparent Chat Completions adapter for OpenAI-compatible endpoints."""
import asyncio
import json
import re
import httpx
from app.services.llm.base import (
    LLMProvider,
    LLMError,
    strip_think,
    HTTP_TIMEOUT,
    TRANSPORT_ERRORS,
    TRANSPORT_RETRY_DELAYS,
)

DEFAULTS = {"openai": "https://api.openai.com/v1", "nvidia_nim": "https://integrate.api.nvidia.com/v1", "nvidia": "https://integrate.api.nvidia.com/v1", "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "alibaba": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "alibaba_qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "openrouter": "https://openrouter.ai/api/v1", "ollama": "http://localhost:11434/v1", "custom_openai": "http://localhost:11434/v1"}

class _IncompleteStream(Exception):
    """An SSE response closed before reporting a finish reason."""


class OpenAICompatibleProvider(LLMProvider):
    def __init__(self, *args, provider: str = "openai", **kwargs):
        super().__init__(*args, **kwargs); self.provider = provider
        self.base_url = (self.base_url or DEFAULTS.get(provider, DEFAULTS["custom_openai"])).rstrip("/")

    @staticmethod
    def _content_text(container) -> str:
        if not isinstance(container, dict): return ""
        content = container.get("content")
        if isinstance(content, str): return content
        if isinstance(content, list):
            return "".join(
                part.get("text", "") for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        return ""

    def _content_from_json(self, data) -> str:
        if not isinstance(data, dict) or not data.get("choices"):
            raise LLMError("Malformed response from compatible LLM")
        try:
            message = data["choices"][0].get("message") or {}
            return strip_think(self._content_text(message))
        except (AttributeError, IndexError, KeyError, TypeError) as exc:
            raise LLMError("Malformed response from compatible LLM") from exc

    def _stream_error(self, response: httpx.Response, body: str) -> LLMError:
        detail = ""
        try:
            error = json.loads(body).get("error") if body else None
            if isinstance(error, dict): detail = error.get("message") or error.get("detail") or ""
            elif error: detail = str(error)
        except (ValueError, TypeError, AttributeError):
            detail = (body or "").strip()[:300]
        detail = self._redact(detail)
        return LLMError(f"LLM request failed ({response.status_code})" + (f": {detail}" if detail else ""), response.status_code)

    async def _consume_stream(self, client: httpx.AsyncClient, url: str, headers: dict, payload: dict) -> str:
        text_parts: list[str] = []
        non_sse: list[str] = []
        finished = False
        async with client.stream("POST", url, headers=headers, json=payload, timeout=HTTP_TIMEOUT) as response:
            if response.is_error:
                body = (await response.aread()).decode("utf-8", "replace")
                raise self._stream_error(response, body)

            content_type = (response.headers.get("content-type") or "").lower()
            if "application/json" in content_type and "event-stream" not in content_type:
                body = await response.aread()
                try: data = json.loads(body)
                except (ValueError, TypeError) as exc:
                    raise LLMError("The LLM endpoint returned an invalid JSON response") from exc
                return self._content_from_json(data)

            async for raw_line in response.aiter_lines():
                line = raw_line.strip()
                if not line or line.startswith(":"): continue
                if line.startswith("event:"): continue
                if not line.startswith("data:"):
                    non_sse.append(line)
                    continue
                chunk_text = line[5:].strip()
                if chunk_text == "[DONE]":
                    finished = True
                    break
                try: chunk = json.loads(chunk_text)
                except (ValueError, TypeError): continue
                if not isinstance(chunk, dict): continue
                error = chunk.get("error")
                if error:
                    detail = error.get("message", "") if isinstance(error, dict) else str(error)
                    raise LLMError(f"LLM stream failed: {self._redact(detail)}", 502)
                for choice in chunk.get("choices") or []:
                    if not isinstance(choice, dict): continue
                    text_parts.append(self._content_text(choice.get("delta") or {}))
                    if choice.get("finish_reason"): finished = True

        if text_parts:
            if not finished: raise _IncompleteStream("Stream ended before finish_reason")
            return strip_think("".join(text_parts))
        if non_sse:
            try: data = json.loads("\n".join(non_sse))
            except (ValueError, TypeError) as exc:
                raise LLMError("The LLM endpoint returned an invalid streaming response") from exc
            return self._content_from_json(data)
        if not finished: raise _IncompleteStream("Stream produced no completion signal")
        return ""

    async def _stream_chat(self, url: str, headers: dict, payload: dict) -> str:
        client = self.client
        owns_client = client is None
        if owns_client: client = self._new_client()
        last_error: Exception | None = None
        try:
            for attempt in range(len(TRANSPORT_RETRY_DELAYS) + 1):
                attempt_headers = dict(headers)
                if attempt > 0: attempt_headers["Connection"] = "close"
                try:
                    return await self._consume_stream(client, url, attempt_headers, payload)
                except LLMError:
                    raise
                except (_IncompleteStream,) + TRANSPORT_ERRORS as exc:
                    last_error = exc
                    if attempt >= len(TRANSPORT_RETRY_DELAYS): break
                    if owns_client and isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError)):
                        try: await client.aclose()
                        except Exception: pass
                        client = self._new_client()
                    await asyncio.sleep(TRANSPORT_RETRY_DELAYS[attempt])
        finally:
            if owns_client:
                try: await client.aclose()
                except Exception: pass
        name = last_error.__class__.__name__ if last_error else "TransportError"
        raise LLMError(f"Could not reach the LLM endpoint ({name})", 502) from last_error

    async def generate(self, system, user, *, json_mode=False, max_tokens=4096, temperature=0.7, enable_thinking=None, reasoning_budget=None):
        if not self.model: raise LLMError("Model is required", 400)
        headers = {"Content-Type": "application/json"}
        if self.api_key: headers["Authorization"] = f"Bearer {self.api_key}"
        is_nim = self.provider in {"nvidia", "nvidia_nim"}
        is_nemotron = is_nim and "nemotron" in self.model.lower()
        is_openai = self.provider == "openai"
        reasoning_model = is_openai and bool(re.match(r"^(o[134]|gpt-[56])(?:[-.]|$)", self.model.lower()))
        payload = {"model": self.model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if is_openai:
            payload["max_completion_tokens"] = max_tokens
            if not reasoning_model: payload["temperature"] = temperature
        elif is_nim:
            payload["max_tokens"] = max_tokens
            payload["temperature"] = temperature
            if is_nemotron:
                # Nemotron 3/3.5 burns the whole token budget inside <think> when
                # reasoning is enabled. Keep it off by default for fast Reduce
                # reports; callers can explicitly turn it on.
                wants_thinking = bool(enable_thinking) if enable_thinking is not None else False
                if json_mode: wants_thinking = False
                payload["chat_template_kwargs"] = {"enable_thinking": wants_thinking}
                if wants_thinking and reasoning_budget is not None:
                    payload["reasoning_budget"] = reasoning_budget
        else:
            payload["max_tokens"] = max_tokens; payload["temperature"] = temperature
        if json_mode: payload["response_format"] = {"type": "json_object"}
        # Always stream internally: the NIM gateway closes idle non-streaming
        # sockets during long Reduce / Chat generations. Callers still receive
        # the fully assembled string.
        payload["stream"] = True
        url = f"{self.base_url}/chat/completions"
        try:
            return await self._stream_chat(url, headers, payload)
        except LLMError as exc:
            detail = str(exc).lower()
            if is_openai and exc.status_code == 400 and ("temperature" in detail or "max_tokens" in detail):
                retry = dict(payload)
                retry.pop("temperature", None)
                if "max_tokens" in detail:
                    retry.pop("max_completion_tokens", None); retry["max_tokens"] = max_tokens
                return await self._stream_chat(url, headers, retry)
            if exc.status_code == 400 and "stream" in detail:
                fallback = dict(payload); fallback.pop("stream", None)
                data = await self._request("POST", url, headers=headers, json=fallback)
                return self._content_from_json(data)
            raise

    async def list_models(self):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = await self._request("GET", f"{self.base_url}/models", headers=headers)
        models = [item.get("id", "") for item in data.get("data", []) if item.get("id")]
        if self.provider in {"nvidia", "nvidia_nim"}:
            models.sort(key=lambda name: ("nemotron" not in name.lower(), name.lower()))
        return models
