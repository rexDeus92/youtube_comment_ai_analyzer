"""MCP server exposing the analyzer to AI agents (OpenCode, Claude, Cursor).

Run with ``python -m app.mcp_server``; the process speaks MCP JSON-RPC over
stdin/stdout. Nothing is ever written to stdout except protocol messages —
all diagnostics go to stderr.

The four tools are also plain async functions, which keeps them easy to test
and reusable from the CLI.
"""
from __future__ import annotations

import sys

from mcp.server.mcpserver import MCPServer

from app.database import database
from app.models.schemas import LLMConfig
from app.services.analyzer_service import analyze
from app.services.youtube_service import YouTubeError, YouTubeService, parse_video_id

mcp = MCPServer(
    name="youtube-comment-analyzer",
    title="YouTube Comment Analyzer",
    description="Fetch, search and analyze public YouTube comments without an API key.",
    version="1.0.0",
)

MAX_RETURNED_COMMENTS = 500


def _log(message: str) -> None:
    print(f"[youtube-comment-analyzer] {message}", file=sys.stderr, flush=True)


async def _ensure_database() -> None:
    await database.initialize()


async def _load_or_fetch_comments(
    url: str,
    max_comments: int | None,
    order: str,
    api_key: str,
    proxy: str = "",
    cookies_from_browser: str = "",
):
    """Return ``(video, comments, cached)`` using the local SQLite cache first."""
    await _ensure_database()
    video_id = parse_video_id(url)
    key = (api_key or "").strip() or None
    cached_video = await database.get_video(video_id)
    if cached_video:
        cached_comments = await database.get_comments(video_id, max_comments)
        if cached_comments:
            return cached_video, cached_comments, True
    video, comments = await YouTubeService().fetch(
        url, key, max_comments, order,
        proxy=proxy or None, cookies_from_browser=cookies_from_browser or None,
    )
    video_payload = video.model_dump()
    comment_payload = [comment.model_dump() for comment in comments]
    await database.save_video_comments(video_payload, comment_payload)
    return video_payload, comment_payload, False


def _public_comment(comment: dict) -> dict:
    return {
        "comment_id": comment.get("comment_id", ""),
        "author": comment.get("author", ""),
        "text": comment.get("text", ""),
        "likes": comment.get("likes", 0),
        "published_at": comment.get("published_at", ""),
    }


async def get_youtube_video_info(
    url: str,
    api_key: str = "",
    proxy: str = "",
    cookies_from_browser: str = "",
) -> dict:
    """Resolve a YouTube URL to its video id, title, channel and thumbnail."""
    await _ensure_database()
    video = await YouTubeService().info(
        url,
        (api_key or "").strip() or None,
        proxy=proxy or None,
        cookies_from_browser=cookies_from_browser or None,
    )
    video_id = video.video_id
    return {
        **video.model_dump(),
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "cached_comment_count": await database.count_comments(video_id),
    }


async def fetch_youtube_comments(
    url: str,
    max_comments: int = 2500,
    order: str = "relevance",
    api_key: str = "",
    include_comments: bool = False,
    proxy: str = "",
    cookies_from_browser: str = "",
) -> dict:
    """Fetch public comments (keyless by default) and cache them in SQLite.

    Set ``include_comments`` to true to receive the comment text as well; the
    payload is capped to keep MCP responses small.
    """
    video, comments, cached = await _load_or_fetch_comments(
        url, max_comments or None, order, api_key, proxy, cookies_from_browser
    )
    payload = {
        "video": video,
        "comment_count": len(comments),
        "cached": cached,
        "sample": [_public_comment(comment) for comment in comments[:20]],
    }
    if include_comments:
        payload["comments"] = [_public_comment(comment) for comment in comments[:MAX_RETURNED_COMMENTS]]
    return payload


async def search_cached_comments(video_id: str, query: str = "", limit: int = 20) -> dict:
    """Search comments already cached for a video (keyword ranking, newest as fallback)."""
    await _ensure_database()
    try:
        video_id = parse_video_id(video_id)
    except YouTubeError:
        pass
    comments = await database.get_comments(video_id)
    if not comments:
        return {"video_id": video_id, "found": 0, "comments": [], "cached": False}
    terms = [word.casefold() for word in str(query).split() if len(word) > 1]
    if terms:
        ranked = sorted(
            comments,
            key=lambda item: sum(term in str(item.get("text", "")).casefold() for term in terms),
            reverse=True,
        )
        matches = [item for item in ranked if any(term in str(item.get("text", "")).casefold() for term in terms)]
        comments = matches or ranked
    limit = max(1, min(int(limit or 20), 200))
    return {
        "video_id": video_id,
        "query": query,
        "found": len(comments),
        "cached": True,
        "comments": [_public_comment(comment) for comment in comments[:limit]],
    }


async def analyze_youtube_comments(
    url: str,
    provider: str,
    model: str,
    api_key: str = "",
    goal_preset: str = "general",
    language: str = "auto",
    max_comments: int = 2500,
    order: str = "relevance",
    filter_spam: bool = True,
    enable_thinking: bool = False,
    map_model: str = "",
    proxy: str = "",
    cookies_from_browser: str = "",
) -> dict:
    """Run the map/reduce analysis and return the Markdown report plus JSON summary.

    ``provider`` accepts openai, nvidia_nim, anthropic, google_genai,
    alibaba_qwen or custom_openai. Server-side environment keys are used when
    ``api_key`` is empty.
    """
    await _ensure_database()
    video, comments, cached = await _load_or_fetch_comments(
        url, max_comments or None, order, api_key, proxy, cookies_from_browser
    )
    llm = LLMConfig(
        provider=provider,
        model=model,
        api_key=api_key,
        enable_thinking=bool(enable_thinking),
    )
    map_llm = llm.model_copy(update={"model": map_model, "enable_thinking": False}) if map_model else None
    result = await analyze(
        video.get("video_id", ""),
        comments,
        video,
        llm,
        goal_preset=goal_preset,
        language=language,
        map_llm=map_llm,
        filter_spam=filter_spam,
    )
    return {
        "analysis_id": result["analysis_id"],
        "video": video,
        "model": result["model"],
        "cached_comments": cached,
        "report": result["report"],
        "summary": result["summary"],
    }


for _tool in (
    get_youtube_video_info,
    fetch_youtube_comments,
    search_cached_comments,
    analyze_youtube_comments,
):
    mcp.add_tool(_tool)


def main() -> None:
    _log("starting MCP server over stdio")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
