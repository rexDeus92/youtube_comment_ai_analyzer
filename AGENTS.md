# AGENTS.md — YouTube AI Comment Analyzer

## 1. Project Overview
Build a local-first web application for fetching and analyzing YouTube video comments using multiple LLM providers with user-supplied API keys.
The application runs as a Python **FastAPI** backend serving a clean, modern single-page web UI (HTML + Tailwind CSS + Vanilla JS + Chart.js) with **no Node.js build step required**, making it effortless to clone from GitHub and run locally.

---

## 2. Tech Stack & Dependencies
- **Language:** Python 3.11+
- **Backend:** FastAPI, Uvicorn, Pydantic v2, httpx (async HTTP client), aiosqlite (local SQLite cache)
- **Frontend:** Static HTML5 + Tailwind CSS (CDN) + Vanilla ES6 JS + Chart.js (CDN), served by FastAPI
- **Testing:** pytest, pytest-asyncio, respx (or unittest.mock for HTTP mocking)
- **Packaging & Config:** `requirements.txt`, `.env.example`, `.gitignore`, `README.md`

Keep dependencies minimal. **Do NOT use heavy wrapper libraries like `litellm` or deprecated SDKs like `google-generativeai`.** Implement clean, explicit async `httpx` adapters in `app/services/llm/` so every header, endpoint, and breaking API parameter is 100% transparent and controllable.

---

## 3. Target Repository Structure
```text
youtube-ai-analyzer/
├── AGENTS.md
├── README.md
├── .env.example
├── .gitignore
├── requirements.txt
├── app/
│   ├── __init__.py
│   ├── main.py                  # FastAPI app, static files, lifespan, CORS
│   ├── config.py                # Settings & env loading
│   ├── database.py              # SQLite cache for videos, comments, analyses
│   ├── models/
│   │   └── schemas.py           # Pydantic request/response schemas
│   ├── routers/
│   │   ├── health.py            # /api/health, test-youtube, test-llm, /api/models/list
│   │   ├── youtube.py           # /api/youtube/fetch & /api/youtube/cached
│   │   └── analyze.py           # /api/analyze (SSE stream), /api/chat, /api/export
│   └── services/
│       ├── youtube_service.py   # YouTube Data API v3 fetcher + URL parser
│       ├── analyzer_service.py  # Chunking, token estimation, Map-Reduce, Q&A chat
│       └── llm/
│           ├── base.py          # Abstract LLMProvider + <think> stripper + JSON extractor
│           ├── openai_compat.py # OpenAI, NVIDIA NIM (Nemotron), Alibaba Qwen, Ollama, OpenRouter
│           ├── anthropic_api.py # Anthropic Claude (Messages API 2026-10-21)
│           ├── google_genai.py  # Google Gemini & Google Gemma (Generative Language API)
│           └── factory.py       # Provider router by provider_id
├── static/
│   ├── index.html               # Main Web UI (Settings, Analyze, Results, Chat tabs)
│   ├── app.js                   # Frontend state, localStorage key mgmt, SSE progress, Chart.js
│   └── styles.css               # Custom polish & dark/light theme styles
└── tests/
    ├── test_youtube_service.py
    ├── test_llm_adapters.py
    └── test_analyzer.py
```

---

## 4. Critical API Specifications & 2026 Compatibility Rules
Implement these exact rules to prevent `400`, `401`, and `404` errors across all providers:

### 4.1. YouTube Data API v3 (`youtube_service.py`)
- Auth: Simple API Key (`key={youtube_api_key}` query param). No OAuth2 needed for public comments.
- URL Parser: Extract `video_id` from `youtube.com/watch?v=ID`, `youtu.be/ID`, `youtube.com/shorts/ID`, `youtube.com/live/ID`, or raw 11-char ID.
- Metadata: `GET https://www.googleapis.com/youtube/v3/videos?part=snippet,statistics&id={video_id}` (1 quota unit). Save video title, channel title, and description to give LLMs context.
- Comments: `GET https://www.googleapis.com/youtube/v3/commentThreads?part=snippet,replies&videoId={video_id}&maxResults=100&order={relevance|time}&textFormat=plainText&pageToken=...` (1 quota unit per 100 threads).
- **Do NOT use `search.list`** (strict 100/day quota limit).
- Handle errors cleanly: `commentsDisabled` (403), `quotaExceeded` (403), invalid video ID (404).
- Cache fetched comments in SQLite (`videos` and `comments` tables) so users do not waste quota re-fetching the same video.

