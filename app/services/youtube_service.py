"""YouTube collection.

The official Data API v3 is used as an automatic fallback when the user
supplies an API key. Without a key — or when the scrapers fail — the service
falls back to a keyless pipeline:

* metadata      -> ``yt-dlp`` with a public ``oEmbed`` fallback
* comments      -> ``youtube-comment-downloader`` with ``yt-dlp`` as fallback

Both comment scrapers run in worker threads so the FastAPI event loop stays
responsive. Pagination/progress is reported through the shared ``on_progress``
callback without emitting duplicate log lines, and every scraper failure keeps
its original exception text (timeout, HTTP 403, bot-check, DNS, proxy errors)
so the UI can show what actually happened instead of a generic message.

Optional proxy and browser-cookie settings are supported for both scrapers.
When no explicit proxy is configured the standard ``HTTPS_PROXY`` /
``HTTP_PROXY`` / ``ALL_PROXY`` environment variables are picked up
automatically (``.env`` is loaded by ``app.config`` before this module runs).
"""
import asyncio
import logging
import os
import re
import ssl
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable
from urllib.parse import parse_qs, urlparse

import httpx

from app.models.schemas import Comment, Video

logger = logging.getLogger(__name__)

BASE = "https://www.googleapis.com/youtube/v3"
OEMBED = "https://www.youtube.com/oembed"
ProgressCallback = Callable[[dict], Awaitable[None]]

# Scrapers are slow and frequently throttled; give them room to answer.
SCRAPER_TIMEOUT = 60
OEMBED_TIMEOUT = 30
# A flaky VPN/DNS layer raises SSLError/SSLEOFError at random; retry the same
# request twice before falling back to the much slower yt-dlp path.
YCD_SSL_RETRIES = 2
YCD_SSL_RETRY_DELAY = 1.5
PROXY_ENV_VARS = (
    "HTTPS_PROXY", "https_proxy",
    "HTTP_PROXY", "http_proxy",
    "ALL_PROXY", "all_proxy",
)
COOKIE_BROWSERS = {
    "chrome", "edge", "firefox", "brave", "chromium", "opera", "safari", "vivaldi", "whale",
}

try:  # Optional dependency: the app still starts if it is missing.
    from youtube_comment_downloader import (
        SORT_BY_POPULAR,
        SORT_BY_RECENT,
        YoutubeCommentDownloader,
    )
except Exception:  # pragma: no cover - exercised only on broken installs
    SORT_BY_POPULAR = SORT_BY_RECENT = None
    YoutubeCommentDownloader = None

try:
    import yt_dlp
except Exception:  # pragma: no cover - exercised only on broken installs
    yt_dlp = None


async def _emit(on_progress: ProgressCallback | None, stage: str, message: str, **meta):
    """Send a timestamped pipeline event when a listener is attached."""
    if on_progress:
        await on_progress({
            "event": stage,
            "stage": stage,
            "log_message": message,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "meta": meta,
        })


class YouTubeError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def resolve_proxy(explicit: str | None = None) -> str | None:
    """Return the explicit proxy or the first configured environment proxy."""
    for candidate in (explicit, *(os.getenv(name) for name in PROXY_ENV_VARS)):
        value = (candidate or "").strip()
        if value:
            return value
    return None


def redact_proxy(text: str, proxy: str | None) -> str:
    """Hide ``user:password@`` credentials when a proxy URL appears in an error."""
    if not proxy or not text:
        return text
    match = re.match(r"^([a-z0-9+.-]+://)([^/@]+)@(.+)$", proxy, re.IGNORECASE)
    if not match:
        return text
    masked = f"{match.group(1)}***@{match.group(3)}"
    return text.replace(proxy, masked)


def describe_exception(exc: BaseException) -> str:
    """Keep the real error class and message so failures are diagnosable."""
    message = str(exc).strip()
    name = type(exc).__name__
    return f"{name}: {message}" if message else name


