import json
import pytest
from app.models.schemas import Comment, LLMConfig, Video
from app.services.analyzer_service import analyze as run_analysis, estimate, prepare_comments, chunk_comments, filter_comments, sanitize_map_result, detect_language, build_map_prompt, build_reduce_prompt, normalize_output_language, resolve_output_language
from app.services.llm.base import extract_json

def test_preflight_estimate_counts_comments_chars_tokens_chunks():
    comments = [Comment(comment_id=str(i), video_id="x", text="a" * 350) for i in range(101)]
    result = estimate(comments)
    assert result["comment_count"] == 101 and result["character_count"] == 35350
    assert result["estimated_tokens"] == 10100 and result["estimated_chunks"] == 2

def test_deduplicates_and_filters_link_spam():
    comments = [{"text":" hello  world ","author":"A"},{"text":"hello world","author":"B"},{"text":"https://spam.example","author":"C"}]
    assert len(prepare_comments(comments)) == 2
    assert len(prepare_comments(comments, filter_spam=True)) == 1

def test_chunk_respects_approx_size():
    comments = [Comment(comment_id=str(i), video_id="x", text="comment") for i in range(201)]
    chunks = chunk_comments(comments)
    assert [len(c) for c in chunks] == [100,100,1]

@pytest.mark.asyncio
async def test_map_reduce_pipeline_aggregates_and_saves(monkeypatch):
    class FakeProvider:
        async def generate(self, system, user, **kwargs):
            if kwargs.get("json_mode"):
                return '```json\n{"sentiment":{"positive":2,"neutral":1,"negative":0},"topics":[{"name":"Audio","mentions":2,"summary":"Audio quality comments"}],"pain_points":["Volume"],"questions":["Source?"],"notable_quotes":["Great"]}\n```'
            return "# Report\n\nA clear report."

    monkeypatch.setattr("app.services.analyzer_service.create_provider", lambda config: FakeProvider())
    comments = [Comment(comment_id=str(i), video_id="vid12345678", text=f"comment {i}") for i in range(101)]
    video = Video(video_id="vid12345678", title="Test", channel_title="Channel")
    events = []

    async def record(event):
        events.append(event)

    result = await run_analysis("vid12345678", comments, video, LLMConfig(provider="openai", model="test-model"), progress=record)

    assert result["report"].startswith("# Report")
    assert result["summary"]["comment_count"] == 101
    assert result["summary"]["sentiment"] == {"positive": 4, "neutral": 2, "negative": 0}
    assert result["summary"]["topics"][0]["mentions"] == 4
    event_names = [e["event"] for e in events]
    assert event_names[0] == "fetching" and event_names[-1] == "complete"
    stages = [e["stage"] for e in events]
    assert event_names.count("chunk_done") == 2 and "reducing" in event_names
    assert stages.count("map_done") == 2 and "reduce_start" in stages
    # Each batch must produce exactly one live log line.
    stages_and_logs = [(e["stage"], e.get("log_message")) for e in events]
    assert all(stages_and_logs[i] != stages_and_logs[i + 1] for i in range(len(stages_and_logs) - 1))
    saved = await __import__("app.services.analyzer_service", fromlist=["database"]).database.get_analysis(result["analysis_id"])
    assert saved and saved["video_id"] == "vid12345678"


def test_sanitize_map_result_normalizes_wild_field_types():
    raw = {
        "sentiment": "not an object",
        "topics": '["Audio", {"name": "Volume", "mentions": "4", "summary": null}]',
        "pain_points": "Sound too quiet",
        "questions": {"text": "Source?"},
        "notable_quotes": [None, 42, {"quote": "Great"}],
    }
    result = sanitize_map_result(raw)
    assert result["sentiment"] == {"positive": 0, "neutral": 0, "negative": 0}
    assert result["topics"] == [
        {"name": "Audio", "mentions": 1, "summary": ""},
        {"name": "Volume", "mentions": 4, "summary": ""},
    ]
    assert result["pain_points"] == ["Sound too quiet"]
    assert result["questions"] == ["Source?"]
    assert result["notable_quotes"] == ["42", "Great"]


