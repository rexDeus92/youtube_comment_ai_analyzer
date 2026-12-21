import types

import httpx
import pytest

import app.services.youtube_service as youtube_service
from app.models.schemas import Comment, Video
from app.services.youtube_service import (
    YouTubeError,
    YouTubeService,
    _configure_ycd_session,
    _ytdlp_options,
    parse_video_id,
    resolve_proxy,
)


@pytest.mark.parametrize("url", ["abcdefghijk", "https://www.youtube.com/watch?v=abcdefghijk", "https://youtu.be/abcdefghijk", "https://youtube.com/shorts/abcdefghijk", "https://youtube.com/live/abcdefghijk"])
def test_parse_video_ids(url): assert parse_video_id(url) == "abcdefghijk"

def test_rejects_invalid_url():
    with pytest.raises(YouTubeError): parse_video_id("https://youtube.com/channel/foo")

@pytest.mark.asyncio
async def test_fetch_metadata_comments_and_pagination():
    requests = []
    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/videos"):
            return httpx.Response(200, json={"items":[{"snippet":{"title":"Title","channelTitle":"Channel","description":"Description"}}]})
        if request.url.params.get("pageToken"):
            return httpx.Response(200, json={"items":[]})
        return httpx.Response(200, json={"items":[{"snippet":{"topLevelComment":{"id":"c1","snippet":{"textDisplay":"hello","authorDisplayName":"A","likeCount":3,"publishedAt":"2026-01-01"}}}}],"nextPageToken":"next"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    video, comments = await YouTubeService(client).fetch("abcdefghijk", "secret", 200, "time", prefer_api=True)
    await client.aclose()
    assert video.title == "Title" and len(comments) == 1 and comments[0].text == "hello"
    assert requests[0].url.params["part"] == "snippet,statistics"
    assert requests[1].url.params["order"] == "time" and requests[1].url.params["maxResults"] == "100"
    assert requests[2].url.params["pageToken"] == "next"

@pytest.mark.asyncio
async def test_comments_disabled_maps_to_clear_error():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(403, json={"error":{"message":"Forbidden","errors":[{"reason":"commentsDisabled"}]}})))
    service = YouTubeService(client)
    with pytest.raises(YouTubeError, match="Comments are disabled"):
        await service._get("commentThreads", {}, "secret")
    await client.aclose()