def describe_failure(exc: BaseException) -> str:
    """Use the plain message for our own errors, class + message for the rest."""
    return str(exc).strip() if isinstance(exc, YouTubeError) else describe_exception(exc)


def normalize_cookie_browser(value: str | None) -> str | None:
    """``none``/empty disables cookie extraction; unknown names are ignored."""
    browser = (value or "").strip().lower()
    if not browser or browser in {"none", "off", "no", "false"}:
        return None
    return browser if browser in COOKIE_BROWSERS else None


def parse_video_id(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"[\w-]{11}", value):
        return value
    parsed = urlparse(value if "://" in value else "https://" + value)
    host = parsed.netloc.lower().split(":")[0]
    video_id = ""
    if host in {"youtu.be", "www.youtu.be"}:
        video_id = parsed.path.strip("/").split("/")[0]
    elif host == "youtube.com" or host.endswith(".youtube.com"):
        if parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [""])[0]
        elif parsed.path.startswith(("/shorts/", "/live/", "/embed/")):
            parts = parsed.path.split("/")
            video_id = parts[2] if len(parts) > 2 else ""
    if not re.fullmatch(r"[\w-]{11}", video_id):
        raise YouTubeError("Invalid YouTube video URL or ID", 400)
    return video_id


def thumbnail_url(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def fetch_cache_metadata(max_comments: int | None, order: str, comments) -> dict:
    """Cache bookkeeping for a completed fetch.

    ``is_fully_fetched`` is true only when the scraper returned fewer comments
    than requested, i.e. the video has no more comments to download. This lets
    the routers keep a 500-comment cache from being served for a 2500 request
    while still reusing a genuinely complete small thread for any limit.
    """
    count = len(comments)
    return {
        "fetched_limit": max_comments,
        "sort_order": order or "relevance",
        "is_fully_fetched": max_comments is None or count < max_comments,
    }


def _compact_preview(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:65]


def _votes(value) -> int:
    """Parse like counts from every scraper format (``1,234``, ``1.2K``, ``"3"``)."""
    raw = str(value or "").strip().replace(",", "").replace("\u00a0", "").replace(" ", "")
    if not raw:
        return 0
    multiplier = 1
    suffix = raw[-1].upper()
    if suffix in {"K", "M", "B"}:
        multiplier = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[suffix]
        raw = raw[:-1]
    try:
        return max(0, int(float(raw) * multiplier))
    except ValueError:
        return 0


def _published(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value)
    if text.isdigit() and len(text) >= 9:
        try:
            return datetime.fromtimestamp(float(text), tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return text
    return text


def _comment_from_ycd(raw: dict, video_id: str) -> Comment:
    return Comment(
        comment_id=str(raw.get("cid") or raw.get("comment_id") or raw.get("id") or ""),
        video_id=video_id,
        author=str(raw.get("author") or ""),
        text=str(raw.get("text") or ""),
        likes=_votes(raw.get("votes") or raw.get("likes")),
        published_at=_published(raw.get("time_parsed") or raw.get("time") or raw.get("published_at")),
    )


def _comment_from_ytdlp(raw: dict, video_id: str) -> Comment:
    return Comment(
        comment_id=str(raw.get("id") or raw.get("comment_id") or ""),
        video_id=video_id,
        author=str(raw.get("author") or ""),
        text=str(raw.get("text") or ""),
        likes=_votes(raw.get("like_count") or raw.get("likes")),
        published_at=_published(raw.get("timestamp") or raw.get("published_at") or raw.get("_time_text")),
    )


def _is_transient_ssl_error(exc: Exception) -> bool:
    """True for TLS blips that are worth retrying (VPN/DNS hiccups)."""
    if isinstance(exc, (ssl.SSLError, ssl.SSLEOFError)):
        return True
    name = type(exc).__name__.lower()
    if "ssl" in name:
        return True
    text = str(exc).lower()
    return "ssleoferror" in text or "unexpected_eof" in text


def _configure_ycd_session(session, proxy: str | None, timeout: int = SCRAPER_TIMEOUT) -> dict:
    """Add proxy/timeout support to the library's ``requests.Session``.

    The upstream library creates its own session, calls ``session.get`` without
    a timeout and swallows some failures. We patch the session instance so
    every request has a timeout, transient TLS errors are retried, and the last
    HTTP status/error can be reported.
    """
    diagnostics: dict = {}
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    original_request = session.request

    def request(method, url, **kwargs):
        kwargs.setdefault("timeout", timeout)
        for attempt in range(YCD_SSL_RETRIES + 1):
            try:
                response = original_request(method, url, **kwargs)
            except Exception as exc:
                diagnostics["error"] = describe_exception(exc)
                if attempt < YCD_SSL_RETRIES and _is_transient_ssl_error(exc):
                    diagnostics["ssl_retry"] = attempt + 1
                    logger.warning(
                        "youtube-comment-downloader SSL error on %s (attempt %s/%s); retrying in %.1fs: %s",
                        method, attempt + 1, YCD_SSL_RETRIES + 1, YCD_SSL_RETRY_DELAY,
                        describe_exception(exc),
                    )
                    time.sleep(YCD_SSL_RETRY_DELAY)
                    continue
                raise
            diagnostics["status"] = response.status_code
            diagnostics["url"] = str(response.url)[:200]
            diagnostics.pop("error", None)
            return response
        raise YouTubeError("youtube-comment-downloader request failed after SSL retries", 502)

    session.request = request
    return diagnostics


def _ycd_collect(
    video_id: str,
    max_comments: int | None,
    order: str,
    on_page=None,
    proxy: str | None = None,
) -> list[dict]:
    """Blocking ``youtube-comment-downloader`` collector (run in a thread)."""
    if YoutubeCommentDownloader is None:
        raise YouTubeError(
            "Keyless scraping needs youtube-comment-downloader; run pip install -r requirements.txt",
            500,
        )
    downloader = YoutubeCommentDownloader()
    diagnostics = _configure_ycd_session(downloader.session, proxy)
    sort_by = SORT_BY_RECENT if order == "time" else SORT_BY_POPULAR
    items: list[dict] = []
    try:
        for raw in downloader.get_comments(video_id, sort_by=sort_by):
            if not isinstance(raw, dict):
                continue
            items.append(raw)
            if on_page and len(items) % 50 == 0:
                on_page(len(items), raw)
            if max_comments and len(items) >= max_comments:
                break
    except YouTubeError:
        raise
    except Exception as exc:
        raise YouTubeError(
            f"youtube-comment-downloader failed: {describe_exception(exc)}",
            502,
        ) from exc
    if not items:
        status = diagnostics.get("status")
        url = diagnostics.get("url", "")
        error = diagnostics.get("error")
        if error:
            detail = f"last request error: {error}"
        elif status and status >= 400:
            detail = f"last HTTP status {status}" + (f" from {url}" if url else "")
        elif status == 200:
            detail = "the page loaded but no comment data was present (comments disabled, age-restricted or bot-checked)"
        else:
            detail = "no comment data was returned"
        raise YouTubeError(f"youtube-comment-downloader returned 0 comments — {detail}", 502)
    return items[:max_comments] if max_comments else items


def _ytdlp_options(proxy: str | None, cookies_from_browser: str | None) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": SCRAPER_TIMEOUT,
        "retries": 3,
        "extractor_retries": 2,
        # Metadata-only extraction must not fail on missing video/audio formats.
        "ignore_no_formats_error": True,
    }
    if proxy:
        options["proxy"] = proxy
    browser = normalize_cookie_browser(cookies_from_browser)
    if browser:
        options["cookiesfrombrowser"] = (browser,)
    return options


def _ytdlp_extract(url: str, options: dict):
    """Run ``yt-dlp`` and retry once without cookies if the browser DB is locked."""
    if yt_dlp is None:
        raise YouTubeError("yt-dlp is not installed; run pip install -r requirements.txt", 500)
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False)
    except Exception as exc:
        has_cookies = bool(options.get("cookiesfrombrowser"))
        if has_cookies and "cookie" in str(exc).lower():
            retry_options = {key: value for key, value in options.items() if key != "cookiesfrombrowser"}
            try:
                with yt_dlp.YoutubeDL(retry_options) as ydl:
                    return ydl.extract_info(url, download=False)
            except Exception as retry_exc:
                exc = retry_exc
        raise YouTubeError(f"yt-dlp failed: {describe_exception(exc)}", 502) from exc