### 4.2. NVIDIA NIM & Nemotron Family (`openai_compat.py`)
- Default Base URL: `https://integrate.api.nvidia.com/v1` (also allow custom Base URL for self-hosted NIM containers like `http://localhost:8000/v1`).
- Auth: `Authorization: Bearer {nvidia_api_key}` (`nvapi-...` from `build.nvidia.com`).
- Endpoint: `POST {base_url}/chat/completions` and `GET {base_url}/models`.
- **Dynamic Model Discovery:** Implement `GET /api/providers/nvidia-nim/models` (or generic `/api/models/list`) that calls `GET {base_url}/models` with the user's API key so the UI can dynamically populate **all** available Nemotron & NIM models (filtering/grouping `nvidia/*nemotron*` at the top, plus showing all other NIM catalog models).
- **Curated Nemotron Preset Models (small -> ultra):**
  - Small / Ultra-fast (great for Map chunking):
    - `nvidia/nemotron-3.5-bolt-e4b` (8B / 4B active, 64K context)
    - `nvidia/nemotron-3.5-lightning-30b-a3b` (Nemotron 3.5 Lightning, 30B / 3B active, up to 1M context)
    - `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` (30B / 3B active Nano reasoning)
  - Medium / Large (balanced & deep analysis):
    - `nvidia/nemotron-3.5-super-vl-120b-a12b` (Nemotron 3.5 Super VL, 120B / 12B active, up to 1M context)
    - `nvidia/nemotron-3-super-120b-a12b` (Nemotron 3 Super, 120B / 12B active)
  - Frontier / Maximum Capability:
    - `nvidia/nemotron-3-ultra-550b-a55b` (Nemotron 3 Ultra, 550B / 55B active)
- **CRITICAL Nemotron Reasoning / JSON Rules:**
  - When calling Nemotron 3 / 3.5 models for **structured JSON / Map batching**, ALWAYS pass `"chat_template_kwargs": {"enable_thinking": false}` (and `"response_format": {"type": "json_object"}` when JSON mode is requested), otherwise the model spends `max_tokens` inside `<think>...</think>` and truncates JSON.
  - For Reduce / deep reasoning or user chat, expose an optional UI toggle `"Enable Thinking / Reasoning"` (default ON for Reduce/Chat if supported, with `max_tokens >= 8192` and optional `reasoning_budget`).
  - **Response Sanitization (`base.py`):** Always strip `<think>[\s\S]*?</think>` (and orphaned `</think>` prefixes) from `choices[0].message.content` before JSON parsing or rendering the final report, while optionally exposing extracted reasoning in a collapsible "Model Thoughts" section in UI if present.
  - Use `max_tokens` (supported natively by NIM) and recommended sampling (`temperature: 0.0` for JSON Map step; `temperature: 1.0, top_p: 0.95` or provider default for freeform Reduce/Chat).

### 4.3. Anthropic Claude (`anthropic_api.py`)
- Endpoint: `POST https://api.anthropic.com/v1/messages`
- Headers:
  - `Authorization: Bearer {api_key}`
  - `anthropic-version: 2026-10-21`
  - `content-type: application/json`
- **CRITICAL (`2026-10-21` breaking change):** **NEVER send `temperature`, `top_p`, or `top_k`** in the request payload — Anthropic API `2026-10-21` rejects any request containing them with HTTP `400`.
- System prompt must be passed as top-level `"system": "..."` (not inside `"messages"`).
- Always include `"max_tokens"` (e.g., `4096` or `8192`).
- Preset models: `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-haiku-4-5` (plus custom model input).

### 4.4. OpenAI (`openai_compat.py`)
- Endpoint: `POST {base_url}/chat/completions` (default `https://api.openai.com/v1`).
- Headers: `Authorization: Bearer {api_key}`.
- Always use `max_completion_tokens` instead of deprecated `max_tokens`.
- **Reasoning models rule:** Models matching `o1`, `o3`, `o4`, `gpt-5`, `gpt-6` (or if API rejects `temperature`) must **omit** `temperature` and `top_p`. Implement automatic fallback: if a `400` response mentions unsupported `temperature` / `max_tokens`, strip/swap and retry once.
- Preset models: `gpt-5.6`, `gpt-5-mini`, `gpt-6` (plus custom input).

### 4.5. Google Gemini & Google Gemma (`google_genai.py`)
- Endpoint: `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`
- Header: `x-goog-api-key: {api_key}`.
- Both **Gemini** (`gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-4-hydrogen`) and **Gemma** (`gemma-4-26b-a4b-it`, `gemma-3-27b-it`) use this same Google AI Studio API and key.
- **CRITICAL Gemma rule:** If `"gemma"` is in `model.lower()`:
  - Do **NOT** send top-level `"systemInstruction"`. Instead, prepend the system prompt into the first `user` message text (`[System Instructions]\n{system}\n\n[User Request]\n{user}`).
  - Do **NOT** force `generationConfig.responseMimeType = "application/json"` on Gemma (only set it on Gemini models); rely on explicit JSON instructions + robust regex JSON parsing in `base.py`.

