"""Comment normalization, language-aware map/reduce analysis and chat context selection."""
import asyncio
import json
import logging
import re
import time
import uuid
from collections import Counter
from datetime import datetime
from typing import Awaitable, Callable
from app.database import database
from app.models.schemas import Comment, Video, LLMConfig
from app.services.llm.factory import create_provider
from app.services.llm.base import extract_json, LLMError
from app.services.youtube_service import YouTubeService

Progress = Callable[[dict], Awaitable[None]]
logger = logging.getLogger(__name__)

MAP_INSTRUCTIONS = """Analyze ONLY the comments supplied below and return one strict JSON object with this exact shape:
{
  "sentiment": {"positive": 0, "neutral": 0, "negative": 0},
  "topics": [{"name": "short real theme from the comments", "mentions": 0, "summary": "one short sentence"}],
  "pain_points": ["short complaint or friction point stated in the comments"],
  "questions": ["verbatim question asked by a viewer"],
  "notable_quotes": ["verbatim quote from the comments"]
}

Rules:
- Count every comment exactly once in sentiment (positive + neutral + negative = number of comments).
- Extract 3 to 6 distinct themes/topics per batch (use fewer only when the comments genuinely contain fewer themes). Never collapse the whole batch into one generic topic. Set mentions to the number of comments that mention that theme.
- Use real names and real mention counts taken from the comments below.
- Every quote must be verbatim from the comments. Never invent quotes or topics.
- Never invent or copy placeholder words such as "string", "example", "name" or "summary".
- Return only the JSON object: no markdown fences, no reasoning, no commentary."""

REPAIR_INSTRUCTIONS = """Your previous answer could not be parsed as the required JSON object.
Return ONLY one valid JSON object with real values extracted from the comments. Replace every placeholder
with actual text from the comments. Do not use the word "string" as a value, do not add markdown fences,
and do not include any reasoning or commentary."""

# Backward-compatible schema description (no concrete placeholder values).
MAP_SCHEMA = ('{"sentiment":{"positive":<integer>,"neutral":<integer>,"negative":<integer>},'
              '"topics":[{"name":"<real short theme>","mentions":<integer>,"summary":"<one short sentence>"}],'
              '"pain_points":["<real complaint>"],"questions":["<verbatim question>"],'
              '"notable_quotes":["<verbatim quote>"]}')

GOAL_PRESETS = {
    "general": """Report format — exactly three ultra-short blocks, nothing else:
## Main takeaway
2–3 sentences with the strongest overall signal.
## Key themes and pros / cons
For each theme: **Theme name** — one sentence. Then 1–2 short verbatim quotes as blockquotes.
## Top 3 audience requests
Exactly three one-line bullets.""",
    "critique": """Report format — ONLY a numbered list of 5–10 pain points:
### 1. [Short pain-point title — 3–6 words]
**Essence:** 1–2 short sentences explaining the problem viewers describe.
**Quotes:**
> “exact quote from a comment”
> “exact quote from a comment”
Nothing else: no intro paragraph, no conclusion, no methodology notes.""",
    "questions": """Report format — ONLY a numbered list of recurring or important audience questions:
### 1. [Question essence — one short line]
**Context:** one short sentence explaining what viewers want to know.
**Quotes:**
> “exact question quote from a comment”
> “exact question quote from a comment”
Nothing else.""",
    "controversy": """Report format — ONLY these three compact blocks:
## Main fault lines
A short bullet list of the opposing positions, each with 1 verbatim quote.
## What is agreed on
A short bullet list of shared ground.
## Flashpoints
The 3–5 strongest tension points, one line each with 1 short quote.
Nothing else: no intro, no conclusion, no methodology notes.""",
    "ideas": """Report format — ONLY a numbered list of audience ideas and requests:
### 1. [Idea title — 3–6 words]
**Essence:** 1–2 short sentences describing the suggestion.
**Quotes:**
> “exact quote from a comment”
> “exact quote from a comment”
Nothing else.""",
}