def test_sanitize_map_result_accepts_string_numbers_and_object_shaped_fields():
    result = sanitize_map_result({
        "sentiment": {"positive": "2", "neutral": None, "negative": "1,000"},
        "topics": {"name": "Audio", "mentions": "3"},
        "pain_points": {"text": "Volume"},
        "questions": None,
        "notable_quotes": [],
    })
    assert result["sentiment"] == {"positive": 2, "neutral": 0, "negative": 1000}
    assert result["topics"] == [{"name": "Audio", "mentions": 3, "summary": ""}]
    assert result["pain_points"] == ["Volume"]
    assert result["questions"] == []
    assert result["notable_quotes"] == []


@pytest.mark.asyncio
async def test_failed_map_batch_does_not_abort_the_whole_analysis(monkeypatch):
    from app.services.llm.base import LLMError

    calls = {"map": 0}

    class FlakyProvider:
        async def generate(self, system, user, **kwargs):
            if kwargs.get("json_mode"):
                calls["map"] += 1
                if calls["map"] == 1:
                    raise LLMError("LLM stream failed: gateway closed", 502)
                return json.dumps({
                    "sentiment": {"positive": 2, "neutral": 0, "negative": 0},
                    "topics": [{"name": "Audio", "mentions": 2, "summary": "Audio"}],
                    "pain_points": [],
                    "questions": [],
                    "notable_quotes": [],
                })
            return "# Report\n\nBuilt from the successful batches."

    monkeypatch.setattr("app.services.analyzer_service.create_provider", lambda config: FlakyProvider())
    comments = [Comment(comment_id=str(i), video_id="vid12345678", text=f"comment {i}") for i in range(101)]
    video = Video(video_id="vid12345678", title="Test", channel_title="Channel")
    events = []

    async def record(event):
        events.append(event)

    result = await run_analysis(
        "vid12345678",
        comments,
        video,
        LLMConfig(provider="nvidia_nim", model="nvidia/nemotron-3.5-lightning-30b-a3b"),
        progress=record,
    )

    assert result["report"].startswith("# Report")
    stages = [event["stage"] for event in events]
    assert "chunk_failed" in stages
    chunking = next(event for event in events if event["stage"] == "chunking")
    assert chunking["meta"]["concurrency"] == 2
    assert result["summary"]["sentiment"] == {"positive": 2, "neutral": 0, "negative": 0}


@pytest.mark.asyncio
async def test_non_nim_providers_keep_four_map_workers(monkeypatch):
    class FakeProvider:
        async def generate(self, system, user, **kwargs):
            if kwargs.get("json_mode"):
                return json.dumps({
                    "sentiment": {"positive": 1, "neutral": 0, "negative": 0},
                    "topics": [], "pain_points": [], "questions": [], "notable_quotes": [],
                })
            return "# Report"

    monkeypatch.setattr("app.services.analyzer_service.create_provider", lambda config: FakeProvider())
    comments = [Comment(comment_id="1", video_id="vid12345678", text="A real player comment")]
    events = []

    async def record(event):
        events.append(event)

    await run_analysis(
        "vid12345678",
        comments,
        Video(video_id="vid12345678", title="Test"),
        LLMConfig(provider="openai", model="gpt-5-mini"),
        progress=record,
    )
    chunking = next(event for event in events if event["stage"] == "chunking")
    assert chunking["meta"]["concurrency"] == 4


def test_http_timeout_uses_ninety_second_read_window():
    from app.services.llm.base import HTTP_TIMEOUT

    assert HTTP_TIMEOUT.read == 90