### 4.6. Alibaba Cloud Model Studio / Qwen (`openai_compat.py`)
- Uses OpenAI-compatible Chat Completions **ONLY** (`POST {base_url}/chat/completions`). Do NOT use `/responses`.
- Base URL presets in UI + editable custom URL / Workspace ID:
  - Singapore (International): `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`
  - US (Virginia): `https://dashscope-us.aliyuncs.com/compatible-mode/v1`
  - China (Beijing): `https://dashscope.aliyuncs.com/compatible-mode/v1`
  - Custom Workspace URL: `https://{workspace_id}.{region}.maas.aliyuncs.com/compatible-mode/v1`
- Note in UI: Alibaba API keys are strictly region-bound (`401 invalid_api_key` means key region != selected Base URL).
- Preset models: `qwen3.8-max`, `qwen3.8-flash`, `qwen3.7-plus` (plus custom input).

### 4.7. Custom OpenAI-Compatible (Ollama / LM Studio / OpenRouter)
- Allow provider `custom_openai` with editable `base_url` (e.g. `http://localhost:11434/v1` for local Ollama or `https://openrouter.ai/api/v1`), optional `api_key`, and custom `model` string + `"Fetch Models (/v1/models)"` button.

---

## 5. Analysis Engine (`analyzer_service.py`)
### 5.1. Pre-flight Estimation
Before calling any LLM, compute comment count, character count, and approximate token count (`len(text) / 3.5`), plus estimated number of chunks, and display to the user before or upon confirmation.