def _ytdlp_metadata(video_id: str, proxy: str | None = None, cookies_from_browser: str | None = None) -> dict:
    """Blocking ``yt-dlp`` metadata lookup (run in a thread)."""
    info = _ytdlp_extract(
        f"https://www.youtube.com/watch?v={video_id}",
        _ytdlp_options(proxy, cookies_from_browser),
    )
    if not info:
        raise YouTubeError("yt-dlp returned no video metadata", 404)
    return {
        "video_id": video_id,
        "title": info.get("title") or "",
        "channel_title": info.get("channel") or info.get("uploader") or "",
        "description": info.get("description") or "",
        "thumbnail": info.get("thumbnail") or thumbnail_url(video_id),
    }


def _ytdlp_collect(
    video_id: str,
    max_comments: int | None,
    order: str,
    proxy: str | None = None,
    cookies_from_browser: str | None = None,
) -> list[dict]:
    """Blocking ``yt-dlp`` comment collector used as the fallback scraper."""
    options = _ytdlp_options(proxy, cookies_from_browser)
    options["getcomments"] = True
    options["extractor_args"] = {
        "youtube": {
            "comment_sort": ["top" if order == "relevance" else "new"],
            "max_comments": [str(max_comments) if max_comments else "all"],
        }
    }
    info = _ytdlp_extract(f"https://www.youtube.com/watch?v={video_id}", options) or {}
    comments = info.get("comments") or []
    if not comments:
        raise YouTubeError(
            "yt-dlp extracted 0 comments (comments disabled, age-restricted or extraction blocked)",
            502,
        )
    return comments[:max_comments] if max_comments else comments


