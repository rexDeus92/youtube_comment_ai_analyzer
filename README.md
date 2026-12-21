# CommentScope — YouTube AI Comment Analyzer

A local-first chat app for reading what a YouTube audience is actually saying. Paste a link, pick a lens, and get a short, quote-backed report — then keep asking follow-up questions. The FastAPI server serves a static HTML/CSS/vanilla-JavaScript interface, so there is no Node.js build step.

Comments are collected **without any YouTube API key** by default. The official Data API v3 is used only when you supply a key.

## Highlights

- **Chat, not a dashboard.** Centered conversation column, collapsible history sidebar, dark/light theme, and a single composer for links or follow-up questions.
- **Keyless comment scraping.** Metadata via `yt-dlp` with a public oEmbed fallback; comments via `youtube-comment-downloader` with a `yt-dlp` fallback. No quota, no Google Cloud project required.
- **Multi-API profiles.** Add, edit, test, and delete several connections in the browser. Switch the active model directly from the composer; optionally split Map/Reduce across two profiles.
- **Live, collapsible progress.** Video lookup, scraping, cleaning, AI batches, and report assembly stream over SSE into the assistant message, with duplicate log lines suppressed.
- **Concise reports + evidence.** Sentiment bar, top themes, verbatim quotes, copy button, and Markdown/CSV exports.
- **Follow-up chat.** Ask questions against the cached comments and the latest report — with model switching in the same thread.
- **Local SQLite cache.** Re-open an analyzed video from history without spending quota or re-scraping.
- **MCP server + CLI.** Use the analyzer from OpenCode, Claude Desktop, Cursor, or scripts.
- **2026 API rules built in.** NVIDIA NIM streaming and retries, Anthropic `2026-10-21` restrictions, OpenAI reasoning-model parameters, Gemini/Gemma thought filtering, and Alibaba region-bound Chat Completions.
- **Keys stay local.** Browser keys live in `localStorage` only. Nothing is written to SQLite or server logs.

