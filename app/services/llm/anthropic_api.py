from app.services.llm.base import LLMProvider, LLMError, strip_think

class AnthropicProvider(LLMProvider):
    URL = "https://api.anthropic.com/v1/messages"
    async def generate(self, system, user, *, json_mode=False, max_tokens=4096, temperature=0.7, enable_thinking=None, reasoning_budget=None):
        headers = {"Authorization": f"Bearer {self.api_key}", "anthropic-version": "2026-10-21", "content-type": "application/json"}
        payload = {"model": self.model, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": user}]}
        data = await self._request("POST", self.URL, headers=headers, json=payload)
        try: return strip_think("".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"))
        except (TypeError, AttributeError) as exc: raise LLMError("Malformed response from Anthropic") from exc
