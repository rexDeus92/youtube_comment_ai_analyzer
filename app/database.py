"""Small local SQLite cache. API credentials are deliberately never persisted."""
import json
from contextlib import asynccontextmanager
from pathlib import Path
import aiosqlite
from app.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (video_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', channel_title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, fetched_limit INTEGER, sort_order TEXT NOT NULL DEFAULT 'relevance', is_fully_fetched INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS comments (comment_id TEXT PRIMARY KEY, video_id TEXT NOT NULL, author TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, likes INTEGER NOT NULL DEFAULT 0, published_at TEXT NOT NULL DEFAULT '', FOREIGN KEY(video_id) REFERENCES videos(video_id));
CREATE INDEX IF NOT EXISTS idx_comments_video ON comments(video_id);
CREATE TABLE IF NOT EXISTS analyses (analysis_id TEXT PRIMARY KEY, video_id TEXT NOT NULL, report TEXT NOT NULL, summary TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""

# Columns added after the first release; older SQLite files are migrated in place.
VIDEO_COLUMNS = {
    "fetched_limit": "INTEGER",
    "sort_order": "TEXT NOT NULL DEFAULT 'relevance'",
    "is_fully_fetched": "INTEGER NOT NULL DEFAULT 0",
}

class Database:
    def __init__(self, path: str | None = None): self.path = path or settings.database_path

    async def connect(self):
        if self.path != ":memory:": Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON")
        await db.executescript(SCHEMA)
        await self._migrate(db)
        await db.commit()
        return db

    @staticmethod
    async def _migrate(db):
        rows = await (await db.execute("PRAGMA table_info(videos)")).fetchall()
        existing = {row["name"] for row in rows}
        for column, definition in VIDEO_COLUMNS.items():
            if column not in existing:
                await db.execute(f"ALTER TABLE videos ADD COLUMN {column} {definition}")

    @asynccontextmanager
    async def session(self):
        db = await self.connect()
        try:
            yield db
        finally:
            await db.close()

    async def initialize(self):
        async with self.session() as db:
            await db.execute("SELECT 1")

    async def save_video_comments(
        self,
        video: dict,
        comments: list[dict],
        *,
        fetched_limit: int | None = None,
        sort_order: str = "relevance",
        is_fully_fetched: bool = False,
    ):
        order = sort_order or "relevance"
        async with self.session() as db:
            row = await (await db.execute(
                "SELECT sort_order FROM videos WHERE video_id=?", (video["video_id"],)
            )).fetchone()
            previous_order = (row["sort_order"] if row else None) or "relevance"
            if row and previous_order != order:
                # Comments collected under a different sort order are not the
                # same set; drop them so counts and "fully fetched" stay honest.
                await db.execute("DELETE FROM comments WHERE video_id=?", (video["video_id"],))
            await db.execute(
                "INSERT INTO videos(video_id,title,channel_title,description,fetched_at,fetched_limit,sort_order,is_fully_fetched) "
                "VALUES(?,?,?,?,CURRENT_TIMESTAMP,?,?,?) "
                "ON CONFLICT(video_id) DO UPDATE SET title=excluded.title,channel_title=excluded.channel_title,"
                "description=excluded.description,fetched_at=CURRENT_TIMESTAMP,fetched_limit=excluded.fetched_limit,"
                "sort_order=excluded.sort_order,is_fully_fetched=excluded.is_fully_fetched",
                (
                    video["video_id"], video.get("title", ""), video.get("channel_title", ""),
                    video.get("description", ""), fetched_limit, order, 1 if is_fully_fetched else 0,
                ),
            )
            await db.executemany("INSERT INTO comments(comment_id,video_id,author,text,likes,published_at) VALUES(?,?,?,?,?,?) ON CONFLICT(comment_id) DO UPDATE SET author=excluded.author,text=excluded.text,likes=excluded.likes,published_at=excluded.published_at", [(c["comment_id"], video["video_id"], c.get("author", ""), c.get("text", ""), c.get("likes", 0), c.get("published_at", "")) for c in comments])
            await db.commit()

    async def get_video(self, video_id: str):
        async with self.session() as db:
            row = await (await db.execute(
                "SELECT v.*, (SELECT COUNT(*) FROM comments c WHERE c.video_id=v.video_id) AS comment_count "
                "FROM videos v WHERE v.video_id=?",
                (video_id,),
            )).fetchone()
            return dict(row) if row else None

    @staticmethod
    def cache_is_sufficient(video: dict | None, order: str = "relevance", requested_limit: int | None = None) -> bool:
        """True when cached comments satisfy the requested order and volume.

        The cache is reused only when the sort order matches and either the
        requested volume is already stored or the scraper previously reported
        that the video has no more comments (``is_fully_fetched``).
        """
        if not video:
            return False
        if (video.get("sort_order") or "relevance") != (order or "relevance"):
            return False
        if video.get("is_fully_fetched"):
            return True
        if requested_limit is None:
            return False
        try:
            cached = int(video.get("comment_count") or 0)
        except (TypeError, ValueError):
            cached = 0
        return cached >= int(requested_limit)

    async def get_comments(self, video_id: str, limit: int | None = None):
        async with self.session() as db:
            sql = "SELECT comment_id,video_id,author,text,likes,published_at FROM comments WHERE video_id=? ORDER BY published_at DESC"
            params: tuple = (video_id,)
            if limit is not None: sql += " LIMIT ?"; params += (limit,)
            rows = await (await db.execute(sql, params)).fetchall()
            return [dict(row) for row in rows]

    async def save_analysis(self, analysis_id: str, video_id: str, report: str, summary: dict, model: str = ""):
        async with self.session() as db:
            await db.execute("INSERT INTO analyses(analysis_id,video_id,report,summary,model) VALUES(?,?,?,?,?)", (analysis_id, video_id, report, json.dumps(summary), model))
            await db.commit()

    async def get_analysis(self, analysis_id: str):
        async with self.session() as db:
            row = await (await db.execute("SELECT * FROM analyses WHERE analysis_id=?", (analysis_id,))).fetchone()
            if not row: return None
            item = dict(row); item["summary"] = json.loads(item["summary"]); return item

    async def get_latest_analysis(self, video_id: str):
        async with self.session() as db:
            row = await (await db.execute(
                "SELECT * FROM analyses WHERE video_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (video_id,),
            )).fetchone()
            if not row: return None
            item = dict(row); item["summary"] = json.loads(item["summary"]); return item

    async def list_videos(self, limit: int = 50):
        """Recent videos with comment/analysis counts for the chat sidebar."""
        async with self.session() as db:
            rows = await (await db.execute(
                "SELECT v.video_id, v.title, v.channel_title, v.description, v.fetched_at, "
                "(SELECT COUNT(*) FROM comments c WHERE c.video_id = v.video_id) AS comment_count, "
                "(SELECT COUNT(*) FROM analyses a WHERE a.video_id = v.video_id) AS analysis_count "
                "FROM videos v ORDER BY v.fetched_at DESC, v.rowid DESC LIMIT ?",
                (limit,),
            )).fetchall()
            return [dict(row) for row in rows]

    async def count_comments(self, video_id: str) -> int:
        async with self.session() as db:
            row = await (await db.execute("SELECT COUNT(*) AS total FROM comments WHERE video_id=?", (video_id,))).fetchone()
            return int(row["total"]) if row else 0

database = Database()
