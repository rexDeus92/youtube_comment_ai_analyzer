from fastapi import APIRouter, HTTPException
from app.config import settings
from app.database import database
from app.models.schemas import FetchRequest, CachedRequest, VideoInfoRequest
from app.services.youtube_service import YouTubeService, YouTubeError, parse_video_id, thumbnail_url, fetch_cache_metadata

router = APIRouter(prefix="/api/youtube", tags=["youtube"])

def _key(api_key: str = "") -> str | None:
    """Official API stays optional; empty means the keyless scraper is used."""
    return (api_key or settings.youtube_api_key or "").strip() or None


def _redact(message: str, key: str | None) -> str:
    return message.replace(key, "[REDACTED]") if key else message


@router.post("/info")
async def info(req: VideoInfoRequest):
    """Metadata for the chat video card — works without any API key."""
    try:
        video_id = parse_video_id(req.url)
    except YouTubeError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from None
    key = _key(req.api_key)
    cached = await database.get_video(video_id)
    analysis = await database.get_latest_analysis(video_id)
    if cached and cached.get("title"):
        return {
            "video": {
                "video_id": video_id,
                "title": cached["title"],
                "channel_title": cached.get("channel_title", ""),
                "description": cached.get("description", ""),
                "thumbnail": thumbnail_url(video_id),
            },
            "cached": True,
            "comment_count": await database.count_comments(video_id),
            "analysis": analysis,
        }
    try:
        video = await YouTubeService().info(
            req.url, key, req.proxy or None, req.cookies_from_browser or None
        )
    except YouTubeError as exc:
        raise HTTPException(exc.status_code, detail=_redact(str(exc), key)) from None
    return {
        "video": video.model_dump(),
        "cached": False,
        "comment_count": await database.count_comments(video_id),
        "analysis": analysis,
    }


@router.post("/fetch")
async def fetch(req: FetchRequest):
    key = _key(req.api_key)
    try:
        video_id = parse_video_id(req.url)
    except YouTubeError as exc:
        raise HTTPException(exc.status_code, detail=_redact(str(exc), key)) from None
    if req.use_cache:
        video = await database.get_video(video_id)
        if database.cache_is_sufficient(video, req.order, req.max_comments):
            comments = await database.get_comments(video_id, req.max_comments)
            if comments:
                return {"video": video, "comments": comments, "cached": True}
    try:
        video, comments = await YouTubeService().fetch(
            req.url, key, req.max_comments, req.order,
            proxy=req.proxy or None, cookies_from_browser=req.cookies_from_browser or None,
        )
        await database.save_video_comments(
            video.model_dump(),
            [c.model_dump() for c in comments],
            **fetch_cache_metadata(req.max_comments, req.order, comments),
        )
        return {"video": video.model_dump(), "comments": [c.model_dump() for c in comments], "cached": False}
    except YouTubeError as exc:
        raise HTTPException(exc.status_code, detail=_redact(str(exc), key)) from None


@router.get("/history")
async def history(limit: int = 50):
    return {"videos": await database.list_videos(limit=max(1, min(limit, 200)))}


@router.get("/cached/{video_id}")
async def cached(video_id: str):
    video = await database.get_video(video_id)
    if not video: raise HTTPException(404, "No cached video found")
    return {
        "video": video,
        "comments": await database.get_comments(video_id),
        "analysis": await database.get_latest_analysis(video_id),
        "cached": True,
    }


@router.post("/cached")
async def cached_post(req: CachedRequest):
    video = await database.get_video(req.video_id)
    if not video: raise HTTPException(404, "No cached video found")
    return {
        "video": video,
        "comments": await database.get_comments(req.video_id, req.max_comments),
        "analysis": await database.get_latest_analysis(req.video_id),
        "cached": True,
    }
