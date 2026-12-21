"""Provider contract and safe response parsing."""
from abc import ABC, abstractmethod
import asyncio
import json
import re
from typing import Any
import httpx

# NVIDIA NIM can keep a generation alive for several minutes, but it also
# streams tokens continuously, so the per-read timeout only needs to cover the
# gap between chunks. 90s is generous for a healthy free-tier gateway while
# still failing a genuinely dead socket quickly. Connection setup and pool
# waits stay short so a dead endpoint fails fast.
HTTP_TIMEOUT = httpx.Timeout(connect=15.0, read=90.0, write=30.0, pool=15.0)
TRANSPORT_RETRY_DELAYS = (1.5, 3.0, 6.0)
TRANSPORT_ERRORS = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ConnectError,
    httpx.ReadTimeout,
    httpx.WriteError,
    httpx.PoolTimeout,
)


class LLMError(Exception):
    def __init__(self, message: str, status_code: int = 502): super().__init__(message); self.status_code = status_code

_THINK = re.compile(r"<think\b[^>]*>[\s\S]*?</think\s*>", re.I)
# Some Gemma 4 / Gemini builds expose their reasoning as a channel part:
# <|channel>thought ... <channel|>. It must never reach the report or JSON parser.
_THOUGHT_CHANNEL = re.compile(r"<\|?channel\|?>thought[\s\S]*?<\|?channel\|?>", re.I)
_ORPHAN_CHANNEL = re.compile(r"<\|?channel\|?>", re.I)
def strip_think(text: str) -> str:
    cleaned = _THINK.sub("", text)
    cleaned = _THOUGHT_CHANNEL.sub("", cleaned)
    cleaned = _ORPHAN_CHANNEL.sub("", cleaned)
    return re.sub(r"^\s*</think\s*>\s*", "", cleaned, flags=re.I).strip()

def extract_json(text: str) -> Any:
    cleaned = strip_think(text).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I)
    try: return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        if start < 0: raise ValueError("No JSON object found in model response")
        decoder = json.JSONDecoder()
        try: result, _ = decoder.raw_decode(cleaned[start:]); return result
        except json.JSONDecodeError as exc: raise ValueError("Invalid JSON in model response") from exc

class LLMProvider(ABC):
    def __init__(self, api_key: str = "", model: str = "", base_url: str | None = None, client: httpx.AsyncClient | None = None):
        self.api_key, self.model, self.base_url, self.client = api_key, model, base_url, client

    @abstractmethod
    async def generate(self, system: str, user: str, *, json_mode: bool = False, max_tokens: int = 4096, temperature: float = 0.7, enable_thinking: bool | None = None, reasoning_budget: int | None = None) -> str: ...

    def _new_client(self) -> httpx.AsyncClient:
        # http2=False keeps NIM's gateway from reusing a connection that it has
        # already torn down; each retry gets a clean HTTP/1.1 socket.
        return httpx.AsyncClient(timeout=HTTP_TIMEOUT, http2=False)

    def _redact(self, detail: str) -> str:
        if not detail: return ""
        for secret in (self.api_key, f"Bearer {self.api_key}" if self.api_key else ""):
            if secret: detail = detail.replace(secret, "[REDACTED]")
        detail = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~-]+", r"\1[REDACTED]", detail)
        return re.sub(r"(?i)(api[_ -]?key[=: ]+)[^\s,;]+", r"\1[REDACTED]", detail)

    def _response_error(self, response: httpx.Response) -> LLMError:
        # Never expose request headers or payload (which may contain credentials).
        try: detail = response.json().get("error", {}).get("message", "")
        except (ValueError, AttributeError, RuntimeError): detail = ""
        detail = self._redact(detail)
        return LLMError(f"LLM request failed ({response.status_code})" + (f": {detail}" if detail else ""), response.status_code)

    async def _request(self, method: str, url: str, **kwargs):
        client = self.client or self._new_client()
        owns_client = self.client is None
        try:
            response = None
            for attempt in range(len(TRANSPORT_RETRY_DELAYS) + 1):
                try:
                    response = await client.request(method, url, **kwargs)
                    break
                except TRANSPORT_ERRORS as exc:
                    if attempt >= len(TRANSPORT_RETRY_DELAYS):
                        raise LLMError(f"Could not reach the LLM endpoint ({exc.__class__.__name__})", 502) from exc
                    if owns_client:
                        try: await client.aclose()
                        except Exception: pass
                        client = self._new_client()
                    await asyncio.sleep(TRANSPORT_RETRY_DELAYS[attempt])
                except httpx.HTTPError as exc:
                    raise LLMError(f"Could not reach the LLM endpoint ({exc.__class__.__name__})", 502) from exc
            if response.is_error:
                raise self._response_error(response)
            try:
                return response.json()
            except ValueError as exc:
                raise LLMError("The LLM endpoint returned an invalid JSON response") from exc
        finally:
            if owns_client:
                try: await client.aclose()
                except Exception: pass

    async def list_models(self) -> list[str]: raise LLMError("Model listing is not supported by this provider", 400)