### 5.2. Map-Reduce Pipeline (for scalability to 10,000+ comments)
1. **Format & Deduplicate:** Clean whitespace, attach author/like count/date compactly (`[likes:12] text`), optionally exclude spam/link-only comments if checkbox enabled.
2. **Chunking:** Group comments into chunks of ~100 comments or max ~12,000 estimated tokens per chunk.
3. **Map Step (Async with Semaphore max concurrency = 4 + exponential backoff retry on HTTP 429):**
   - Can use either the primary model or an optional cheaper/faster "Map Model" (e.g., `nvidia/nemotron-3.5-lightning-30b-a3b`, `nvidia/nemotron-3.5-bolt-e4b`, `gemini-3.8-flash`, or `qwen3.8-flash`).
   - Prompt each chunk to return strict JSON:
     ```json
     {
       "sentiment": {"positive": 0, "neutral": 0, "negative": 0},
       "topics": [{"name": "string", "mentions": 0, "summary": "string"}],
       "pain_points": ["string"],
       "questions": ["string"],
       "notable_quotes": ["string"]
     }
     ```
   - Use a resilient JSON extractor in `base.py` (strips `<think>...</think>` blocks, strips markdown ` ```json ` fences, and parses `{...}`).
4. **Reduce Step:**
   - Aggregate numeric sentiment totals and combine all chunk summaries into one Reduce prompt sent to the main selected LLM (e.g., `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nemotron-3.5-super-vl-120b-a12b`, `claude-sonnet-5-5`, `gpt-5.6`, `qwen3.8-max`).
   - Generate a rich structured Markdown report + JSON summary for the Chart.js sentiment breakdown and top-topics bar chart.
5. **Streaming Progress (SSE):**
   - `POST /api/analyze` (or `GET /api/analyze/stream` with job ID) streams real-time progress events (`fetching`, `chunk_done (i/total)`, `reducing`, `complete`, `error`) to the UI progress bar.

### 5.3. Follow-up Q&A Chat ("Chat with Comments")
- Endpoint `POST /api/chat`: allows asking follow-up questions against the cached video comments (injecting the Reduce summary + top/relevant keyword-matched comments up to context budget).

### 5.4. Export
- `GET /api/export/{analysis_id}?format=md` -> downloads formatted Markdown report.
- `GET /api/export/{video_id}?format=csv` -> downloads UTF-8 BOM CSV of fetched comments (author, likes, date, text) cleanly for Excel.

---

## 6. Frontend UI Requirements (`static/`)
Design a clean, responsive dashboard (support Dark/Light toggle):
1. **API Configuration Drawer / Tab:**
   - YouTube Data API Key input (password-masked with show/hide toggle).
   - LLM Provider dropdown:
     - `OpenAI`
     - `NVIDIA NIM (Nemotron & All NIM Models)`
     - `Anthropic Claude`
     - `Google Gemini / Gemma`
     - `Alibaba Qwen (Model Studio)`
     - `Custom OpenAI / Ollama / OpenRouter`
   - Dynamic fields per provider:
     - Region/Base URL selector for Alibaba Qwen, NVIDIA NIM (hosted `integrate.api.nvidia.com/v1` vs local container), and Custom OpenAI.
     - Model dropdown (grouped nicely for NVIDIA NIM: *Nemotron Small/Lightning*, *Nemotron Super*, *Nemotron Ultra*, *Other NIM Models*) + **"Refresh Models from API"** button (`GET /v1/models`) + **"Custom model ID"** input.
     - Optional toggle for NVIDIA NIM / reasoning models: *"Enable Thinking/Reasoning on Final Report"*.
   - Optional toggle: *"Use a faster/cheaper model for Map batching"* (allows pairing e.g. `nemotron-3.5-lightning-30b-a3b` or `nemotron-3.5-bolt-e4b` for Map with `nemotron-3-ultra-550b-a55b` or `claude-sonnet-5-5` for Reduce).
   - **"Test Connection" buttons** for both YouTube API and selected LLM (calls `/api/health/test-youtube` and `/api/health/test-llm` with a tiny ping and displays clear success or exact error message).
   - Store keys in browser `localStorage` (with a clear "Clear Keys" button) OR load defaults from backend `.env` if set. Never log API keys in server console or save them in SQLite.
2. **Analyze Tab:**
   - YouTube URL input + Sort order (`relevance` / `time`) + Max comments (`200`, `500`, `1000`, `2500`, `5000`, `All`).
   - Checkbox: *"Filter obvious spam/links"* and *"Use cached comments if already fetched"*.
   - Analysis Goal presets:
     - General Audience Sentiment & Summary
     - Product/Content Critique, Bugs & Improvement Ideas
     - Audience Questions (for Q&A video)
     - Hate / Controversy & Polarization Breakdown
     - Custom Prompt textarea
   - Live progress bar showing current stage and chunk progress (`Chunk 3 / 12...`).
3. **Results & Chat Tab:**
   - Summary KPI cards (Total Comments Analyzed, Video Title, Avg Likes, Model Used).
   - Chart.js Doughnut chart (Positive / Neutral / Negative) + Horizontal Bar chart (Top Topics).
   - Rendered Markdown Report (safe HTML rendering, escaping raw HTML to prevent XSS from malicious YouTube comments!).
   - Export buttons: `Download Report (.md)` and `Download Comments (.csv)`.
   - Interactive Chat box at the bottom to ask custom questions about the comments.

---

## 7. Security, Code Quality & GitHub Hygiene
- **XSS Protection:** YouTube comments come from untrusted users. Escape all comment text and LLM outputs before inserting into DOM (`textContent` or strict HTML sanitizer).
- **Secret Protection:** Never print `api_key` in logs or exception tracebacks. Mask keys in any debug output.
- **`.gitignore`:** Must exclude `.env`, `.venv/`, `venv/`, `__pycache__/`, `*.pyc`, `*.db`, `*.sqlite*`, `.pytest_cache/`, `.DS_Store`, `.opencode/`.
- **`.env.example`:** Provide placeholder variables (`YOUTUBE_API_KEY=`, `NVIDIA_API_KEY=`, `OPENAI_API_KEY=`, `ANTHROPIC_API_KEY=`, `GEMINI_API_KEY=`, `DASHSCOPE_API_KEY=`, `PORT=8000`).
- **`README.md`:** Write clear documentation covering features, UI overview, how to get API keys (YouTube Data API, NVIDIA `build.nvidia.com` for NIM/Nemotron, Google AI Studio, OpenAI, Anthropic, Alibaba Model Studio), quickstart commands (`python -m venv .venv`, `pip install -r requirements.txt`, `uvicorn app.main:app --reload`), and running tests.

---

## 8. Development & Verification Commands
After generating all files, run and verify:
1. Install dependencies: `pip install -r requirements.txt`
2. Run unit tests (must all pass with mocked HTTP calls, including NVIDIA NIM `enable_thinking: false` and `<think>` tag stripping tests): `pytest -v`
3. Verify FastAPI app imports and starts cleanly: `python -c "from app.main import app; print('OK')"` and smoke-test `/api/health` using `fastapi.testclient.TestClient`.
4. Ensure `git status` shows no untracked secrets or `.db` files if initialized.