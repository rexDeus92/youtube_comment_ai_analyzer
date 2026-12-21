from app.config import settings
from app.models.schemas import LLMConfig
from app.services.llm.openai_compat import OpenAICompatibleProvider
from app.services.llm.anthropic_api import AnthropicProvider
from app.services.llm.google_genai import GoogleGenAIProvider
from app.services.llm.base import LLMError

def create_provider(config: LLMConfig | dict, *, model: str | None = None):
    cfg = config if isinstance(config, LLMConfig) else LLMConfig.model_validate(config)
    selected_model = model or cfg.model
    provider = cfg.provider.lower().replace("-", "_")
    aliases = {"alibaba_qwen": "qwen", "alibaba": "qwen", "nvidia": "nvidia_nim", "google": "google_genai", "gemini": "google_genai", "claude": "anthropic"}
    provider = aliases.get(provider, provider)
    args = dict(api_key=cfg.api_key or settings.provider_key(provider), model=selected_model, base_url=cfg.base_url)
    if provider in {"openai", "nvidia_nim", "qwen", "custom_openai", "ollama", "openrouter"}:
        if provider == "qwen" and not cfg.base_url: args["base_url"] = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
        if provider == "openrouter" and not cfg.base_url: args["base_url"] = "https://openrouter.ai/api/v1"
        if provider == "ollama" and not cfg.base_url: args["base_url"] = "http://localhost:11434/v1"
        return OpenAICompatibleProvider(**args, provider=provider)
    if provider == "anthropic": return AnthropicProvider(**args)
    if provider == "google_genai": return GoogleGenAIProvider(**args)
    raise LLMError(f"Unsupported LLM provider: {cfg.provider}", 400)