## Quick start

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
uvicorn app.main:app --reload --port 8050
```

Open **http://127.0.0.1:8050**. Paste a YouTube URL and choose a lens: *Боли и критика*, *Вопросы зрителей*, *Общий срез*, or *Идеи и запросы* — or type your own question.

On Windows, `start.bat` launches the server on port 8050 and opens Chrome in app mode.

Optional server-side defaults live in `.env`; copy `.env.example` to `.env` if you want the UI to surface ready-made profiles.

## Getting API keys (all optional)

- **YouTube Data API v3 — optional.** Create a project in [Google Cloud Console](https://console.cloud.google.com/), enable YouTube Data API v3, and create an API key. The keyless scraper is active by default; if both scrapers fail, the key is used automatically as a fallback.
- **NVIDIA NIM / Nemotron:** [build.nvidia.com](https://build.nvidia.com/). Hosted URL: `https://integrate.api.nvidia.com/v1`. Self-hosted NIM containers can use their own base URL.
- **OpenAI:** [platform.openai.com/api-keys](https://platform.openai.com/api-keys).
- **Anthropic Claude:** [console.anthropic.com](https://console.anthropic.com/).
- **Google Gemini / Gemma:** [Google AI Studio](https://aistudio.google.com/apikey). Both families use the same key and the Generative Language API.
- **Alibaba Qwen:** [Alibaba Cloud Model Studio](https://bailian.console.aliyun.com/). Keys are region-bound — select Singapore, US, or Beijing to match the key.
- **Custom OpenAI-compatible:** Ollama usually runs at `http://localhost:11434/v1`; OpenRouter uses `https://openrouter.ai/api/v1`; LM Studio exposes a compatible `/v1` endpoint.

Model IDs, pricing, context limits, and provider policies change; check the provider documentation before relying on a preset.

## How the chat works

1. **Paste a link.** The app resolves metadata and shows a video card (title, channel, thumbnail, link). The link is not sent to any LLM.
2. **Set the lens.** Choose a preset chip or type a custom goal. Pick a comment limit (200 / 500 / 1,000 / 2,500 / all; default **2,500**) and output language (Auto / RU / EN). Tick **Refresh** to force a fresh download even when the cache already has enough comments.
3. **Watch the work.** A collapsible status block shows each stage — video, comments, cleaning, AI batches, report — plus a compact event log. Progress uses `textContent`, so scraped comment text can never inject HTML.
4. **Read the report.** Short Markdown sections, a sentiment bar, top themes, and `Copy` / `Export .md` / `Export .csv` actions.
5. **Keep talking.** Follow-ups use `/api/chat`, injecting the cached report and keyword-matched comments. Change the model from the composer at any time.

**Language (Auto / RU / EN).** `RU` and `EN` are forced: even when the video and every comment are in another language, Map batch topic names, pain points, summaries and the final report (including Top Themes labels) are written in the selected language. Quotes stay verbatim, optionally with a short translation in parentheses. `Auto` detects the comment language.

**Cache rules.** Each cached video stores `fetched_limit`, `sort_order` and `is_fully_fetched`. The cache is reused only when the sort order matches and either enough comments are stored or the previous scrape returned fewer than requested (meaning the video has no more comments). A 500-comment cache is therefore re-scraped when you ask for 2,500 or All; after that, a later 500 request is served instantly from the richer cache. Opening **+ New chat** and pasting a link always starts a fresh branch with the current limit and language — old results stay in history.

### API connections

Open **API connections** in the sidebar footer. Each profile stores:

| Field | Notes |
| --- | --- |
| Name | Display name in the model picker |
| Provider | `nvidia_nim`, `openai`, `anthropic`, `google_genai`, `alibaba_qwen`, `custom_openai` |
| API key | Password-masked, show/hide toggle |
| Model | Preset dropdown, live model refresh (`/v1/models`), or a custom ID |
| Base URL | Editable for NIM, Qwen regions, and custom endpoints |
| Enable thinking / reasoning | Used on the Reduce/report and chat steps |

Server-side `.env` keys appear as profiles with a `(server key)` label. The YouTube key section is collapsed and marked *"Not required — the keyless scraper is active by default."*

## MCP server

`app/mcp_server.py` speaks MCP over stdio and exposes four tools:

| Tool | Purpose |
| --- | --- |
| `get_youtube_video_info` | Resolve a URL/ID to title, channel, thumbnail, and cached-comment count |
| `fetch_youtube_comments` | Scrape/cache comments (keyless by default; `include_comments` for text) |
| `search_cached_comments` | Keyword search over already-cached comments |
| `analyze_youtube_comments` | Run map/reduce and return the report + JSON summary |

Nothing except protocol messages is written to stdout; diagnostics go to stderr.

Run it directly:

```bash
python -m app.mcp_server
```

Or register it with your agent. Use an absolute project path and the virtualenv interpreter.

### OpenCode

`opencode.json` (project or global):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "youtube-comments": {
      "type": "local",
      "command": [
        "C:/path/to/youtube_comment_ai_analyzer/.venv/Scripts/python.exe",
        "-m",
        "app.mcp_server"
      ],
      "enabled": true,
      "environment": {
        "PYTHONPATH": "C:/path/to/youtube_comment_ai_analyzer"
      }
    }
  }
}
```

### Claude Desktop

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "youtube-comments": {
      "command": "C:/path/to/youtube_comment_ai_analyzer/.venv/Scripts/python.exe",
      "args": ["-m", "app.mcp_server"],
      "cwd": "C:/path/to/youtube_comment_ai_analyzer"
    }
  }
}
```

### Cursor

`~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "youtube-comments": {
      "command": "C:/path/to/youtube_comment_ai_analyzer/.venv/Scripts/python.exe",
      "args": ["-m", "app.mcp_server"],
      "cwd": "C:/path/to/youtube_comment_ai_analyzer"
    }
  }
}
```

On macOS/Linux use `.venv/bin/python` instead of `.venv/Scripts/python.exe`.

## CLI

```bash
# Download and cache comments
python -m app.cli fetch "https://youtu.be/VIDEOID" --max-comments 500 --format json

# Analyze with NVIDIA NIM (server .env key or --api-key)
python -m app.cli analyze "https://youtu.be/VIDEOID" \
  --provider nvidia_nim \
  --model nvidia/nemotron-3-ultra-550b-a55b \
  --goal-preset critique \
  --language auto \
  --format md

# Search the local cache
python -m app.cli search VIDEOID --query "audio" --limit 20
```

`--format json` (default) is stable for scripts and agents; `--format md` prints a readable Markdown document. Run `python -m app.cli --help` for every option.

## Configuration

Environment defaults (all optional):

```dotenv
YOUTUBE_API_KEY=
NVIDIA_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GEMINI_API_KEY=
DASHSCOPE_API_KEY=
HOST=127.0.0.1
PORT=8050
# Optional: send scraper traffic through a proxy (system HTTP_PROXY/HTTPS_PROXY also works)
# HTTP_PROXY=http://127.0.0.1:10808
# HTTPS_PROXY=http://127.0.0.1:10808
```

Browser profiles take precedence. The server falls back to the matching environment key when a profile's key is blank. `DATABASE_PATH` can point at a different SQLite file (default `./youtube_analyzer.db`).

### When YouTube blocks scraping

Comments are collected with `youtube-comment-downloader`, then `yt-dlp`, and only then with the official API key (if one is configured). The live progress log shows the exact exception from each scraper — HTTP 403, bot-check, timeout, DNS or proxy errors — instead of a generic message.

Video metadata (title/channel) is resolved with fast public **oEmbed** first, so it usually works even when YouTube bot-checks yt-dlp. If both oEmbed and yt-dlp fail, the app still shows a card keyed by the video id and proceeds to comment scraping — `youtube-comment-downloader` often succeeds where yt-dlp asks for a sign-in.

Open **API connections → YouTube access** to set:

- **Proxy URL** — for example `http://127.0.0.1:10808` or `socks5://user:pass@host:port` (SOCKS support comes from `PySocks`).
- **Browser cookies** — `chrome`, `edge`, `firefox`… passed to yt-dlp as `cookiesfrombrowser` to bypass consent/age gates.

Leave both empty to use the system `HTTP_PROXY` / `HTTPS_PROXY` (or `.env`) automatically. Scrapers use 60-second socket timeouts and retry without browser cookies if the browser database is locked.

The app escapes all scraped text and report content before rendering. As with any local service, only expose the server to trusted networks.

## Security notes

- YouTube comments and LLM output are untrusted; the chat renderer escapes HTML before applying a small Markdown subset.
- API keys are stored in browser `localStorage` or `.env` and are never persisted in SQLite.
- Errors redact the submitted keys before reaching logs or the UI.
- `.gitignore` excludes `.env`, virtualenvs, SQLite databases, caches, and editor state.

## Tests and verification

```bash
pip install -r requirements.txt
pytest -v
python -c "from app.main import app; print('OK')"
python -c "from app.mcp_server import mcp; print('MCP OK')"
```

The suite mocks HTTP and scraper calls; no live keys are needed. It covers the YouTube API adapter, keyless scraper fallback, NIM retry/thinking rules, Gemma thought filtering, map/reduce parsing, CLI output, and MCP tool behavior.

Smoke-test the server:

```bash
uvicorn app.main:app --port 8050
curl http://127.0.0.1:8050/api/health
```
