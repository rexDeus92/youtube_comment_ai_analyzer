# UPGRADE_AND_FIX.md — Critical Fixes (Gemma 4 / Map JSON / Language / Concise Output) + Live Pipeline Log

Inspect the existing repository structure first and apply the following fixes and upgrades to the corresponding backend and frontend files without breaking existing design or tests.

---

## 1. CRITICAL BUG FIXES (Why Charts Showed `0` / `"string"` and Thought Monologue Leaked)

### 1.1. Fix Google Gemini / Gemma 4 Adapter (`thought: true` leak & `thinkingConfig`)
In the Google Generative Language API adapter (`generateContent`):
1. **Filter out thinking parts:** When reading `candidates[0].content.parts`, **SKIP every part where `part.get("thought") is True`** (only concatenate parts where `not part.get("thought")` and `part.get("text")`).
2. **Disable excessive thinking on Gemma 4 (`gemma-4-*`) & JSON steps:**
   - Note: `thinkingConfig.includeThoughts: false` is ignored by Gemma 4 models, whereas `thinkingConfig.thinkingLevel: "MINIMAL"` disables thought generation cleanly.
   - For all `gemma-4` models (and whenever calling Gemini/Gemma for JSON Map batching), include inside `generationConfig`:
     ```json
     "thinkingConfig": { "thinkingLevel": "MINIMAL" }
     ```
   - Never send `thinkingBudget` to Gemma 4 (Gemma 4 rejects `thinkingBudget` with HTTP 400).
3. **Sanitize `<think>...</think>` and `<|channel>thought...<channel|>`:** In the shared LLM response cleaner, strip any `<think>[\s\S]*?</think>` or `<\|channel>thought[\s\S]*?<channel\|>` blocks before returning text or parsing JSON.

### 1.2. Fix Map-Reduce Pipeline Bug (`"string"` / `0` placeholder leak)
Currently, failed or malformed Map outputs caused placeholder schema objects (`"name": "string"`, `0` counts) to reach the Reduce step, causing the final model to analyze only video metadata instead of real comments. Fix this completely:
1. **Never pass schema placeholders as data:** Do not use literal `"string"` as fallback values. In the Map prompt, show a realistic example or clear field descriptions, and explicitly tell the model: *"Extract ONLY from the provided comments. Never invent or copy placeholder words like 'string'. Every quote must be verbatim from the comments."*
2. **Include actual comment text/quotes in Map output AND pass top raw comments directly if small:**
   - If total fetched comments are small enough to fit comfortably (e.g., `<= 250` comments or `<= 15,000` estimated tokens), still compute/validate structured sentiment & themes properly, OR pass the verified Map items + verbatim quotes so real quotes are never lost.
   - In the Map JSON parser:
     - Strip thinking blocks & markdown fences, extract the JSON object.
     - Validate that extracted topics do NOT equal `"string"` and that if comments exist, at least sentiment or items are extracted. If JSON parsing fails on a chunk, retry once with a strict JSON-repair instruction. If a chunk still fails, log a clear warning event (`chunk X failed`) instead of silently injecting fake `"string"` topics.
3. **Prevent duplicate report output:** Ensure the Reduce prompt instructs the LLM to output the final report **once**, directly starting with the first section (no preamble, no "End of Report" + duplicate repeat, no "Data Integrity Note").

---

## 2. ULTRA-CONCISE, READABLE OUTPUT FORMAT + COMMENT LANGUAGE MATCHING

The previous report format was a massive wall of academic text in English even when the comments were in Russian. Redesign the analysis prompts and presets to be **short, scannable, zero-fluff, and strictly in the language of the comments**.

### 2.1. Language Detection & Output Language Control
1. **Auto-detect comment language:** Inspect the fetched comments (e.g., character/script ratio: if significant Cyrillic -> `"Russian"`, or instruct the LLM explicitly: *"Detect the primary language of the comments below (e.g., Russian, English, Spanish, etc.) and write 100% of your response—all headings, summaries, and labels—strictly in THAT language."*).
2. **UI Language Selector (Optional override in Analyze form):** Add a compact dropdown `Output Language`: `Auto (same as comments)` [default], `Русский`, `English`. Pass the resolved language rule into both Map and Reduce prompts.

### 2.2. Strict Concise Preset Structures (NO fluff, NO long intros, NO meta-commentary)
Update the analysis goal presets so the final output uses clean, short Markdown blocks:

1. **Preset: Pain Points & Critique (`Боли и критика`):**
   Output ONLY a numbered list of pain points (top 5–10), strictly in this format:
   ```markdown
   ### 1. [Короткое название боли — 3–6 слов]
   **Суть:** 1–2 коротких предложения, в чём именно проблема зрителей.
   **Цитаты:**
   > «Точная цитата из комментария»
   > «Точная цитата из комментария»
   ```
   *(Nothing else. No intro paragraph, no conclusion, no methodology notes.)*

