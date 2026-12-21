from fastapi import APIRouter, HTTPException
from app.config import settings
from app.models.schemas import TestYouTubeRequest, TestLLMRequest, ModelListRequest
from app.services.youtube_service import YouTubeService, YouTubeError
from app.services.llm.factory import create_provider
from app.services.llm.base import LLMError

router = APIRouter(prefix="/api", tags=["health"])
@router.get("/health")
async def health(): return {"status":"ok"}

@router.get("/config")
async def config():
    return {
        "youtube_key_configured": bool(settings.youtube_api_key),
        "providers_with_server_keys": settings.configured_providers,
    }

@router.post("/health/test-youtube")
async def test_youtube(req: TestYouTubeRequest):
    try: return {"success":await YouTubeService().test(req.api_key or settings.youtube_api_key, req.proxy or None)}
    except YouTubeError as exc:
        message = str(exc)
        key = req.api_key or settings.youtube_api_key
        if key: message = message.replace(key, "[REDACTED]")
        raise HTTPException(exc.status_code, detail=message) from None

@router.post("/health/test-llm")
async def test_llm(req: TestLLMRequest):
    try:
        provider = create_provider(req.llm)
        answer = await provider.generate("Reply with a short confirmation.", "Say: connection successful", max_tokens=32)
        return {"success":True,"response":answer}
    except LLMError as exc:
        message = str(exc).replace(req.llm.api_key, "[REDACTED]") if req.llm.api_key else str(exc)
        raise HTTPException(exc.status_code, detail=message) from None

@router.post("/models/list")
async def list_models(req: ModelListRequest):
    try:
        provider = create_provider({"provider":req.provider,"api_key":req.api_key,"base_url":req.base_url,"model":""})
        return {"models":await provider.list_models()}
    except LLMError as exc:
        message = str(exc).replace(req.api_key, "[REDACTED]") if req.api_key else str(exc)
        raise HTTPException(exc.status_code, detail=message) from None

@router.post("/providers/nvidia-nim/models")
async def list_nvidia_models(req: ModelListRequest):
    if req.provider not in {"nvidia", "nvidia_nim"}:
        raise HTTPException(400, detail="This endpoint only supports NVIDIA NIM")
    try:
        provider = create_provider({"provider":"nvidia_nim","api_key":req.api_key,"base_url":req.base_url,"model":""})
        return {"models":await provider.list_models()}
    except LLMError as exc:
        message = str(exc).replace(req.api_key, "[REDACTED]") if req.api_key else str(exc)
        raise HTTPException(exc.status_code, detail=message) from None