@pytest.mark.asyncio
async def test_fetch_emits_granular_progress_events():
    def handler(request):
        if request.url.path.endswith("/videos"):
            return httpx.Response(200, json={"items":[{"snippet":{"title":"Title","channelTitle":"Channel","description":"Description"}}]})
        return httpx.Response(200, json={"items":[{"snippet":{"topLevelComment":{"id":"c1","snippet":{"textDisplay":"first comment preview","authorDisplayName":"A","likeCount":3,"publishedAt":"2026-01-01"}}}}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    events = []

    async def record(event):
        events.append(event)

    video, comments = await YouTubeService(client).fetch(
        "abcdefghijk", "secret", 200, "time", on_progress=record, prefer_api=True
    )
    await client.aclose()
    stages = [event["stage"] for event in events]
    assert "youtube_connect" in stages and "youtube_metadata" in stages and "youtube_page" in stages
    page = next(event for event in events if event["stage"] == "youtube_page")
    assert page["meta"]["fetched_count"] == len(comments) == 1
    assert "first comment preview" in page["log_message"]
    assert page["timestamp"]


def test_proxy_resolution_prefers_explicit_then_env(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    assert resolve_proxy(None) == "http://127.0.0.1:10808"
    assert resolve_proxy("socks5://127.0.0.1:9050") == "socks5://127.0.0.1:9050"


def test_ytdlp_options_include_timeouts_proxy_and_cookies():
    options = _ytdlp_options("http://127.0.0.1:10808", "chrome")
    assert options["socket_timeout"] >= 30
    assert options["proxy"] == "http://127.0.0.1:10808"
    assert options["cookiesfrombrowser"] == ("chrome",)
    assert options["ignore_no_formats_error"] is True
    assert "cookiesfrombrowser" not in _ytdlp_options(None, "none")


def test_ycd_session_enforces_timeout_and_records_status():
    class FakeSession:
        def __init__(self):
            self.proxies = {}
            self.calls = []

        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return types.SimpleNamespace(status_code=200, url=url)

    session = FakeSession()
    diagnostics = _configure_ycd_session(session, "http://127.0.0.1:10808")
    session.request("GET", "https://www.youtube.com/watch?v=abcdefghijk")
    assert session.calls[0][2]["timeout"] >= 30
    assert session.proxies["https"] == "http://127.0.0.1:10808"
    assert diagnostics["status"] == 200


@pytest.mark.asyncio
async def test_info_uses_oembed_before_ytdlp(monkeypatch):
    calls = []

    async def oembed(self, video_id, proxy=None):
        calls.append("oembed")
        return {
            "video_id": video_id,
            "title": "oEmbed title",
            "channel_title": "oEmbed channel",
            "description": "",
            "thumbnail": "https://example.com/thumb.jpg",
        }

    def ytdlp(*args, **kwargs):
        calls.append("ytdlp")
        raise AssertionError("yt-dlp should not run when oEmbed succeeds")

    monkeypatch.setattr(YouTubeService, "_oembed_metadata", oembed)
    monkeypatch.setattr(youtube_service, "_ytdlp_metadata", ytdlp)
    video = await YouTubeService().info("abcdefghijk")
    assert calls == ["oembed"]
    assert video.title == "oEmbed title" and video.channel_title == "oEmbed channel"


@pytest.mark.asyncio
async def test_info_returns_placeholder_card_when_metadata_fails(monkeypatch):
    async def broken_oembed(self, video_id, proxy=None):
        raise YouTubeError("oEmbed returned HTTP 403", 403)

    def broken_ytdlp(*args, **kwargs):
        raise YouTubeError("yt-dlp failed: Sign in to confirm you're not a bot", 502)

    monkeypatch.setattr(YouTubeService, "_oembed_metadata", broken_oembed)
    monkeypatch.setattr(youtube_service, "_ytdlp_metadata", broken_ytdlp)
    video = await YouTubeService().info("abcdefghijk")
    assert video.video_id == "abcdefghijk"
    assert video.title == "" and video.channel_title == ""
    assert video.thumbnail.endswith("/vi/abcdefghijk/hqdefault.jpg")


@pytest.mark.asyncio
async def test_scraper_failures_are_reported_verbatim(monkeypatch):
    async def metadata(self, video_id, proxy=None, cookies_from_browser=None):
        return {"video_id": video_id, "title": "T", "channel_title": "C", "description": "", "thumbnail": ""}

    def ycd(*args, **kwargs):
        raise YouTubeError("youtube-comment-downloader failed: HTTPError: 403 Forbidden (bot check)", 502)

    def ytdlp(*args, **kwargs):
        raise YouTubeError("yt-dlp failed: ReadTimeout: timed out after 60s", 502)

    monkeypatch.setattr(YouTubeService, "_metadata_keyless", metadata)
    monkeypatch.setattr(youtube_service, "_ycd_collect", ycd)
    monkeypatch.setattr(youtube_service, "_ytdlp_collect", ytdlp)
    events = []

    async def record(event):
        events.append(event)

    with pytest.raises(YouTubeError) as info:
        await YouTubeService().fetch("abcdefghijk", None, 100, "time", on_progress=record)
    message = str(info.value)
    assert "403 Forbidden" in message and "ReadTimeout" in message
    warnings = [event for event in events if event["stage"] == "youtube_fallback"]
    assert warnings and "403 Forbidden" in warnings[0]["log_message"]


@pytest.mark.asyncio
async def test_api_key_is_used_when_both_scrapers_fail(monkeypatch):
    calls = {}

    async def keyless(self, *args, **kwargs):
        raise YouTubeError("youtube-comment-downloader: 403 | yt-dlp: timeout", 502)

    async def api(self, video_id, api_key, max_comments, order, on_progress):
        calls["key"] = api_key
        return Video(video_id=video_id, title="From API"), [
            Comment(comment_id="c1", video_id=video_id, author="A", text="hello")
        ]

    monkeypatch.setattr(YouTubeService, "_fetch_keyless", keyless)
    monkeypatch.setattr(YouTubeService, "_fetch_api", api)
    events = []

    async def record(event):
        events.append(event)

    video, comments = await YouTubeService().fetch(
        "abcdefghijk", "secret-key", 100, "time", on_progress=record
    )
    assert calls["key"] == "secret-key"
    assert video.title == "From API" and len(comments) == 1
    assert any(event["stage"] == "youtube_api_fallback" for event in events)