_LANGUAGE_ALIASES = {
    "auto": None, "same": None, "": None,
    "ru": "Russian", "rus": "Russian", "russian": "Russian",
    "en": "English", "eng": "English", "english": "English",
    "es": "Spanish", "spanish": "Spanish",
    "de": "German", "german": "German",
    "fr": "French", "french": "French",
    "pt": "Portuguese", "portuguese": "Portuguese",
    "it": "Italian", "italian": "Italian",
    "uk": "Ukrainian", "ukrainian": "Ukrainian",
    "tr": "Turkish", "turkish": "Turkish",
    "ar": "Arabic", "arabic": "Arabic",
    "hi": "Hindi", "hindi": "Hindi",
    "ja": "Japanese", "japanese": "Japanese",
    "ko": "Korean", "korean": "Korean",
    "zh": "Chinese", "chinese": "Chinese",
}

# The two selectable languages are forced: "ru" always produces a Russian
# report and "en" always produces an English one, regardless of comment/video
# language. "auto"/empty keeps the comment-language detection.
_AUTO_LANGUAGE_VALUES = {"auto", "same", "detect", "авто", "автоматически"}
_RU_LANGUAGE_VALUES = {"ru", "rus", "russian", "русский", "рус", "ру"}
_EN_LANGUAGE_VALUES = {"en", "eng", "english", "английский", "англ", "en-us", "en-gb"}
_FORCED_LANGUAGES = {"ru": "Russian", "en": "English"}

_PLACEHOLDERS = {
    "", "string", "example", "topic", "theme", "name", "summary", "text", "quote",
    "n/a", "na", "none", "null", "undefined", "...", "…", "todo", "tbd",
}
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
_LATIN = re.compile(r"[A-Za-z]")
_LATIN_STOPWORDS = {
    "English": {"the", "and", "this", "that", "you", "are", "is", "was", "with", "have", "but", "not", "they", "from", "what", "for"},
    "Spanish": {"que", "los", "las", "una", "por", "para", "con", "pero", "muy", "esto", "este", "el", "como", "más", "está", "es", "en"},
    "Portuguese": {"que", "não", "uma", "para", "com", "isso", "muito", "mas", "está", "é", "os", "as"},
    "French": {"les", "des", "une", "est", "pas", "pour", "avec", "mais", "très", "ce", "que", "dans"},
    "German": {"der", "die", "das", "und", "ist", "nicht", "mit", "für", "aber", "sehr", "ein", "eine"},
    "Italian": {"che", "gli", "una", "per", "con", "non", "molto", "ma", "questo", "sono", "è", "il"},
}


def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def estimate(comments: list[Comment | dict], chunk_size: int = 100, token_limit: int = 12000):
    chars = sum(len(c.text if isinstance(c, Comment) else c.get("text", "")) for c in comments)
    tokens = int(chars / 3.5)
    chunks = 0
    count, chunk_tokens = 0, 0
    for comment in comments:
        text = _format_comment(comment)
        item_tokens = max(1, int(len(text) / 3.5))
        if count and (count >= chunk_size or chunk_tokens + item_tokens > token_limit):
            chunks += 1; count, chunk_tokens = 0, 0
        count += 1; chunk_tokens += item_tokens
    if count: chunks += 1
    return {"comment_count": len(comments), "character_count": chars, "estimated_tokens": tokens, "estimated_chunks": chunks}


def _text(c): return c.text if isinstance(c, Comment) else c.get("text", "")
def _format_comment(c):
    if isinstance(c, Comment): author, likes, date, text = c.author, c.likes, c.published_at, c.text
    else: author, likes, date, text = c.get("author", ""), c.get("likes", 0), c.get("published_at", ""), c.get("text", "")
    text = re.sub(r"\s+", " ", text).strip()
    return f"[author:{author} likes:{likes} date:{date}] {text}"


def _is_link_spam(text: str) -> bool:
    return bool(
        re.fullmatch(r"https?://\S+", text, flags=re.I)
        or (len(re.findall(r"https?://|www\.", text, flags=re.I)) > 0 and len(text) < 100)
    )


