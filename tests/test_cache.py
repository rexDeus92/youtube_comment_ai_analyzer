"""Cache volume/order tracking: 500-comment caches must not satisfy a 2500 request."""
import pytest

from app.models.schemas import Comment, FetchRequest, Video


VIDEO_ID = "abcdefghijk"
VIDEO = {"video_id": VIDEO_ID, "title": "Title", "channel_title": "Channel", "description": ""}


def _comments(ids, prefix="c"):
    return [
        {"comment_id": f"{prefix}{i}", "video_id": VIDEO_ID, "author": "A", "text": f"comment {i}",
         "likes": 0, "published_at": ""}
        for i in ids
    ]


@pytest.mark.asyncio
async def test_cache_500_does_not_satisfy_a_2500_request(memory_database):
    db = memory_database
    await db.initialize()
    await db.save_video_comments(
        VIDEO, _comments(range(500)), fetched_limit=500, sort_order="relevance", is_fully_fetched=False,
    )

    stored = await db.get_video(VIDEO_ID)
    assert stored["comment_count"] == 500
    assert stored["fetched_limit"] == 500
    assert stored["sort_order"] == "relevance"
    assert stored["is_fully_fetched"] == 0
    assert db.cache_is_sufficient(stored, "relevance", 500) is True
    assert db.cache_is_sufficient(stored, "relevance", 2500) is False
    assert db.cache_is_sufficient(stored, "time", 500) is False
    assert db.cache_is_sufficient(stored, "relevance", None) is False


@pytest.mark.asyncio
async def test_cache_expands_to_2500_and_then_serves_a_500_request(memory_database):
    db = memory_database
    await db.initialize()
    await db.save_video_comments(
        VIDEO, _comments(range(500)), fetched_limit=500, sort_order="relevance", is_fully_fetched=False,
    )
    # A refetch returns the same first 500 ids plus 2000 new ones.
    await db.save_video_comments(
        VIDEO, _comments(range(2500)), fetched_limit=2500, sort_order="relevance", is_fully_fetched=False,
    )

    stored = await db.get_video(VIDEO_ID)
    assert stored["comment_count"] == 2500
    assert stored["fetched_limit"] == 2500
    assert db.cache_is_sufficient(stored, "relevance", 2500) is True
    assert db.cache_is_sufficient(stored, "relevance", 500) is True
    assert len(await db.get_comments(VIDEO_ID, 500)) == 500


@pytest.mark.asyncio
async def test_fully_fetched_cache_is_reused_for_any_limit(memory_database):
    db = memory_database
    await db.initialize()
    await db.save_video_comments(
        VIDEO, _comments(range(120)), fetched_limit=2500, sort_order="relevance", is_fully_fetched=True,
    )

    stored = await db.get_video(VIDEO_ID)
    assert stored["comment_count"] == 120
    assert stored["is_fully_fetched"] == 1
    assert db.cache_is_sufficient(stored, "relevance", 2500) is True
    assert db.cache_is_sufficient(stored, "relevance", None) is True
    assert db.cache_is_sufficient(stored, "time", 2500) is False


@pytest.mark.asyncio
async def test_switching_sort_order_drops_incompatible_comments(memory_database):
    db = memory_database
    await db.initialize()
    await db.save_video_comments(
        VIDEO, _comments(range(500)), fetched_limit=500, sort_order="relevance", is_fully_fetched=False,
    )
    await db.save_video_comments(
        VIDEO, _comments(range(300), prefix="t"), fetched_limit=300, sort_order="time", is_fully_fetched=False,
    )

    stored = await db.get_video(VIDEO_ID)
    assert stored["sort_order"] == "time"
    assert stored["comment_count"] == 300
    assert db.cache_is_sufficient(stored, "time", 300) is True
    assert db.cache_is_sufficient(stored, "relevance", 300) is False


@pytest.mark.asyncio
async def test_fetch_route_refetches_stale_500_cache_at_2500(memory_database, monkeypatch):
    from app.routers.youtube import fetch as fetch_route

    db = memory_database
    await db.initialize()
    await db.save_video_comments(
        VIDEO, _comments(range(500)), fetched_limit=500, sort_order="relevance", is_fully_fetched=False,
    )
    calls = {}

    async def fake_fetch(self, url, api_key=None, max_comments=2500, order="relevance",
                         on_progress=None, proxy=None, cookies_from_browser=None):
        calls["max_comments"] = max_comments
        calls["order"] = order
        return (
            Video(video_id=VIDEO_ID, title="Fresh title"),
            [Comment(comment_id=f"c{i}", video_id=VIDEO_ID, text=f"comment {i}") for i in range(2500)],
        )

    monkeypatch.setattr("app.routers.youtube.YouTubeService.fetch", fake_fetch)

    fresh = await fetch_route(FetchRequest(
        url=f"https://youtu.be/{VIDEO_ID}", max_comments=2500, order="relevance", use_cache=True,
    ))
    assert calls == {"max_comments": 2500, "order": "relevance"}
    assert fresh["cached"] is False
    assert len(fresh["comments"]) == 2500

    stored = await db.get_video(VIDEO_ID)
    assert stored["comment_count"] == 2500
    assert stored["fetched_limit"] == 2500
    assert stored["is_fully_fetched"] == 0

    # A later 500 request can be served instantly from the richer cache.
    cached = await fetch_route(FetchRequest(
        url=f"https://youtu.be/{VIDEO_ID}", max_comments=500, order="relevance", use_cache=True,
    ))
    assert cached["cached"] is True
    assert len(cached["comments"]) == 500


@pytest.mark.asyncio
async def test_refresh_bypasses_a_sufficient_cache(memory_database, monkeypatch):
    from app.routers.youtube import fetch as fetch_route

    db = memory_database
    await db.initialize()
    await db.save_video_comments(
        VIDEO, _comments(range(2500)), fetched_limit=2500, sort_order="relevance", is_fully_fetched=False,
    )
    calls = {"count": 0}

    async def fake_fetch(self, url, api_key=None, max_comments=2500, order="relevance",
                         on_progress=None, proxy=None, cookies_from_browser=None):
        calls["count"] += 1
        return Video(video_id=VIDEO_ID, title="Fresh"), [
            Comment(comment_id=f"c{i}", video_id=VIDEO_ID, text=f"fresh {i}") for i in range(2500)
        ]

    monkeypatch.setattr("app.routers.youtube.YouTubeService.fetch", fake_fetch)

    result = await fetch_route(FetchRequest(
        url=f"https://youtu.be/{VIDEO_ID}", max_comments=2500, order="relevance", use_cache=False,
    ))
    assert calls["count"] == 1
    assert result["cached"] is False
    assert len(result["comments"]) == 2500