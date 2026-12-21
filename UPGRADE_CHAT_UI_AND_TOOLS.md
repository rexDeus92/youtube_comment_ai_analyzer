# UPGRADE_CHAT_UI_AND_TOOLS.md — Minimalist Chat UI (Claude/ChatGPT Style), Multi-API Profiles, Keyless Scraper & AI Tools

Inspect the existing repository first. If any part of the keyless YouTube scraper (`youtube-comment-downloader` + `yt-dlp`) is not yet implemented, implement it as well so the entire app works without a YouTube API key.

---

## 1. UI/UX Redesign: Minimalist Chat Interface (Claude / ChatGPT Style)

Replace the cluttered dashboard/multi-tab layout with a **clean, minimalist, single-flow conversational interface** inspired by Claude.ai and ChatGPT.

### 1.1. Visual Cleanliness Rules (CRITICAL)
- **Remove ALL clutter and micro-copy:** Remove decorative eyebrows, subtitles, step-by-step instructional banners (`"HOW IT WORKS"`, `"AUDIENCE RESEARCH / INSIGHTS"`, `"THE EMOTIONAL MIX"`, `"READ THE ROOM, NOT JUST THE NUMBERS"`, etc.).
- Keep typography clean, airy, and readable (`max-width: 820px` centered chat column).
- Support Dark / Light theme toggle quietly in the sidebar footer.