2. **Preset: Audience Questions (`Вопросы зрителей`):**
   Output ONLY a numbered list of recurring/important questions, strictly in this format:
   ```markdown
   ### 1. [Суть вопроса — 1 короткая строка]
   **Контекст:** 1 короткое предложение (что именно зрители хотят узнать).
   **Цитаты:**
   > «Точная цитата вопроса из комментария»
   > «Точная цитата вопроса из комментария»
   ```
   *(Nothing else.)*

3. **Preset: General Summary (`Общий срез`):**
   Keep to 3 ultra-short blocks:
   - **Главный вывод** (2–3 предложения)
   - **Основные темы / плюсы и минусы** (список: *Название — 1 предложение + 1–2 короткие цитаты*)
   - **Топ-3 запроса зрителей** (по 1 строке)

4. **Preset: Ideas & Requests (`Идеи и запросы`):**
   Same strict card structure: **Название идеи → 1–2 предложения сути → 1–3 точные цитаты**.

5. **Preset: Custom Prompt (`Свой запрос`):**
   Keep the user's custom prompt, but still enforce: *"Be concise, use bullet points and verbatim quotes, write in the target language, no meta-commentary."*

**Important:** Preserve the exact JSON metadata extraction needed for the UI charts (Sentiment Breakdown `positive/neutral/negative` counts and Top Themes with real counts and real names), ensuring the charts show **actual numbers** from the comments instead of `0` and `"string"`.

---

## 3. LIVE EXECUTION PIPELINE UI (Real-Time Step-by-Step Activity Feed)

Add a live, step-by-step progress console while comments are being downloaded and analyzed so the user clearly sees every step happening in real time.

### 3.1. Backend Granular SSE Events
Add an optional async `on_progress` callback to the YouTube fetcher and analyzer pipeline (keep default `None` for backward compatibility) and stream SSE events containing `stage`, `log_message`, `timestamp`, and `meta`:
1. `youtube_connect`: `"Подключаюсь к YouTube API и разбираю ссылку..."` (or localized)
2. `youtube_metadata`: `"Найдено видео: '<title>' (<channel>)"`
3. `youtube_cache_hit`: `"Загружено {count} комментариев из локального кэша SQLite"`
4. `youtube_page`: After **every fetched page (~100 comments)**:
   `"Выгружено {fetched_count} комментариев... (пример: '<first 65 chars of a comment>')" `
5. `filtering`: `"Очистка и фильтр спама: оставлено {kept} (удалено спама/ссылок: {spam}, дублей: {dups})"`
6. `chunking`: `"Подготовлено {total_chunks} батчей для анализа (~{avg_tokens} токенов в каждом)"`
7. `map_start`: `"ИИ [{model}] разбирает батч {i}/{total}..."`
8. `map_done`: `"Батч {i}/{total} готов — позитив: {pos}, нейтрал: {neu}, негатив: {neg}, тем: {topics_count}"`
9. `map_retry`: `"Лимит запросов (429) на батче {i}/{total}, пауза {delay}с..."`
10. `reduce_start`: `"ИИ [{model}] собирает итоговый структурированный отчёт..."`
11. `complete`: `"Готово за {elapsed_sec}с!"`

### 3.2. Frontend Live Activity Panel (`static/`)
Inside the Analyze / Progress view (keep the existing clean dark/light design aesthetic):
- **5-Step Status Bar:** `1. Видео` → `2. Выгрузка (0/N)` → `3. Очистка` → `4. Разбор ИИ (0/M)` → `5. Итоговый отчёт` (pending / active spinner / green checkmark).
- **Scrolling Live Console:** Terminal-like activity feed showing timestamp `[HH:MM:SS]`, icon, and step text, plus a live **Elapsed Timer** (`⏱ 00:12`).
- Auto-scroll to bottom unless the user scrolled up manually. Keep collapsible after completion so the user can still inspect the steps.
- **XSS Safety (CRITICAL):** Always insert dynamic text (`video_title`, comment previews, log messages) using `textContent` / `createTextNode`, NEVER raw `innerHTML`.

---

## 4. Verification
After implementing all changes:
1. Run `pytest -v` and add unit tests covering:
   - Google adapter skipping `thought: true` parts and sending `thinkingConfig.thinkingLevel = "MINIMAL"` for `gemma-4` models.
   - Map-Reduce ensuring real topics/sentiment counts are aggregated (no `"string"` or zeroed placeholder leak).
   - `on_progress` emitting `youtube_page`, `filtering`, `chunking`, `map_done`, `reduce_start`.
2. Smoke-test FastAPI startup (`TestClient` on `/api/health`) and verify zero JS console errors in the UI.