def filter_comments(comments, filter_spam: bool = False):
    """Deduplicate/normalize comments and return clean items plus transparent counters."""
    seen, result = set(), []
    duplicates = spam = 0
    for c in comments:
        text = re.sub(r"\s+", " ", _text(c)).strip()
        key = text.casefold()
        if not text: continue
        if key in seen:
            duplicates += 1
            continue
        if filter_spam and _is_link_spam(text):
            spam += 1
            continue
        seen.add(key); result.append(c)
    return result, {
        "fetched": len(comments),
        "kept": len(result),
        "spam_removed": spam,
        "duplicates_removed": duplicates,
    }


def prepare_comments(comments, filter_spam=False):
    return filter_comments(comments, filter_spam)[0]


def chunk_comments(comments, chunk_size=100, token_limit=12000):
    chunks, current, tokens = [], [], 0
    for comment in comments:
        line = _format_comment(comment); estimate_tokens = max(1, int(len(line) / 3.5))
        if current and (len(current) >= chunk_size or tokens + estimate_tokens > token_limit):
            chunks.append(current); current, tokens = [], 0
        current.append(line); tokens += estimate_tokens
    if current: chunks.append(current)
    return chunks


def detect_language(comments) -> str | None:
    """Small, transparent language heuristic used for the ``Auto`` option.

    Cyrillic-dominant threads resolve to Russian immediately. Latin-script
    threads are scored with stopwords; when nothing is confident we return
    ``None`` so the model itself detects the language instead of being forced
    into English.
    """
    sample = " ".join(_text(c) for c in list(comments)[:500])
    if not sample.strip(): return None
    cyrillic = len(_CYRILLIC.findall(sample))
    latin = len(_LATIN.findall(sample))
    if cyrillic >= 20 and cyrillic > latin * 0.35: return "Russian"
    words = re.findall(r"[^\W\d_]+", sample.casefold(), flags=re.UNICODE)
    if len(words) < 6: return None
    scores = {language: sum(1 for word in words if word in stops) for language, stops in _LATIN_STOPWORDS.items()}
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best, score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    if score >= 3 and score >= runner_up * 1.5: return best
    return None


def normalize_output_language(requested: str | None) -> str | None:
    """Normalize the requested report language.

    Returns ``None`` for automatic detection, ``"ru"`` / ``"en"`` for the two
    forced languages, or the cleaned free-form value for other languages.
    Accepts the browser codes, English names and native names.
    """
    value = str(requested or "auto").strip()
    lowered = value.casefold()
    if lowered in _AUTO_LANGUAGE_VALUES:
        return None
    if lowered in _RU_LANGUAGE_VALUES:
        return "ru"
    if lowered in _EN_LANGUAGE_VALUES:
        return "en"
    return value


def resolve_output_language(comments, requested: str | None) -> str | None:
    normalized = normalize_output_language(requested)
    if normalized is None:
        return detect_language(comments)
    if normalized in _FORCED_LANGUAGES:
        return _FORCED_LANGUAGES[normalized]
    alias = _LANGUAGE_ALIASES.get(normalized.casefold())
    if alias:
        return alias
    # A free-form language name was supplied by the API client.
    return normalized.title()


def language_rule(language: str | None, scope: str = "report") -> str:
    if language:
        if scope == "map":
            return (
                f"LANGUAGE RULE (STRICT): Write every topic name, pain point, question summary and description "
                f"strictly in {language}. The comments may be written in any language; still output all labels, "
                f"theme names and descriptions in {language}. Keep quotes verbatim; when a quote is not in "
                f"{language}, append a short {language} translation in parentheses."
            )
        return (
            f"LANGUAGE RULE (STRICT): Write 100% of your response — every heading, section title, topic name "
            f"(including the names shown in the Top Themes chart), label, description, summary and conclusion — "
            f"strictly in {language}. Do not answer in the language of the comments unless it is {language}. "
            "Translate the section headings. Keep every quote verbatim exactly as written in the comments; "
            f"you may append a short {language} translation in parentheses. Do not add prose in other languages."
        )
    if scope == "map":
        return (
            "LANGUAGE RULE: Detect the primary language of the comments and write every topic name, pain point, "
            "question summary and description strictly in that language. Keep quotes verbatim; if a quote is in "
            "another language, append a short translation in parentheses in the detected language."
        )
    return (
        "LANGUAGE RULE: Detect the primary language of the comments below (Russian, English, Spanish, etc.) and "
        "write 100% of your response — all headings, section titles, topic names (including Top Themes), labels, "
        "descriptions and conclusions — strictly in THAT language. Keep every quote verbatim exactly as written; "
        "you may append a short translation in parentheses. Do not add prose in other languages."
    )