### 1.2. Layout Structure
1. **Collapsible Left Sidebar (`~260px`):**
   - `+ New Chat` button at the top.
   - History list of analyzed videos / chat sessions (loaded from SQLite/local state — clicking one reopens that video's conversation).
   - Bottom section: **`API Connections`** button (opens the Multi-API modal/drawer) + Theme toggle.
2. **Main Center Chat Area:**
   - **Empty state:** Clean centered prompt ("Paste a YouTube link to analyze comments") + the bottom composer bar.
   - **Bottom Composer Bar (like Claude / ChatGPT):**
     - Textarea / input box (supports pasting a YouTube URL OR typing follow-up questions in the active video chat).
     - Inside the bottom bar (left/bottom-left of Send button): **Active Model / API Profile Selector dropdown** — lets the user switch between any of their saved API connections on the fly right inside the chat! (Also show a tiny optional sub-option `"Split Map/Reduce"` if they want one saved profile for batching and another for final output.)
     - Send button.

### 1.3. Conversational Flow Inside the Chat
1. **User pastes a YouTube URL** (e.g., `https://youtu.be/...`):
   - Appears as a clean user message bubble.
   - Assistant responds immediately with a compact **Video Card** (title, channel, thumbnail/link) + **"Set the lens"** quick-action chips & compact comment limit selector (`200`, `500`, `1000`, `2500`, `All`) + optional `Output language` (`Auto`, `RU`, `EN`):
     - `Боли и критика` (Pain points)
     - `Вопросы зрителей` (Audience questions)
     - `Общий срез` (Summary)
     - `Идеи и запросы` (Ideas & requests)
   - Clicking any lens button (OR typing a custom prompt in the chat box) starts the analysis.
2. **Live Progress Inside the Chat Message (Claude "Thinking/Working" style):**
   - Inside the assistant's reply bubble, show a sleek, **collapsible live status block** (auto-expanded while running, auto-collapses or stays neatly toggleable when done):
     - Shows real-time SSE steps: fetching video metadata → scraping comments (`50... 100... 200... 500...`) → filtering spam → running Map batches → synthesizing final answer.
     - XSS-safe (`textContent` only).
3. **Analysis Result Directly in Chat:**
   - Renders cleanly inside the same assistant bubble using the **ultra-concise readable format** (e.g., for Pain Points: **Title → 1–2 sentence summary → verbatim quotes**, strictly in the comments' language, zero fluff).
   - Include a compact, understated sentiment summary bar / collapsible mini-chart (Positive / Neutral / Negative % + top topics) so it doesn't overwhelm the chat.
   - Subtle action buttons below the message: `Copy`, `Export .md`, `Export .csv`.
4. **Follow-up Chat in the Same Thread:**
   - User can immediately type follow-up questions in the composer (e.g., *"Что писали про цену?"*, *"Дай ещё 5 цитат про звук"*), switch the API model dropdown if desired, and continue chatting with the cached comments via `/api/chat`.

---

## 2. Multi-API Connections Manager (Multiple Providers & Keys Simultaneously)

Replace the single-provider settings form with a **Multi-Profile API Manager** (`API Connections` modal/drawer):

- Users can **add, edit, test, and delete multiple API profiles** simultaneously (stored in `localStorage`, plus any pre-configured `.env` keys surfaced as ready-to-use profiles).
- Each profile contains:
  - `id` (UUID)
  - `name` (e.g., `"NIM Lightning"`, `"NIM Ultra"`, `"Gemma 4 Free"`, `"Claude Sonnet"`, `"My Qwen"`)
  - `provider`: `nvidia_nim`, `openai`, `anthropic`, `google_genai`, `alibaba_qwen`, `custom_openai`
  - `api_key` (masked input with show/hide)
  - `model` (preset dropdown + refresh from `/v1/models` button for NIM/OpenAI-compat + custom model input)
  - `base_url` (for NVIDIA NIM, Alibaba Qwen region presets, Ollama/OpenRouter)
  - `enable_thinking` toggle (for Nemotron/reasoning models)
- Include a **"Test"** button on every profile card + **"Refresh Models"** (`GET /v1/models`) for NIM/Custom OpenAI.
- Keep **YouTube Data API Key** purely optional inside an `"Optional: YouTube Official API Key"` collapsed section (note clearly: *"Not required — keyless scraper is active by default"*).

### Preserve All 2026 Backend LLM Compatibility Rules:
- **NVIDIA NIM (Nemotron):** `https://integrate.api.nvidia.com/v1`, stream internally (`stream=True`) + retry 3x on `httpx.RemoteProtocolError` / `ReadError` / `ReadTimeout` with `http2=False`; `chat_template_kwargs: {"enable_thinking": false}` on Map JSON (and default OFF for concise Reduce unless toggled ON); strip `<think>...</think>`.
- **Anthropic Claude:** `anthropic-version: 2026-10-21`, `Authorization: Bearer`, NEVER send `temperature`/`top_p`/`top_k`, top-level `system`.
- **OpenAI:** `max_completion_tokens`, omit `temperature`/`top_p` on reasoning models (`o*`, `gpt-5*`, `gpt-6*`).
- **Google Gemini / Gemma:** skip `thought: true` parts, set `thinkingConfig: {"thinkingLevel": "MINIMAL"}` for `gemma-4*` & JSON Map steps; prepend `system` into first `user` message for `gemma*` models.
- **Alibaba Qwen:** Chat Completions only, region-specific Base URL presets.

---

## 3. Ensure Keyless YouTube Scraper is Active (No API Key Needed)

If not already implemented in `app/services/youtube_service.py`:
- Add `youtube-comment-downloader` and `yt-dlp` to `requirements.txt`.
- Make `youtube_api_key` optional everywhere (`None` by default).
- Fetch metadata via `yt-dlp` (with keyless YouTube `oEmbed` fallback).
- Fetch comments via `youtube-comment-downloader` in a worker thread pushing live `youtube_page` progress every ~50 comments, with automatic fallback to `yt-dlp` (`getcomments=True`, `max_comments`) if primary fails.
- Fix any duplicate SSE log emissions so every step appears once.
- Server default port: use `8050` (instead of `8000` to avoid local vLLM/NIM scanners polling `/health` and `/v1/models`). Keep `/api/health` and `/health` returning `200 OK`.

---

## 4. Dual Interface for AI Agents: MCP Server + CLI (Open-Source Ready)

Keep the core services reusable so AI agents (OpenCode, Claude Code, Claude Desktop, Cursor) can also drive this tool:
1. Add `mcp>=2.0.0` to `requirements.txt`.
2. Create `app/mcp_server.py` using **`from mcp.server.mcpserver import MCPServer`** (NOT deprecated `FastMCP` from `mcp.server.fastmcp`, which was removed in `mcp >= 2.0.0`):
   - Tools: `get_youtube_video_info`, `fetch_youtube_comments`, `search_cached_comments`, `analyze_youtube_comments`.
   - Keep `stdout` strictly clean for MCP JSON-RPC (log only to `stderr`).
3. Create `app/cli.py` (`python -m app.cli fetch|analyze|search ... --format json|md`).
4. Update `README.md` with clear installation, chat UI usage, Multi-API setup, and OpenCode (`opencode.json`) / Claude / Cursor MCP config examples.

---

## 5. Verification
1. Install dependencies: `pip install -r requirements.txt`
2. Verify MCP import: `python -c "from app.mcp_server import mcp; print('MCP OK')"`
3. Run all tests: `pytest -v` (ensure scraper fallback, NIM retry on `RemoteProtocolError`, Gemma `thought: true` filtering, concise output parsing, and CLI/MCP tools are covered and pass).
4. Start FastAPI (`uvicorn app.main:app --port 8050`) and verify the new Chat UI loads with zero console errors.