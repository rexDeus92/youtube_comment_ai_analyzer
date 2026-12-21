import asyncio
import csv
import io
import json
import logging
from datetime import datetime
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse, Response
from app.database import database
from app.models.schemas import AnalyzeRequest, ChatRequest
from app.services.analyzer_service import analyze, chat
from app.services.youtube_service import YouTubeService, YouTubeError, fetch_cache_metadata
from app.config import settings
from app.services.llm.base import LLMError

router = APIRouter(prefix="/api", tags=["analysis"])
logger = logging.getLogger(__name__)

def _youtube_key(value: str = "") -> str | None:
    return (value or settings.youtube_api_key or "").strip() or None

def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")

def _redact(message: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            message = message.replace(secret, "[REDACTED]")
    return message

@router.post("/analyze")
async def analyze_stream(req: AnalyzeRequest):
    async def events():
        queue: asyncio.Queue = asyncio.Queue()
        async def progress(event): await queue.put(event)
        async def work():
            try:
                await queue.put({"event":"fetching","stage":"fetching","log_message":"Fetching video details and comment threads…","timestamp":_stamp(),"meta":{}})
                comments = req.comments
                video = await database.get_video(req.video_id)
                if not comments:
                    if req.use_cache and database.cache_is_sufficient(video, req.order, req.max_comments):
                        comments = await database.get_comments(req.video_id, req.max_comments)
                        if comments:
                            await queue.put({"event":"youtube_cache_hit","stage":"youtube_cache_hit","log_message":f"Loaded {len(comments)} comments from the local SQLite cache.","timestamp":_stamp(),"meta":{"count":len(comments)}})
                    elif req.use_cache and video and video.get("comment_count"):
                        await queue.put({
                            "event": "youtube_cache_stale", "stage": "youtube_cache_stale",
                            "log_message": (
                                f"Cached comments ({video.get('comment_count')}) do not cover the requested "
                                f"{req.max_comments if req.max_comments is not None else 'all'} for this sort order; "
                                "fetching fresh comments…"
                            ),
                            "timestamp": _stamp(), "meta": {"cached": video.get("comment_count"), "requested": req.max_comments},
                        })
                    if not comments:
                        video_model, comments = await YouTubeService().fetch(
                            req.video_id,
                            _youtube_key(req.youtube_api_key),
                            req.max_comments,
                            req.order,
                            on_progress=progress,
                            proxy=req.proxy or None,
                            cookies_from_browser=req.cookies_from_browser or None,
                        )
                        video = video_model.model_dump()
                        await database.save_video_comments(
                            video, [c.model_dump() for c in comments],
                            **fetch_cache_metadata(req.max_comments, req.order, comments),
                        )
                if video is None: video = {"video_id":req.video_id,"title":"","channel_title":"","description":""}
                map_llm = req.map_llm
                if map_llm is None and req.map_model:
                    map_llm = req.llm.model_copy(update={"model": req.map_model})
                result = await analyze(
                    req.video_id, comments, video, req.llm,
                    goal=req.goal, goal_preset=req.goal_preset, language=req.language,
                    map_llm=map_llm, filter_spam=req.filter_spam, progress=progress,
                )
                # `complete` is emitted by analyzer, result returned for redundant-safe completion semantics.
            except (YouTubeError, LLMError, ValueError) as exc:
                logger.warning("Analysis failed for %s: %s: %s", req.video_id, type(exc).__name__, exc)
                message = _redact(
                    str(exc),
                    req.youtube_api_key,
                    req.llm.api_key,
                    req.map_llm.api_key if req.map_llm else "",
                )
                await queue.put({"event":"error","stage":"error","log_message":message,"message":message,"timestamp":_stamp(),"meta":{"error_type":type(exc).__name__}})
            except Exception as exc:
                # Never hide the real cause: keep the full traceback in the server
                # log and forward a readable, type-tagged message to the UI.
                logger.exception("Analysis crashed for video %s", req.video_id)
                message = _redact(
                    f"Error ({type(exc).__name__}): {exc}",
                    req.youtube_api_key,
                    req.llm.api_key,
                    req.map_llm.api_key if req.map_llm else "",
                )
                await queue.put({"event":"error","stage":"error","log_message":message,"message":message,"timestamp":_stamp(),"meta":{"error_type":type(exc).__name__}})
            finally: await queue.put(None)
        task = asyncio.create_task(work())
        try:
            while True:
                event = await queue.get()
                if event is None: break
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@router.post("/chat")
async def chat_route(req: ChatRequest):
    try: return await chat(req.video_id, req.question, req.llm, req.analysis_id)
    except LLMError as exc:
        message = str(exc).replace(req.llm.api_key, "[REDACTED]") if req.llm.api_key else str(exc)
        raise HTTPException(exc.status_code, detail=message) from None

@router.get("/export/{item_id}")
async def export(item_id: str, format: str = "md"):
    if format == "md":
        record = await database.get_analysis(item_id)
        if not record: raise HTTPException(404, "Analysis not found")
        return Response(record["report"], media_type="text/markdown; charset=utf-8", headers={"Content-Disposition":f'attachment; filename="analysis-{item_id}.md"'})
    if format == "csv":
        comments = await database.get_comments(item_id)
        if not comments: raise HTTPException(404, "No cached comments found")
        output = io.StringIO(newline="")
        writer = csv.writer(output); writer.writerow(["author","likes","date","text"])
        for c in comments: writer.writerow([c["author"],c["likes"],c["published_at"],c["text"]])
        content = "\ufeff" + output.getvalue()
        return Response(content, media_type="text/csv; charset=utf-8", headers={"Content-Disposition":f'attachment; filename="comments-{item_id}.csv"'})
    raise HTTPException(400, "format must be md or csv")
