"""CLI and MCP tool surfaces share the cached-comment backend."""
import asyncio
import json

import pytest

from app import cli, mcp_server
from app.models.schemas import Comment, Video
from app.services.youtube_service import YouTubeError


VIDEO_ID = "abcdefghijk"


class FakeYouTube:
    calls = 0

    async def fetch(self, url, api_key=None, max_comments=500, order="relevance", on_progress=None, proxy=None, cookies_from_browser=None):
        FakeYouTube.calls += 1
        return (
            Video(video_id=VIDEO_ID, title="Fetched title", channel_title="Fetched channel"),
            [Comment(comment_id="c1", video_id=VIDEO_ID, author="A", text="great video", likes=2)],
        )

    async def info(self, url, api_key=None, proxy=None, cookies_from_browser=None):
        return Video(
            video_id=VIDEO_ID,
            title="Fetched title",
            channel_title="Fetched channel",
            thumbnail="https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
        )


async def _seed(database):
    await database.initialize()
    await database.save_video_comments(
        {"video_id": VIDEO_ID, "title": "Seeded title", "channel_title": "Seed channel"},
        [
            {"comment_id": "s1", "video_id": VIDEO_ID, "author": "A", "text": "the audio is too loud", "likes": 3},
            {"comment_id": "s2", "video_id": VIDEO_ID, "author": "B", "text": "nice video overall", "likes": 1},
        ],
    )


@pytest.mark.asyncio
async def test_mcp_search_cached_comments_ranks_by_keyword():
    await _seed(mcp_server.database)
    result = await mcp_server.search_cached_comments(VIDEO_ID, "audio", 10)
    assert result["cached"] is True
    assert result["found"] == 1
    assert result["comments"][0]["comment_id"] == "s1"


@pytest.mark.asyncio
async def test_mcp_fetch_comments_caches_and_reuses(monkeypatch):
    FakeYouTube.calls = 0
    monkeypatch.setattr(mcp_server, "YouTubeService", lambda: FakeYouTube())
    await mcp_server.database.initialize()

    first = await mcp_server.fetch_youtube_comments(f"https://youtu.be/{VIDEO_ID}", 500, include_comments=True)
    assert first["cached"] is False
    assert first["comment_count"] == 1
    assert first["comments"][0]["text"] == "great video"

    second = await mcp_server.fetch_youtube_comments(f"https://youtu.be/{VIDEO_ID}", 500)
    assert second["cached"] is True
    assert FakeYouTube.calls == 1


@pytest.mark.asyncio
async def test_mcp_video_info_returns_public_metadata(monkeypatch):
    monkeypatch.setattr(mcp_server, "YouTubeService", lambda: FakeYouTube())
    info = await mcp_server.get_youtube_video_info(f"https://youtu.be/{VIDEO_ID}")
    assert info["video_id"] == VIDEO_ID
    assert info["url"] == f"https://www.youtube.com/watch?v={VIDEO_ID}"
    assert "cached_comment_count" in info


@pytest.mark.asyncio
async def test_mcp_analyze_uses_cached_comments(monkeypatch):
    await _seed(mcp_server.database)
    captured = {}

    async def fake_analyze(video_id, comments, video, llm, **kwargs):
        captured.update(video_id=video_id, count=len(comments), preset=kwargs.get("goal_preset"), model=llm.model)
        return {"analysis_id": "a1", "report": "# Report", "summary": {"comment_count": len(comments)}, "model": llm.model}

    monkeypatch.setattr(mcp_server, "analyze", fake_analyze)
    result = await mcp_server.analyze_youtube_comments(
        f"https://youtu.be/{VIDEO_ID}", "nvidia_nim", "nvidia/nemotron-3-ultra-550b-a55b", goal_preset="critique"
    )
    assert result["report"] == "# Report"
    assert result["cached_comments"] is True
    assert captured == {"video_id": VIDEO_ID, "count": 2, "preset": "critique", "model": "nvidia/nemotron-3-ultra-550b-a55b"}


@pytest.mark.asyncio
async def test_mcp_registers_all_four_tools():
    names = {tool.name for tool in await mcp_server.mcp.list_tools()}
    assert names == {
        "get_youtube_video_info",
        "fetch_youtube_comments",
        "search_cached_comments",
        "analyze_youtube_comments",
    }


def test_cli_search_prints_json(capsys):
    asyncio.run(_seed(cli.database))
    code = cli.main(["search", VIDEO_ID, "--query", "audio", "--format", "json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["found"] == 1
    assert payload["comments"][0]["comment_id"] == "s1"


def test_cli_fetch_uses_scraper_and_prints_markdown(monkeypatch, capsys):
    monkeypatch.setattr(cli, "YouTubeService", lambda: FakeYouTube())
    code = cli.main(["fetch", f"https://youtu.be/{VIDEO_ID}", "--format", "md"])
    assert code == 0
    output = capsys.readouterr().out
    assert "Fetched title" in output
    assert "great video" in output


def test_cli_reports_errors_to_stderr(monkeypatch, capsys):
    async def broken_fetch(self, *args, **kwargs):
        raise YouTubeError("Comments are disabled for this video", 403)

    monkeypatch.setattr(cli, "YouTubeService", lambda: type("Broken", (), {"fetch": broken_fetch})())
    code = cli.main(["fetch", f"https://youtu.be/{VIDEO_ID}"])
    assert code == 1
    assert "Comments are disabled" in capsys.readouterr().err