def _clean_text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().strip('"').strip("'")


def _is_placeholder(value) -> bool:
    text = _clean_text(value).casefold()
    return text in _PLACEHOLDERS or bool(re.fullmatch(r"<[^>]+>", text))


def _as_count(value, default=0) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        number = int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return default
    return max(0, number)


def _as_mapping(value) -> dict:
    """Coerce a model field that should be an object.

    Models occasionally return ``null``, a JSON-encoded string or a list of
    key/value objects where a dict is expected. None of those may reach
    ``.get`` unchecked.
    """
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text[:1] == "{":
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                return {}
            if isinstance(parsed, dict):
                return parsed
        return {}
    if isinstance(value, (list, tuple)):
        merged: dict = {}
        for item in value:
            if isinstance(item, dict):
                merged.update(item)
        return merged
    return {}


def _as_list(value) -> list:
    """Coerce a model field that should be a list without iterating a string."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text[:1] in "[{":
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict):
                return [parsed]
        return [text]
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _text_value(value) -> str:
    """Extract readable text from a string or an object-shaped model value."""
    if isinstance(value, dict):
        for key in ("text", "quote", "value", "name", "summary", "question", "pain_point"):
            candidate = value.get(key)
            if candidate:
                return _clean_text(candidate)
        return ""
    return _clean_text(value)


def sanitize_map_result(result, comment_count: int | None = None) -> dict:
    """Validate a raw Map response and drop placeholder/noise values.

    Every field is normalized defensively: models sometimes return ``null``, a
    scalar string, a numeric string, or an entire nested object encoded as a
    string. A wrong *field* type never raises — only a batch with no usable
    signal does, which lets the caller retry once or skip the batch.
    """
    if isinstance(result, list):
        result = next((item for item in result if isinstance(item, dict)), None)
    if not isinstance(result, dict):
        raise ValueError("Map response is not a JSON object")

    raw_sentiment = _as_mapping(result.get("sentiment"))
    sentiment = {key: _as_count(raw_sentiment.get(key, 0)) for key in ("positive", "neutral", "negative")}

    topics, seen = [], set()
    for entry in _as_list(result.get("topics")):
        if isinstance(entry, str):
            entry = {"name": entry}
        if not isinstance(entry, dict):
            continue
        name = _clean_text(entry.get("name") or entry.get("topic") or entry.get("title"))
        summary = _clean_text(entry.get("summary") or entry.get("description"))
        if _is_placeholder(name):
            continue
        if summary and _is_placeholder(summary):
            summary = ""
        mentions = max(1, _as_count(entry.get("mentions", entry.get("count")), 0))
        key = name.casefold()
        if key in seen:
            for item in topics:
                if item["name"].casefold() == key:
                    item["mentions"] += mentions
            continue
        seen.add(key)
        topics.append({"name": name, "mentions": mentions, "summary": summary})

    def clean_list(values, limit):
        cleaned = []
        for value in _as_list(values):
            text = _text_value(value)
            if not text or _is_placeholder(text):
                continue
            if text not in cleaned:
                cleaned.append(text)
            if len(cleaned) >= limit:
                break
        return cleaned

    pain = clean_list(result.get("pain_points"), 30)
    questions = clean_list(result.get("questions"), 30)
    quotes = clean_list(result.get("notable_quotes"), 20)
    if not topics and not pain and not questions and not quotes and not any(sentiment.values()):
        raise ValueError("Map response contained no usable signal")
    return {"sentiment": sentiment, "topics": topics, "pain_points": pain, "questions": questions, "notable_quotes": quotes}


def build_map_prompt(lines: list[str], language: str | None) -> str:
    return (f"{language_rule(language, scope='map')}\n\n{MAP_INSTRUCTIONS}\n\nComments ({len(lines)}):\n" + "\n".join(lines))


def _select_raw_comments(comments, limit_chars: int = 12000) -> str:
    """Always give the Reduce model some verbatim evidence, even on tiny threads."""
    lines, chars = [], 0
    for c in comments:
        line = _format_comment(c)
        if lines and chars + len(line) > limit_chars: break
        lines.append(line); chars += len(line)
    return "\n".join(lines)


def resolve_goal(goal: str | None, goal_preset: str | None):
    key = (goal_preset or "").strip().lower()
    if key in GOAL_PRESETS: return key, GOAL_PRESETS[key]
    legacy = (goal or "").strip().lower()
    if legacy in GOAL_PRESETS: return legacy, GOAL_PRESETS[legacy]
    return "custom", ""


def build_reduce_prompt(video_data: dict, goal: str, goal_preset: str, language: str | None, aggregate: dict, comments, total: int) -> str:
    preset_key, preset = resolve_goal(goal, goal_preset)
    if preset_key == "custom":
        instruction = (f"User request: {goal or 'Summarize the audience reaction.'}\n"
                       "Be concise: use short bullets and verbatim quotes. No meta-commentary, no methodology notes.")
    else:
        instruction = preset + "\nTranslate the headings/labels into the target language, keep the structure."
    raw = _select_raw_comments(comments)
    return (
        f"Video: {video_data.get('title', '')} by {video_data.get('channel_title', '')}\n"
        f"Description: {str(video_data.get('description', ''))[:1200]}\n"
        f"Comments analyzed: {total}\n\n"
        f"{language_rule(language)}\n\n"
        f"{instruction}\n\n"
        "Hard rules:\n"
        "- Output the report exactly once, starting directly with the first section.\n"
        "- No preamble, no closing summary, no repeated sections, no 'End of Report', no 'Data Integrity Note'.\n"
        "- Use only evidence from the supplied map data and comments; never invent facts or quotes.\n"
        "- Write every heading, topic name (including the Top Themes chart names), description and conclusion "
        "in the target language required above, even when the video and comments are in another language.\n"
        "- Keep it short, scannable and zero-fluff.\n\n"
        f"Validated aggregated map data (real counts):\n{json.dumps(aggregate, ensure_ascii=False)}\n\n"
        f"Verbatim comments sample:\n{raw}"
    )


async def _with_retry(call, on_retry: Callable[[float, int], Awaitable[None]] | None = None):
    for attempt in range(4):
        try: return await call()
        except LLMError as exc:
            if exc.status_code != 429 or attempt == 3: raise
            delay = 0.5 * (2 ** attempt)
            if on_retry: await on_retry(delay, attempt + 1)
            await asyncio.sleep(delay)


async def analyze(video_id: str, comments: list[Comment | dict], video: Video | dict, llm: LLMConfig, *, goal="General audience sentiment and summary", goal_preset: str | None = None, language: str | None = "auto", map_llm: LLMConfig | None=None, filter_spam=False, progress: Progress | None=None):
    started = time.monotonic()

    async def emit(stage: str, message: str, **meta):
        if progress:
            await progress({
                "event": stage, "stage": stage, "log_message": message,
                "timestamp": _stamp(), "meta": meta,
            })

    clean, filter_stats = filter_comments(comments, filter_spam)
    if not clean:
        raise ValueError("No comments available to analyze")
    chunks = chunk_comments(clean)
    preflight = estimate(clean)
    resolved_language = resolve_output_language(clean, language)
    preset_key, _ = resolve_goal(goal, goal_preset)
    # The free NVIDIA NIM gateway throttles four parallel generations, so Map
    # batches run two at a time there; other providers keep the faster default.
    map_provider = str((map_llm.provider if map_llm else llm.provider) or "").lower()
    concurrency = 2 if map_provider in {"nvidia", "nvidia_nim"} else 4

    if progress:
        await progress({
            "event": "fetching", "stage": "fetching",
            "log_message": f"Prepared {len(clean)} comments for analysis.",
            "timestamp": _stamp(), "meta": preflight, **preflight,
        })
    await emit(
        "filtering",
        f"Cleaning and spam filtering: kept {filter_stats['kept']} "
        f"(removed spam/links: {filter_stats['spam_removed']}, duplicates: {filter_stats['duplicates_removed']}).",
        **filter_stats,
    )
    avg_tokens = int((preflight["estimated_tokens"] / len(chunks))) if chunks else 0
    await emit(
        "chunking",
        f"Prepared {len(chunks)} analysis batch{'es' if len(chunks) != 1 else ''} (~{avg_tokens} tokens each).",
        total_chunks=len(chunks), avg_tokens=avg_tokens, concurrency=concurrency,
    )

    primary = create_provider(llm)
    mapper = create_provider(map_llm) if map_llm else primary
    map_model = (map_llm.model if map_llm else llm.model)
    semaphore = asyncio.Semaphore(concurrency)

    async def map_one(index, lines):
        async with semaphore:
            await emit(
                "map_start",
                f"AI [{map_model}] is reading batch {index}/{len(chunks)}…",
                batch=index, total=len(chunks), model=map_model,
            )

            async def note_retry(delay, attempt):
                await emit(
                    "map_retry",
                    f"Rate limit (429) on batch {index}/{len(chunks)}; pausing {delay:.1f}s…",
                    batch=index, total=len(chunks), delay=round(delay, 1), attempt=attempt,
                )

            prompt = build_map_prompt(lines, resolved_language)
            result = None
            for attempt in range(2):
                try:
                    raw = await _with_retry(
                        lambda: mapper.generate(
                            "You are a careful comment analyst. Extract only what the comments say and return valid JSON.",
                            prompt, json_mode=True, max_tokens=4096, temperature=0.0, enable_thinking=False,
                        ),
                        on_retry=note_retry,
                    )
                    result = sanitize_map_result(extract_json(raw), len(lines))
                except (ValueError, TypeError, AttributeError, KeyError):
                    if attempt == 0:
                        await emit(
                            "map_retry",
                            f"Malformed JSON on batch {index}/{len(chunks)}; retrying once with a strict JSON repair instruction…",
                            batch=index, total=len(chunks), attempt=2,
                        )
                        prompt = f"{REPAIR_INSTRUCTIONS}\n\nComments:\n" + "\n".join(lines)
                        continue
                    await emit(
                        "chunk_failed",
                        f"Batch {index}/{len(chunks)} failed: no usable JSON. Skipping it instead of inventing placeholder data.",
                        batch=index, total=len(chunks),
                    )
                    return None
                except Exception as exc:
                    # A provider/transport failure in one batch must never abort
                    # the whole analysis: warn and keep the successful batches.
                    logger.warning(
                        "Map batch %s/%s failed: %s: %s",
                        index, len(chunks), type(exc).__name__, exc,
                    )
                    await emit(
                        "chunk_failed",
                        f"Batch {index}/{len(chunks)} failed ({type(exc).__name__}: {exc}). "
                        "Continuing with the remaining batches.",
                        batch=index, total=len(chunks), error=type(exc).__name__,
                    )
                    return None
                else:
                    break
            if result is None: return None
            positive = result["sentiment"]["positive"]
            neutral = result["sentiment"]["neutral"]
            negative = result["sentiment"]["negative"]
            topics_count = len(result["topics"])
            message = (f"Batch {index}/{len(chunks)} done — positive: {positive}, neutral: {neutral}, "
                       f"negative: {negative}, topics: {topics_count}")
            # One event per finished batch. The legacy `chunk_done` name is kept
            # for older clients while `stage` drives the live pipeline UI, so the
            # same log line is never emitted twice.
            if progress:
                await progress({
                    "event": "chunk_done", "stage": "map_done", "chunk": index, "total": len(chunks),
                    "log_message": message, "timestamp": _stamp(),
                    "meta": {"batch": index, "total": len(chunks), **result["sentiment"], "topics": topics_count},
                })
            return result

    if chunks:
        gathered = await asyncio.gather(
            *(map_one(i + 1, chunk) for i, chunk in enumerate(chunks)),
            return_exceptions=True,
        )
        mapped = []
        for index, item in enumerate(gathered, start=1):
            if isinstance(item, BaseException):
                logger.warning(
                    "Map batch %s/%s crashed: %s: %s",
                    index, len(chunks), type(item).__name__, item,
                )
                await emit(
                    "chunk_failed",
                    f"Batch {index}/{len(chunks)} crashed ({type(item).__name__}: {item}). "
                    "Continuing with the remaining batches.",
                    batch=index, total=len(chunks), error=type(item).__name__,
                )
            elif item:
                mapped.append(item)
    else:
        mapped = []

    sentiment = Counter({"positive": 0, "neutral": 0, "negative": 0})
    topic_counts, topic_summaries = Counter(), {}
    pain, questions, quotes = [], [], []
    for result in mapped:
        for key in sentiment: sentiment[key] += int(result.get("sentiment", {}).get(key, 0) or 0)
        for topic in result.get("topics", []):
            name = str(topic.get("name", "")).strip()
            if name:
                topic_counts[name] += int(topic.get("mentions", 0) or 0)
                topic_summaries.setdefault(name, topic.get("summary", ""))
        pain.extend(map(str, result.get("pain_points", [])))
        questions.extend(map(str, result.get("questions", [])))
        quotes.extend(map(str, result.get("notable_quotes", [])))
    aggregate = {
        "sentiment": dict(sentiment),
        "topics": [{"name": n, "mentions": v, "summary": topic_summaries[n]} for n, v in topic_counts.most_common(12)],
        "pain_points": pain[:30],
        "questions": questions[:30],
        "notable_quotes": quotes[:20],
    }

    video_data = video.model_dump() if isinstance(video, Video) else video
    if not mapped:
        await emit("warning", "No batch returned usable structured data; the report will rely on verbatim comments only.", reason="no_map_data")
    if progress:
        await progress({
            "event": "reducing", "stage": "reduce_start",
            "log_message": f"AI [{llm.model}] is assembling the final structured report…",
            "timestamp": _stamp(), "meta": {"model": llm.model},
        })
    reduce_prompt = build_reduce_prompt(video_data, goal, preset_key, resolved_language, aggregate, clean, len(clean))
    report = await primary.generate(
        "You are a concise audience research analyst. Output only the requested report in the target language. "
        "Distinguish evidence from inference; never output your reasoning.",
        reduce_prompt, max_tokens=8192, temperature=1.0,
        enable_thinking=llm.enable_thinking, reasoning_budget=llm.reasoning_budget,
    )
    summary = {
        **aggregate, "comment_count": len(clean),
        "avg_likes": round(sum((c.likes if isinstance(c, Comment) else c.get("likes", 0)) for c in clean) / len(clean), 2) if clean else 0,
        "video": video_data, "language": resolved_language or "auto", "goal_preset": preset_key,
        **preflight,
    }
    analysis_id = str(uuid.uuid4())
    await database.save_analysis(analysis_id, video_id, report, summary, llm.model)
    elapsed = time.monotonic() - started
    if progress:
        await progress({
            "event": "complete", "stage": "complete",
            "log_message": f"Done in {elapsed:.1f}s!",
            "timestamp": _stamp(),
            "analysis_id": analysis_id, "report": report, "summary": summary, "model": llm.model,
            "meta": {"analysis_id": analysis_id, "elapsed_sec": round(elapsed, 1)},
        })
    return {"analysis_id": analysis_id, "report": report, "summary": summary, "model": llm.model}


async def chat(video_id: str, question: str, llm: LLMConfig, analysis_id: str | None = None):
    comments = await database.get_comments(video_id)
    summary = None
    if analysis_id:
        record = await database.get_analysis(analysis_id)
        if record and record["video_id"] == video_id: summary = record
    terms = {w.casefold() for w in re.findall(r"[\w']+", question) if len(w) > 2}
    ranked = sorted(comments, key=lambda c: sum(w in c["text"].casefold() for w in terms), reverse=True)
    selected, chars = [], 0
    for c in ranked:
        line = _format_comment(c)
        if chars + len(line) > 40000: continue
        selected.append(line); chars += len(line)
    context = "\n".join(selected)
    language = detect_language(comments)
    system = "Answer based only on the supplied video analysis and comments. Be clear when evidence is insufficient."
    if language: system += f" Answer in {language}, the language of the comments."
    if summary: system += "\nPrior report:\n" + summary["report"][:12000]
    response = await create_provider(llm).generate(system, f"Question: {question}\nRelevant comments:\n{context}", max_tokens=4096, enable_thinking=llm.enable_thinking)
    return {"answer": response}
