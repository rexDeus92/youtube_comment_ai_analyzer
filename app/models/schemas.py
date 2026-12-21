from typing import Literal
from pydantic import BaseModel, Field, ConfigDict

class Video(BaseModel):
    video_id: str
    title: str = ""
    channel_title: str = ""
    description: str = ""
    thumbnail: str = ""

class Comment(BaseModel):
    comment_id: str
    video_id: str
    author: str = ""
    text: str
    likes: int = 0
    published_at: str = ""

class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    provider: str = "openai"
    api_key: str = ""
    model: str = "gpt-5-mini"
    base_url: str | None = None
    enable_thinking: bool = False
    reasoning_budget: int | None = None

class FetchRequest(BaseModel):
    url: str
    api_key: str = ""
    max_comments: int | None = Field(default=2500, ge=1, le=10000)
    order: Literal["relevance", "time"] = "relevance"
    use_cache: bool = True
    proxy: str = ""
    cookies_from_browser: str = ""

class VideoInfoRequest(BaseModel):
    url: str
    api_key: str = ""
    max_comments: int | None = Field(default=2500, ge=1, le=10000)
    proxy: str = ""
    cookies_from_browser: str = ""

class AnalyzeRequest(BaseModel):
    video_id: str
    comments: list[Comment] | None = None
    youtube_api_key: str = ""
    llm: LLMConfig
    goal: str = "General audience sentiment and summary"
    goal_preset: str = ""
    language: str = "auto"
    max_comments: int | None = Field(default=2500, ge=1, le=10000)
    order: Literal["relevance", "time"] = "relevance"
    filter_spam: bool = False
    use_cache: bool = True
    map_model: str | None = None
    map_llm: LLMConfig | None = None
    proxy: str = ""
    cookies_from_browser: str = ""

class ChatRequest(BaseModel):
    video_id: str
    question: str
    llm: LLMConfig
    analysis_id: str | None = None

class TestYouTubeRequest(BaseModel):
    api_key: str = ""
    url: str | None = None
    proxy: str = ""

class TestLLMRequest(BaseModel):
    llm: LLMConfig

class ModelListRequest(BaseModel):
    provider: str = "custom_openai"
    api_key: str = ""
    base_url: str | None = None

class CachedRequest(BaseModel):
    video_id: str
    max_comments: int | None = Field(default=None, ge=1, le=10000)