def test_filter_comments_reports_kept_spam_and_duplicate_counts():
    comments = [{"text":"hello"}, {"text":"hello"}, {"text":"https://spam.example"}, {"text":""}]
    kept, stats = filter_comments(comments, filter_spam=True)
    assert len(kept) == 1
    assert stats == {"fetched": 4, "kept": 1, "spam_removed": 1, "duplicates_removed": 1}


def test_auto_language_detection_handles_common_scripts():
    assert detect_language([{"text": "Отличное видео, звук супер и всё очень круто"}]) == "Russian"
    assert detect_language([{"text": "This video is great and the audio is very good for me"}]) == "English"
    assert detect_language([{"text": "El video es muy bueno pero el audio no es bueno para mi"}]) == "Spanish"


def test_sanitize_map_result_drops_placeholders_and_keeps_real_values():
    raw = {
        "sentiment": {"positive": 2, "neutral": 1, "negative": 0},
        "topics": [
            {"name": "string", "mentions": 0, "summary": "string"},
            {"name": "Audio", "mentions": 3, "summary": "Audio quality"},
        ],
        "pain_points": ["string", "Volume"],
        "questions": ["string"],
        "notable_quotes": ["Great clip"],
    }
    result = sanitize_map_result(raw)
    assert result["topics"] == [{"name": "Audio", "mentions": 3, "summary": "Audio quality"}]
    assert result["pain_points"] == ["Volume"]
    assert result["questions"] == []
    assert result["notable_quotes"] == ["Great clip"]

    with pytest.raises(ValueError):
        sanitize_map_result({
            "sentiment": {"positive": 0, "neutral": 0, "negative": 0},
            "topics": [{"name": "string", "mentions": 0, "summary": "string"}],
            "pain_points": ["string"], "questions": ["string"], "notable_quotes": ["string"],
        })


@pytest.mark.asyncio
async def test_pipeline_emits_live_events_and_never_forwards_placeholder_topics(monkeypatch):
    captured = {"reduce_prompt": ""}

    class FakeProvider:
        async def generate(self, system, user, **kwargs):
            if kwargs.get("json_mode"):
                return json.dumps({
                    "sentiment": {"positive": 2, "neutral": 1, "negative": 0},
                    "topics": [
                        {"name": "string", "mentions": 0, "summary": "string"},
                        {"name": "Звук", "mentions": 3, "summary": "Качество звука"},
                    ],
                    "pain_points": ["string", "Тихий звук"],
                    "questions": ["string", "Будет продолжение?"],
                    "notable_quotes": ["string", "Звук супер"],
                }, ensure_ascii=False)
            captured["reduce_prompt"] = user
            return "# Итог\n\nКороткий отчёт."

    monkeypatch.setattr("app.services.analyzer_service.create_provider", lambda config: FakeProvider())
    comments = [
        Comment(comment_id="1", video_id="vid12345678", text="Отличное видео, звук супер"),
        Comment(comment_id="2", video_id="vid12345678", text="Звук тихий, будет продолжение?"),
        Comment(comment_id="3", video_id="vid12345678", text="Нормально, но звук можно лучше"),
    ]
    video = Video(video_id="vid12345678", title="Тест", channel_title="Канал")
    events = []

    async def record(event):
        events.append(event)

    result = await run_analysis("vid12345678", comments, video, LLMConfig(provider="openai", model="test-model"), language="auto", progress=record)

    stages = [event["stage"] for event in events]
    for expected in ("filtering", "chunking", "map_start", "map_done", "reduce_start"):
        assert expected in stages
    assert result["summary"]["language"] == "Russian"
    assert result["summary"]["topics"] == [{"name": "Звук", "mentions": 3, "summary": "Качество звука"}]
    assert result["summary"]["pain_points"] == ["Тихий звук"]
    assert result["summary"]["questions"] == ["Будет продолжение?"]
    assert result["summary"]["notable_quotes"] == ["Звук супер"]
    assert '"string"' not in captured["reduce_prompt"]
    assert "Russian" in captured["reduce_prompt"]


