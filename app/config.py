"""Environment-backed application settings."""
from functools import lru_cache
import os
from dotenv import load_dotenv

load_dotenv()

PROVIDER_ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "nvidia_nim": "NVIDIA_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "google": "GEMINI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "google_genai": "GEMINI_API_KEY",
    "alibaba": "DASHSCOPE_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
}

class Settings:
    youtube_api_key: str = os.getenv("YOUTUBE_API_KEY", "")
    database_path: str = os.getenv("DATABASE_PATH", "./youtube_analyzer.db")
    host: str = os.getenv("HOST", "127.0.0.1")
    port: int = int(os.getenv("PORT", "8050"))

    def provider_key(self, provider: str) -> str:
        env_name = PROVIDER_ENV_KEYS.get(provider.lower().replace("-", "_"), "")
        return os.getenv(env_name, "") if env_name else ""

    @property
    def configured_providers(self) -> list[str]:
        return [provider for provider in ("openai", "nvidia_nim", "anthropic", "google", "alibaba") if self.provider_key(provider)]

@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