class YouTubeService:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client

    # ------------------------------------------------------------------ API
    async def _get(self, endpoint: str, params: dict, api_key: str):
        client = self.client or httpx.AsyncClient(timeout=30)
        try:
            try:
                response = await client.get(f"{BASE}/{endpoint}", params={**params, "key": api_key})
            except httpx.HTTPError as exc:
                raise YouTubeError(f"YouTube request failed ({exc.__class__.__name__})", 502) from exc
        finally:
            if self.client is None:
                await client.aclose()
        if response.is_error:
            try:
                payload = response.json().get("error", {})
            except (ValueError, AttributeError):
                payload = {}
            reason = next((e.get("reason", "") for e in payload.get("errors", [])), "")
            message = payload.get("message", "YouTube API request failed")
            if reason == "commentsDisabled":
                message = "Comments are disabled for this video"
            elif reason in {"quotaExceeded", "dailyLimitExceeded"}:
                message = "YouTube API quota exceeded"
            elif response.status_code == 404:
                message = "Video not found"
            raise YouTubeError(message, response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            raise YouTubeError("YouTube returned an invalid response", 502) from exc

    async def _metadata_api(self, video_id: str, api_key: str) -> Video:
        meta = await self._get("videos", {"part": "snippet,statistics", "id": video_id}, api_key)
        items = meta.get("items", [])
        if not items:
            raise YouTubeError("Video not found", 404)
        snippet = items[0].get("snippet", {})
        thumbnail = (
            (snippet.get("thumbnails") or {}).get("high", {}).get("url")
            or (snippet.get("thumbnails") or {}).get("default", {}).get("url")
            or thumbnail_url(video_id)
        )
        return Video(
            video_id=video_id,
            title=snippet.get("title", ""),
            channel_title=snippet.get("channelTitle", ""),
            description=snippet.get("description", ""),
            thumbnail=thumbnail,
        )

    async def _fetch_api(
        self,
        video_id: str,
        api_key: str,
        max_comments: int | None,
        order: str,
        on_progress: ProgressCallback | None,
    ):
        video = await self._metadata_api(video_id, api_key)
        await _emit(
            on_progress, "youtube_metadata",
            f"Found video: “{video.title}” ({video.channel_title})",
            video_id=video_id, title=video.title, channel=video.channel_title, source="youtube_api",
        )
        comments: list[Comment] = []
        token = None
        page = 0
        while max_comments is None or len(comments) < max_comments:
            params = {
                "part": "snippet,replies",
                "videoId": video_id,
                "maxResults": 100,
                "order": order,
                "textFormat": "plainText",
            }
            if token:
                params["pageToken"] = token
            data = await self._get("commentThreads", params, api_key)
            page += 1
            page_preview = ""
            for item in data.get("items", []):
                thread = item.get("snippet", {})
                top = thread.get("topLevelComment", {})
                s = top.get("snippet", {})
                if s:
                    comments.append(Comment(
                        comment_id=top.get("id", item.get("id", "")),
                        video_id=video_id,
                        author=s.get("authorDisplayName", ""),
                        text=s.get("textDisplay", ""),
                        likes=s.get("likeCount", 0),
                        published_at=s.get("publishedAt", ""),
                    ))
                    if not page_preview:
                        page_preview = _compact_preview(s.get("textDisplay", ""))
                if max_comments is None or len(comments) < max_comments:
                    for reply in item.get("replies", {}).get("comments", []):
                        reply_snippet = reply.get("snippet", {})
                        if reply_snippet:
                            comments.append(Comment(
                                comment_id=reply.get("id", ""),
                                video_id=video_id,
                                author=reply_snippet.get("authorDisplayName", ""),
                                text=reply_snippet.get("textDisplay", ""),
                                likes=reply_snippet.get("likeCount", 0),
                                published_at=reply_snippet.get("publishedAt", ""),
                            ))
                            if not page_preview:
                                page_preview = _compact_preview(reply_snippet.get("textDisplay", ""))
                        if max_comments is not None and len(comments) >= max_comments:
                            break
                if max_comments is not None and len(comments) >= max_comments:
                    break
            suffix = f" (example: “{page_preview}”)" if page_preview else ""
            await _emit(
                on_progress, "youtube_page",
                f"Downloaded {len(comments)} comments…{suffix}",
                page=page, fetched_count=len(comments), preview=page_preview, source="youtube_api",
            )
            token = data.get("nextPageToken")
            if not token or not data.get("items"):
                break
        await _emit(
            on_progress, "youtube_complete",
            f"Comment collection finished: {len(comments)} comments downloaded.",
            fetched_count=len(comments), source="youtube_api",
        )
        return video, comments

    # -------------------------------------------------------------- keyless
    async def _oembed_metadata(self, video_id: str, proxy: str | None = None) -> dict:
        client = self.client or httpx.AsyncClient(
            timeout=OEMBED_TIMEOUT,
            proxy=proxy,
            trust_env=True,
        )
        try:
            response = await client.get(
                OEMBED,
                params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
                headers={"User-Agent": "commentscope/1.0"},
            )
        except httpx.HTTPError as exc:
            raise YouTubeError(f"oEmbed request failed ({describe_exception(exc)})", 502) from exc
        finally:
            if self.client is None:
                await client.aclose()
        if response.is_error:
            raise YouTubeError(f"oEmbed returned HTTP {response.status_code}", response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise YouTubeError("YouTube returned an invalid oEmbed response", 502) from exc
        return {
            "video_id": video_id,
            "title": data.get("title") or "",
            "channel_title": data.get("author_name") or "",
            "description": "",
            "thumbnail": data.get("thumbnail_url") or thumbnail_url(video_id),
        }

    async def _metadata_keyless(
        self,
        video_id: str,
        proxy: str | None = None,
        cookies_from_browser: str | None = None,
    ) -> dict:
        """Fast oEmbed first, then yt-dlp, then a minimal card keyed by video id.

        oEmbed never triggers YouTube's bot-check, so it resolves the title and
        channel for the vast majority of videos without touching yt-dlp. If it
        fails we still return a usable card so comment scraping can proceed —
        ``youtube-comment-downloader`` frequently works even when yt-dlp asks
        for a sign-in.
        """
        errors: list[str] = []
        try:
            info = await self._oembed_metadata(video_id, proxy)
            if info.get("title"):
                return info
            errors.append("oEmbed returned no title")
        except Exception as exc:
            errors.append(f"oEmbed failed: {describe_failure(exc)}")
        try:
            info = await asyncio.to_thread(_ytdlp_metadata, video_id, proxy, cookies_from_browser)
            if info.get("title"):
                return info
            errors.append("yt-dlp returned no metadata")
        except Exception as exc:
            errors.append(describe_failure(exc))
        logger.warning("Metadata unavailable for %s: %s", video_id, " | ".join(errors))
        return {
            "video_id": video_id,
            "title": "",
            "channel_title": "",
            "description": "",
            "thumbnail": thumbnail_url(video_id),
        }

    async def _fetch_keyless(
        self,
        video_id: str,
        max_comments: int | None,
        order: str,
        on_progress: ProgressCallback | None,
        proxy: str | None,
        cookies_from_browser: str | None,
    ):
        info = await self._metadata_keyless(video_id, proxy, cookies_from_browser)
        video = Video(**info)
        if video.title:
            metadata_message = f"Found video: “{video.title}” ({video.channel_title})"
        else:
            metadata_message = (
                f"Video metadata unavailable — continuing with comments for {video_id}."
            )
        await _emit(
            on_progress, "youtube_metadata", metadata_message,
            video_id=video_id, title=video.title, channel=video.channel_title, source="keyless",
        )

        loop = asyncio.get_running_loop()

        def report_page(count: int, raw: dict):
            preview = _compact_preview(str(raw.get("text") or ""))
            future = asyncio.run_coroutine_threadsafe(
                _emit(
                    on_progress, "youtube_page",
                    f"Scraped {count} comments…" + (f" (example: “{preview}”)" if preview else ""),
                    fetched_count=count, preview=preview, source="youtube-comment-downloader",
                ),
                loop,
            )
            future.result(timeout=15)

        source = "youtube-comment-downloader"
        comments: list[Comment] = []
        ycd_error = ""
        try:
            raw = await asyncio.to_thread(_ycd_collect, video_id, max_comments, order, report_page, proxy)
            comments = [c for c in (_comment_from_ycd(item, video_id) for item in raw) if c.text.strip()]
            if not comments:
                raise YouTubeError("youtube-comment-downloader returned only empty comments", 502)
        except Exception as exc:
            ycd_error = redact_proxy(describe_failure(exc), proxy)
            logger.warning("youtube-comment-downloader failed for %s: %s", video_id, ycd_error)
            await _emit(
                on_progress, "youtube_fallback",
                f"youtube-comment-downloader failed — {ycd_error}. Retrying with yt-dlp…",
                reason=ycd_error,
            )
            try:
                raw = await asyncio.to_thread(
                    _ytdlp_collect, video_id, max_comments, order, proxy, cookies_from_browser
                )
                comments = [c for c in (_comment_from_ytdlp(item, video_id) for item in raw) if c.text.strip()]
                source = "yt-dlp"
                if not comments:
                    raise YouTubeError("yt-dlp returned only empty comments", 502)
            except Exception as fallback_error:
                ytdlp_error = redact_proxy(describe_failure(fallback_error), proxy)
                logger.warning("yt-dlp failed for %s: %s", video_id, ytdlp_error)
                message = (
                    "Could not download comments. "
                    f"youtube-comment-downloader: {ycd_error} | yt-dlp: {ytdlp_error}"
                )
                raise YouTubeError(message, 502) from fallback_error
            await _emit(
                on_progress, "youtube_page",
                f"Scraped {len(comments)} comments with yt-dlp…",
                fetched_count=len(comments), source=source,
            )

        await _emit(
            on_progress, "youtube_complete",
            f"Comment collection finished: {len(comments)} comments downloaded.",
            fetched_count=len(comments), source=source,
        )
        return video, comments

    # --------------------------------------------------------------- public
    async def fetch(
        self,
        url: str,
        api_key: str | None = None,
        max_comments: int | None = 2500,
        order: str = "relevance",
        on_progress: ProgressCallback | None = None,
        proxy: str | None = None,
        cookies_from_browser: str | None = None,
        *,
        prefer_api: bool = False,
    ):
        await _emit(on_progress, "youtube_connect", "Resolving the YouTube link and video metadata…")
        video_id = parse_video_id(url)
        key = (api_key or "").strip() or None
        resolved_proxy = resolve_proxy(proxy)
        if resolved_proxy:
            await _emit(
                on_progress, "youtube_proxy",
                f"Using proxy {redact_proxy(resolved_proxy, resolved_proxy)} for YouTube requests.",
                proxy=redact_proxy(resolved_proxy, resolved_proxy),
            )
        if key and prefer_api:
            return await self._fetch_api(video_id, key, max_comments, order, on_progress)
        try:
            return await self._fetch_keyless(
                video_id, max_comments, order, on_progress, resolved_proxy, cookies_from_browser
            )
        except YouTubeError as scraper_error:
            message = redact_proxy(str(scraper_error), resolved_proxy)
            logger.warning("YouTube scrapers failed for %s: %s", video_id, message)
            await _emit(
                on_progress, "youtube_scraper_failed",
                f"YouTube collection failed — {message}",
                error=message,
            )
            if key:
                logger.info("Falling back to the YouTube Data API for %s", video_id)
                await _emit(
                    on_progress, "youtube_api_fallback",
                    "Falling back to the YouTube Data API key that is configured in Settings…",
                )
                return await self._fetch_api(video_id, key, max_comments, order, on_progress)
            raise YouTubeError(message, 502) from None

    async def info(
        self,
        url: str,
        api_key: str | None = None,
        proxy: str | None = None,
        cookies_from_browser: str | None = None,
    ) -> Video:
        """Metadata-only lookup used by the chat UI before comments are fetched.

        Always returns a card: if neither oEmbed nor yt-dlp can resolve the
        title, a minimal video-id card is returned so comment scraping can
        still be attempted.
        """
        video_id = parse_video_id(url)
        key = (api_key or "").strip() or None
        resolved_proxy = resolve_proxy(proxy)
        info = await self._metadata_keyless(video_id, resolved_proxy, cookies_from_browser)
        if not info.get("title") and key:
            try:
                return await self._metadata_api(video_id, key)
            except YouTubeError as exc:
                logger.warning("YouTube API metadata failed for %s: %s", video_id, exc)
        return Video(**info)

    async def test(self, api_key: str | None = None, proxy: str | None = None):
        if (api_key or "").strip():
            data = await self._get("videos", {"part": "id", "id": "dQw4w9WgXcQ"}, api_key.strip())
            return bool(data.get("items"))
        info = await self._oembed_metadata("dQw4w9WgXcQ", resolve_proxy(proxy))
        return bool(info.get("title"))