@pytest.mark.asyncio
async def test_failed_map_batch_warns_instead_of_injecting_fake_data(monkeypatch):
    class BadProvider:
        async def generate(self, system, user, **kwargs):
            if kwargs.get("json_mode"):
                return "sorry, no JSON here"
            return "# Report\n\nOnly verbatim evidence."

    monkeypatch.setattr("app.services.analyzer_service.create_provider", lambda config: BadProvider())
    comments = [Comment(comment_id="1", video_id="vid12345678", text="A real viewer comment")]
    video = Video(video_id="vid12345678", title="Test", channel_title="Channel")
    events = []

    async def record(event):
        events.append(event)

    result = await run_analysis("vid12345678", comments, video, LLMConfig(provider="openai", model="test-model"), progress=record)

    stages = [event["stage"] for event in events]
    assert "map_retry" in stages and "chunk_failed" in stages
    assert "chunk_done" not in stages
    assert result["summary"]["topics"] == []
    assert result["summary"]["sentiment"] == {"positive": 0, "neutral": 0, "negative": 0}


def test_output_language_normalization_forces_ru_and_en():
    assert normalize_output_language("ru") == "ru"
    assert normalize_output_language("Russian") == "ru"
    assert normalize_output_language("русский") == "ru"
    assert normalize_output_language("en") == "en"
    assert normalize_output_language("English") == "en"
    assert normalize_output_language("english") == "en"
    assert normalize_output_language("auto") is None
    assert normalize_output_language("") is None

    english = [{"text": "This video is great and the audio is very good for me"}]
    assert resolve_output_language(english, "ru") == "Russian"
    assert resolve_output_language(english, "en") == "English"
    assert resolve_output_language(english, "auto") == "English"
    russian = [{"text": "Отличное видео, звук супер и всё очень круто"}]
    assert resolve_output_language(russian, "ru") == "Russian"
    assert resolve_output_language(russian, "en") == "English"


def test_forced_ru_rule_reaches_map_and_reduce_prompts():
    map_prompt = build_map_prompt(["[author:A likes:0 date:] This English comment is great"], "Russian")
    assert "LANGUAGE RULE (STRICT)" in map_prompt
    assert "strictly in Russian" in map_prompt
    assert "topic name" in map_prompt.lower()

    reduce_prompt = build_reduce_prompt(
        {"title": "English video", "channel_title": "Channel"},
        "General audience sentiment and summary", "general", "Russian", {}, [{"text": "Great"}], 1,
    )
    assert "strictly in Russian" in reduce_prompt
    assert "Top Themes" in reduce_prompt
    assert "even when the video and comments are in another language" in reduce_prompt


@pytest.mark.asyncio
async def test_forced_russian_on_english_comments_reaches_every_prompt(monkeypatch):
    captured = {"map": [], "reduce": ""}

    class FakeProvider:
        async def generate(self, system, user, **kwargs):
            if kwargs.get("json_mode"):
                captured["map"].append(user)
                return json.dumps({
                    "sentiment": {"positive": 1, "neutral": 0, "negative": 0},
                    "topics": [{"name": "Audio", "mentions": 1, "summary": "Audio"}],
                    "pain_points": [], "questions": [], "notable_quotes": [],
                })
            captured["reduce"] = user
            return "# Отчёт\n\nКратко."

    monkeypatch.setattr("app.services.analyzer_service.create_provider", lambda config: FakeProvider())
    comments = [Comment(comment_id="1", video_id="vid12345678", text="This video is great and the audio is good")]
    video = Video(video_id="vid12345678", title="English video", channel_title="English channel")
    result = await run_analysis(
        "vid12345678", comments, video, LLMConfig(provider="openai", model="test-model"), language="ru",
    )

    assert captured["map"] and "strictly in Russian" in captured["map"][0]
    assert "strictly in Russian" in captured["reduce"]
    assert result["summary"]["language"] == "Russian"
