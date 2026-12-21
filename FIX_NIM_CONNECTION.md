# FIX_NIM_CONNECTION.md — Fix NVIDIA NIM `RemoteProtocolError`, Duplicate Logs & Topic Extraction

Fix the exact issues observed during live testing with `nvidia/nemotron-3.5-lightning-30b-a3b`:

---

## 1. Fix `httpx.RemoteProtocolError` on NVIDIA NIM / OpenAI-Compatible Adapter (`openai_compat.py`)

Why it happens: NVIDIA NIM (`integrate.api.nvidia.com`) drops idle non-streaming connections after ~35s or intermittently closes chunked connections mid-response (`httpx.RemoteProtocolError`).

Apply all 3 fixes in `openai_compat.py` (and `base.py` / HTTP client config):
1. **Retry on transport/protocol errors:**
   Add `httpx.RemoteProtocolError`, `httpx.ReadError`, `httpx.ConnectError`, `httpx.ReadTimeout` to the retryable exceptions (up to 3 attempts with backoff `1.5s`, `3s`, `6s`). Create a fresh request / disable stale HTTP/2 pooling (`http2=False`, `Connection: close` or fresh `httpx.AsyncClient` per retry if `RemoteProtocolError` occurred). Use generous timeouts: `httpx.Timeout(connect=15.0, read=180.0, write=30.0, pool=15.0)`.
2. **Use streaming (`stream=True`) internally for `chat_completions` (especially for NVIDIA NIM Reduce/Chat):**
   - Pass `"stream": True` to `/chat/completions` and read SSE `data: {...}` lines incrementally to assemble the full text (still returning the normal `LLMResponse` string to callers).
   - Streaming keeps bytes flowing through NVIDIA NIM's gateway so it does not hit idle socket timeouts during long generations.
   - If `RemoteProtocolError` or incomplete stream without `finish_reason` happens mid-stream, discard partial chunks and retry cleanly (up to 3 attempts).
   - Strip `<think>...</think>` blocks after assembling the streamed text (and ignore `delta.reasoning_content` unless explicitly requested).
3. **Default `enable_thinking: false` on Nemotron 3.5 for concise reports unless toggled ON:**
   - For `nvidia/nemotron-3*` models, default `"chat_template_kwargs": {"enable_thinking": false}` when the user's "Enable Thinking/Reasoning" toggle is OFF (and ALWAYS `false` during Map JSON extraction). This makes Reduce finish in ~3–5 seconds instead of timing out while thinking.

---

## 2. Fix Duplicate Log Entries in Live Console

Every SSE progress message (`Batch 1/2 done...`, `Could not reach the LLM endpoint...`) is currently rendered **twice** in the UI.
Inspect both backend (`routers/analyze.py`, `services/analyzer_service.py`) and frontend (`static/app.js`):
- Ensure each progress event is emitted **only once** per stage/batch on the backend (avoid emitting both a legacy event and a duplicate `on_progress` event for the same step).
- Ensure the frontend SSE handler (`EventSource` or `fetch` stream reader) does not register duplicate listeners or append the same log event twice, and deduplicate consecutive identical `{stage, message}` entries as a safety guard.

---

## 3. Improve Map Topics Extraction (`topics: 1` -> `3–6` topics per batch)

In the Map prompt (`analyzer_service.py`), ensure the model extracts **3 to 6 distinct themes/topics per 100-comment batch** (instead of collapsing everything into 1 topic), with real mention counts so the "Top Themes" chart shows meaningful breakdown.

---

## 4. Verification
1. Run `pytest -v` and add a unit test in `tests/test_llm_adapters.py` simulating `httpx.RemoteProtocolError` on attempt 1 followed by HTTP 200 streamed response on attempt 2, verifying automatic recovery succeeds.
2. Verify FastAPI starts cleanly and SSE logs no longer duplicate.