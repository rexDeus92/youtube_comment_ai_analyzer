"""Keyless scraping: youtube-comment-downloader, yt-dlp fallback and progress."""
import ssl
import types

import httpx
import pytest

from app.services import youtube_service as ys


def _metadata(video_id: str) -> dict:
    return {
        "video_id": video_id,
        "title": "Keyless title",
        "channel_title": "Keyless channel",
        "description": "",
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
    }


@pytest.mark.asyncio
async def test_keyless_fetch_scrapes_comments_and_emits_page_progress(monkeypatch):
    async def broken_oembed(self, video_id, proxy=None):
        raise ys.YouTubeError("oEmbed unavailable", 502)

    monkeypatch.setattr(ys.YouTubeService, "_oembed_metadata", broken_oembed)
    monkeypatch.setattr(ys, "_ytdlp_metadata", lambda video_id, proxy=None, cookies_from_browser=None: _metadata(video_id))
    seen = {}

    def fake_collect(video_id, max_comments, order, on_page=None, proxy=None):
        seen["order"] = order
        rows = [
            {"cid": str(i), "author": "A", "text": f"comment {i}", "votes": "1.2K", "time": "2 days ago"}
            for i in range(120)
        ]
        if on_page:
            on_page(50, rows[49])
            on_page(100, rows[99])
        return rows

    monkeypatch.setattr(ys, "_ycd_collect", fake_collect)

    events = []

    async def record(event):
        events.append(event)

    video, comments = await ys.YouTubeService().fetch(
        "abcdefghijk", None, 500, "time", on_progress=record
    )

    assert seen["order"] == "time"
    assert video.title == "Keyless title"
    assert len(comments) == 120
    assert comments[0].likes == 1200
    stages = [event["stage"] for event in events]
    assert "youtube_metadata" in stages
    assert stages.count("youtube_page") == 2
    assert stages[-1] == "youtube_complete"
    assert events[-1]["meta"]["source"] == "youtube-comment-downloader"


@pytest.mark.asyncio
async def test_keyless_fetch_falls_back_to_ytdlp(monkeypatch):
    async def broken_oembed(self, video_id, proxy=None):
        raise ys.YouTubeError("oEmbed unavailable", 502)

    monkeypatch.setattr(ys.YouTubeService, "_oembed_metadata", broken_oembed)
    monkeypatch.setattr(ys, "_ytdlp_metadata", lambda video_id, proxy=None, cookies_from_browser=None: _metadata(video_id))

    def broken_collect(*args, **kwargs):
        raise RuntimeError("primary scraper blocked")

    monkeypatch.setattr(ys, "_ycd_collect", broken_collect)
    monkeypatch.setattr(
        ys,
        "_ytdlp_collect",
        lambda video_id, max_comments, order, proxy=None, cookies_from_browser=None: [
            {"id": "c1", "author": "B", "text": "fallback comment", "like_count": 5, "timestamp": 1700000000}
        ],
    )

    events = []

    async def record(event):
        events.append(event)

    _, comments = await ys.YouTubeService().fetch(
        "abcdefghijk", None, 500, "relevance", on_progress=record
    )

    assert len(comments) == 1
    assert comments[0].text == "fallback comment"
    assert comments[0].likes == 5
    stages = [event["stage"] for event in events]
    assert "youtube_fallback" in stages
    assert events[-1]["meta"]["source"] == "yt-dlp"


