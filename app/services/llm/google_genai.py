from urllib.parse import quote
from app.services.llm.base import LLMProvider, LLMError, strip_think

class GoogleGenAIProvider(LLMProvider):
    BASE = "https://generativelanguage.googleapis.com/v1beta/models"
    async def generate(self, system, user, *, json_mode=False, max_tokens=4096, temperature=0.7, enable_thinking=None, reasoning_budget=None):
        gemma = "gemma" in self.model.lower()
        gemma4 = "gemma-4" in self.model.lower()
        contents = [{"role": "user", "parts": [{"text": f"[System Instructions]\n{system}\n\n[User Request]\n{user}" if gemma else user}]}]
        generation_config = {"maxOutputTokens": max_tokens, "temperature": temperature}
        # Gemma 4 ignores includeThoughts:false but honours thinkingLevel "MINIMAL".
        # JSON map batches on every Gemini/Gemma model use the same conservative setting
        # so reasoning tokens never consume the JSON output budget.
        # thinkingBudget is deliberately never sent to Gemma 4 (HTTP 400).
        if gemma4 or json_mode:
            generation_config["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        payload = {"contents": contents, "generationConfig": generation_config}
        if not gemma:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
            if json_mode: generation_config["responseMimeType"] = "application/json"
        data = await self._request("POST", f"{self.BASE}/{quote(self.model, safe='')}:generateContent", headers={"x-goog-api-key": self.api_key, "content-type": "application/json"}, json=payload)
        try:
            parts = data["candidates"][0]["content"]["parts"]
            # Thinking parts are surfaced with thought=True and must be discarded,
            # otherwise the UI/report receives the model's monologue.
            text = "".join(part.get("text", "") for part in parts if part.get("text") and not part.get("thought"))
            return strip_think(text)
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("Malformed response from Google Generative Language API") from exc
