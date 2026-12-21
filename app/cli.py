"""Command-line interface for the YouTube comment analyzer.

Examples::

    python -m app.cli fetch https://youtu.be/VIDEOID --max-comments 200
    python -m app.cli analyze URL --provider nvidia_nim \\
        --model nvidia/nemotron-3.5-lightning-30b-a3b --goal-preset critique
    python -m app.cli search VIDEOID --query "audio" --format md

Designed for scripts and AI agents: ``--format json`` (default) is stable and
``--format md`` prints a human-readable Markdown document.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Sequence

from app.database import database
from app.models.schemas import LLMConfig
from app.services.analyzer_service import analyze
from app.services.youtube_service import YouTubeService, parse_video_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Fetch and analyze public YouTube comments without an API key.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    fetch = subparsers.add_parser("fetch", help="Download and cache comments")
    fetch.add_argument("url", help="YouTube URL or 11-character video id")
    fetch.add_argument("--max-comments", type=int, default=2500)
    fetch.add_argument("--order", choices=["relevance", "time"], default="relevance")
    fetch.add_argument("--youtube-api-key", default="", help="Optional official YouTube Data API key")
    fetch.add_argument("--proxy", default="", help="Optional proxy URL for the scraper")
    fetch.add_argument("--cookies", dest="cookies_from_browser", default="",
                       help="Browser cookies for yt-dlp: chrome, edge, firefox, none")
    fetch.add_argument("--format", choices=["json", "md"], default="json")

    analyze_cmd = subparsers.add_parser("analyze", help="Run the map/reduce analysis")
    analyze_cmd.add_argument("url", help="YouTube URL or 11-character video id")
    analyze_cmd.add_argument("--provider", default="nvidia_nim")
    analyze_cmd.add_argument("--model", required=True)
    analyze_cmd.add_argument("--api-key", default="", help="LLM API key (server .env keys work too)")
    analyze_cmd.add_argument("--base-url", default=None)
    analyze_cmd.add_argument("--goal-preset", default="general",
                             choices=["general", "critique", "questions", "controversy", "ideas", "custom"])
    analyze_cmd.add_argument("--goal", default="", help="Custom analysis prompt")
    analyze_cmd.add_argument("--language", default="auto", help="auto, ru, en or a language name")
    analyze_cmd.add_argument("--max-comments", type=int, default=2500)
    analyze_cmd.add_argument("--order", choices=["relevance", "time"], default="relevance")
    analyze_cmd.add_argument("--map-model", default="")
    analyze_cmd.add_argument("--enable-thinking", action="store_true")
    analyze_cmd.add_argument("--proxy", default="", help="Optional proxy URL for the scraper")
    analyze_cmd.add_argument("--cookies", dest="cookies_from_browser", default="",
                             help="Browser cookies for yt-dlp: chrome, edge, firefox, none")
    analyze_cmd.add_argument("--no-spam-filter", action="store_true")
    analyze_cmd.add_argument("--format", choices=["json", "md"], default="json")

    search = subparsers.add_parser("search", help="Search comments already cached locally")
    search.add_argument("video_id", help="Video id or YouTube URL")
    search.add_argument("--query", default="")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--format", choices=["json", "md"], default="json")
    return parser


def _comment_line(comment: dict) -> str:
    likes = comment.get("likes", 0)
    author = comment.get("author") or "unknown"
    text = " ".join(str(comment.get("text", "")).split())
    return f"- **{author}** ({likes} likes): {text}"


def _render(payload: dict, fmt: str, query: str = "") -> str:
    if fmt == "json":
        return json.dumps(payload, ensure_ascii=False, indent=2)
    if "report" in payload:
        return payload["report"]
    if "comments" in payload:
        video = payload.get("video") or {}
        heading = video.get("title") or payload.get("video_id") or "Comments"
        body = "\n".join(_comment_line(comment) for comment in payload["comments"]) or "_No comments found._"
        prefix = f"### {heading}\n\n" if heading else ""
        if query:
            prefix += f"Query: **{query}**\n\n"
        return f"{prefix}{body}"
    video = payload.get("video") or {}
    lines = [
        f"# {video.get('title') or payload.get('title') or 'Video'}",
        f"Channel: {video.get('channel_title', '')}",
        f"Video id: {video.get('video_id', '')}",
        f"Comments: {payload.get('comment_count', 0)}",
    ]
    if payload.get("sample"):
        lines.append("")
        lines.extend(_comment_line(comment) for comment in payload["sample"])
    return "\n".join(lines)


async def _run_fetch(args) -> dict:
    await database.initialize()
    video_id = parse_video_id(args.url)
    cached_video = await database.get_video(video_id)
    if cached_video:
        comments = await database.get_comments(video_id, args.max_comments)
        if comments:
            return {"video": cached_video, "comments": comments, "comment_count": len(comments), "cached": True}
    video, comments = await YouTubeService().fetch(
        args.url, args.youtube_api_key or None, args.max_comments, args.order,
        proxy=args.proxy or None, cookies_from_browser=args.cookies_from_browser or None,
    )
    payload = [comment.model_dump() for comment in comments]
    await database.save_video_comments(video.model_dump(), payload)
    return {"video": video.model_dump(), "comments": payload, "comment_count": len(payload), "cached": False}


async def _run_analyze(args) -> dict:
    await database.initialize()
    video_id = parse_video_id(args.url)
    cached_video = await database.get_video(video_id)
    comments = await database.get_comments(video_id, args.max_comments) if cached_video else []
    if comments:
        video = cached_video
    else:
        video_model, comments = await YouTubeService().fetch(
            args.url, None, args.max_comments, args.order,
            proxy=args.proxy or None, cookies_from_browser=args.cookies_from_browser or None,
        )
        video = video_model.model_dump()
        await database.save_video_comments(video, [comment.model_dump() for comment in comments])
    llm = LLMConfig(
        provider=args.provider,
        model=args.model,
        api_key=args.api_key,
        base_url=args.base_url,
        enable_thinking=bool(args.enable_thinking),
    )
    map_llm = llm.model_copy(update={"model": args.map_model, "enable_thinking": False}) if args.map_model else None
    result = await analyze(
        video_id,
        comments,
        video,
        llm,
        goal=args.goal or "General audience sentiment and summary",
        goal_preset=args.goal_preset,
        language=args.language,
        map_llm=map_llm,
        filter_spam=not args.no_spam_filter,
    )
    return {**result, "video": video}


async def _run_search(args) -> dict:
    await database.initialize()
    try:
        video_id = parse_video_id(args.video_id)
    except Exception:
        video_id = args.video_id
    comments = await database.get_comments(video_id)
    terms = [word.casefold() for word in args.query.split() if len(word) > 1]
    if terms:
        ranked = sorted(
            comments,
            key=lambda item: sum(term in str(item.get("text", "")).casefold() for term in terms),
            reverse=True,
        )
        comments = [item for item in ranked if any(term in str(item.get("text", "")).casefold() for term in terms)]
    limit = max(1, args.limit)
    return {
        "video_id": video_id,
        "query": args.query,
        "found": len(comments),
        "comments": comments[:limit],
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    runner = {"fetch": _run_fetch, "analyze": _run_analyze, "search": _run_search}[args.command]
    try:
        payload = asyncio.run(runner(args))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(_render(payload, args.format, query=getattr(args, "query", "")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