@pytest.mark.asyncio
async def test_keyless_metadata_uses_oembed_before_ytdlp(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("yt-dlp must not be called when oEmbed resolves metadata")

    monkeypatch.setattr(ys, "_ytdlp_metadata", fail_if_called)

    def handler(request):
        assert request.url.path.endswith("/oembed")
        return httpx.Response(
            200,
            json={
                "title": "oEmbed title",
                "author_name": "oEmbed channel",
                "thumbnail_url": "https://example.com/thumb.jpg",
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    video = await ys.YouTubeService(client).info("abcdefghijk")
    await client.aclose()

    assert video.title == "oEmbed title"
    assert video.channel_title == "oEmbed channel"
    assert video.thumbnail == "https://example.com/thumb.jpg"


@pytest.mark.asyncio
async def test_keyless_fetch_reports_clear_error_when_both_scrapers_fail(monkeypatch):
    async def broken_oembed(self, video_id, proxy=None):
        raise ys.YouTubeError("oEmbed unavailable", 502)

    monkeypatch.setattr(ys.YouTubeService, "_oembed_metadata", broken_oembed)
    monkeypatch.setattr(ys, "_ytdlp_metadata", lambda video_id, proxy=None, cookies_from_browser=None: _metadata(video_id))
    monkeypatch.setattr(ys, "_ycd_collect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no")))
    monkeypatch.setattr(ys, "_ytdlp_collect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no")))

    with pytest.raises(ys.YouTubeError, match="Could not download comments"):
        await ys.YouTubeService().fetch("abcdefghijk", None, 100, "relevance")


def test_votes_parses_scraper_formats():
    assert ys._votes("1,234") == 1234
    assert ys._votes("1.2K") == 1200
    assert ys._votes("3") == 3
    assert ys._votes("") == 0


def test_ycd_session_retries_transient_ssl_errors(monkeypatch):
    slept = []
    monkeypatch.setattr(ys.time, "sleep", lambda seconds: slept.append(seconds))
    calls = {"count": 0}

    class FakeSession:
        def __init__(self):
            self.proxies = {}

        def request(self, method, url, **kwargs):
            calls["count"] += 1
            if calls["count"] < 3:
                raise ssl.SSLEOFError("EOF occurred in violation of protocol")
            return types.SimpleNamespace(status_code=200, url=url)

    session = FakeSession()
    diagnostics = ys._configure_ycd_session(session, None)
    response = session.request("GET", "https://www.youtube.com/watch?v=abcdefghijk")

    assert response.status_code == 200
    assert calls["count"] == 3
    assert slept == [1.5, 1.5]
    assert diagnostics["status"] == 200
    assert "error" not in diagnostics


def test_ycd_session_gives_up_after_two_ssl_retries(monkeypatch):
    slept = []
    monkeypatch.setattr(ys.time, "sleep", lambda seconds: slept.append(seconds))

    class DeadSession:
        def __init__(self):
            self.proxies = {}

        def request(self, method, url, **kwargs):
            raise ssl.SSLError("handshake failed")

    session = DeadSession()
    ys._configure_ycd_session(session, None)
    with pytest.raises(ssl.SSLError):
        session.request("GET", "https://www.youtube.com/watch?v=abcdefghijk")
    assert slept == [1.5, 1.5]


@pytest.mark.asyncio
async def test_fetch_continues_when_metadata_is_unavailable(monkeypatch):
    async def no_metadata(self, video_id, proxy=None, cookies_from_browser=None):
        return {
            "video_id": video_id,
            "title": "",
            "channel_title": "",
            "description": "",
            "thumbnail": ys.thumbnail_url(video_id),
        }

    monkeypatch.setattr(ys.YouTubeService, "_metadata_keyless", no_metadata)
    monkeypatch.setattr(
        ys,
        "_ycd_collect",
        lambda *args, **kwargs: [{"cid": "1", "author": "A", "text": "works", "votes": "2"}],
    )
    events = []

    async def record(event):
        events.append(event)

    video, comments = await ys.YouTubeService().fetch(
        "abcdefghijk", None, 10, "relevance", on_progress=record
    )
    assert video.video_id == "abcdefghijk" and video.title == ""
    assert [comment.text for comment in comments] == ["works"]
    metadata = next(event for event in events if event["stage"] == "youtube_metadata")
    assert "metadata unavailable" in metadata["log_message"].lower()
