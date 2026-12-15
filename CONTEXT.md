# `daily-podcast-digest` — Project Handoff Context

> **Purpose of this file:** Complete technical handoff for AI coding agents and developers continuing work on `daily-podcast-digest`.

---

## 1. Project Overview & Purpose
`daily-podcast-digest` is a token- and cost-efficient Python automation pipeline that monitors a large number of podcast subscriptions (300+ feeds via a live Pocket Casts shared list URL, with local `subscriptions.opml` fallback) plus optional YouTube channels, filters for new episodes published within the last `LOOKBACK_HOURS` (default: 24h), summarizes them in sharp, structured Hebrew using Google's Gemini API, and emails a mobile-friendly RTL HTML digest via Gmail SMTP.

**Target user & use case:** A single-user daily morning digest (scheduled via Windows Task Scheduler) that distills dozens of English and Hebrew podcast episodes into 30-second scannable Hebrew briefs while minimizing LLM token/audio costs and enforcing a hard monthly token safety cap.

---

## 2. Tech Stack & Dependencies
- **Language & Runtime:** Python 3.14.7 (compatible with 3.10+), running in a local virtual environment (`.venv`) on Windows.
- **Core Libraries (`requirements.txt`):**
  - `google-genai>=1.0.0` (installed `3.9.0`) — Official Gemini SDK (`genai.Client`, `types.GenerateContentConfig`, `types.ThinkingConfig`, Gemini Files API).
  - `feedparser>=6.0.11` — RSS/Atom feed parsing (iTunes duration, enclosures, publish dates).
  - `requests>=2.31.0` — HTTP fetching with strict timeouts and streaming audio downloads.
  - `python-dotenv>=1.0.0` — `.env` configuration loading.
  - `yt-dlp>=2024.8.0` — Metadata-only YouTube search (`ytsearch1`) and optional `@handle` channel lookup (`extract_flat=True`, `skip_download=True`).
  - `youtube-transcript-api>=0.6.2` (installed `1.2.6`) — Fetching `he`/`en` YouTube captions (wrapper supports both v0.6.x static and v1.x instance APIs).
  - `beautifulsoup4>=4.12.0` — Stripping HTML from RSS descriptions and scraping `.opml` fallback links.
- **External Services & Optional Tools:**
  - **Pocket Casts Shared List API:** Public `.json` (`podcasts` array with `feed` key) and `.opml` endpoints.
  - **Google Gemini API:** Model `gemini-3.5-flash-lite` (note: `gemini-2.5-flash` returned `404 NOT_FOUND` for new users on this API key; updated to `gemini-3.5-flash-lite`).
  - **Gmail SMTP:** `smtp.gmail.com:465` (`SMTP_SSL`) using a Google App Password.
  - **`ffmpeg` (optional, not currently on system PATH):** Used when available to re-encode fallback audio to `-ac 1 -ar 16000 -b:a 24k` before Gemini Files API upload.

---

## 3. Architecture & Directory Structure

### High-Level Data Flow
1. **Feed Discovery (`sources.py`):** Loads live Pocket Casts list (`POCKETCASTS_LIST_URL` `.json` -> `.opml` -> HTML scrape -> local `subscriptions.opml` fallback) + optional `youtube_channels.json`. Fetches all RSS/Atom feeds in parallel via `ThreadPoolExecutor` with per-feed timeouts and error isolation, keeping episodes within `LOOKBACK_HOURS`.
2. **State & Monthly Cap Check (`main.py`):** Filters out already-seen GUIDs from `state.json`. Before each episode, sums `total_tokens` for the current `YYYY-MM` in `usage_log.csv` against `MAX_MONTHLY_TOKENS`.
3. **3-Stage Optimization Pipeline (`processor.py`):**
   - **Stage 1 — Metadata Pre-Filter (Zero Cost):** Drops episodes outside `[MIN_DURATION_MINUTES, MAX_DURATION_MINUTES]` or matching `EXCLUDE_TITLE_KEYWORDS`. Optionally runs `GeminiSummarizer.check_relevance()` if `ENABLE_RELEVANCE_GATE=true`.
   - **Stage 2 — YouTube Transcript Cross-Lookup:** Searches YouTube via `yt-dlp` (`ytsearch1:"<Podcast> <Title>"`), verifies title similarity `>= 0.65` (`difflib.SequenceMatcher`), and fetches `he`/`en` captions via `youtube-transcript-api`.
   - **Stage 3 — Audio Fallback:** Downloads RSS audio to a `tempfile.TemporaryDirectory`, compresses with `ffmpeg` if available, uploads to Gemini Files API, and **always** deletes both local temp files and remote Gemini files in `finally` blocks.
4. **Summarization & Usage Logging (`summarizer.py`):** Calls `gemini-3.5-flash-lite` with `ThinkingConfig(thinking_budget=2048)` and a strict Hebrew Signal-over-Noise prompt. Logs every API call (`prompt_tokens`, `thinking_tokens`, `output_tokens`, `total_tokens`, `estimated_usd`) to `usage_log.csv`.
5. **Email Delivery (`emailer.py`):** Renders a mobile-friendly RTL (`dir="rtl"`) HTML email grouped by podcast with `תמליל`/`אודיו` badges, monthly cap warning banner (if triggered), and a daily + month-to-date stats footer.

### Directory Layout
```text
c:\Users\dorde\PodcastSummery\
├── main.py                  # CLI entrypoint (--dry-run, --test-one, --init-state) & orchestrator
├── config.py                # Dataclass Config + load_config() from .env
├── sources.py               # Pocket Casts live list, OPML, YouTube channels, parallel RSS fetcher
├── processor.py             # 3-stage pipeline: metadata_prefilter, YouTube lookup, audio download/ffmpeg
├── summarizer.py            # GeminiSummarizer, ThinkingConfig(2048), Hebrew prompt, UsageTracker, usage_log.csv
├── emailer.py               # RTL HTML email builder (build_digest_html) & Gmail SMTP_SSL sender
├── tests/
│   └── test_pipeline.py     # Unit tests (10 tests covering parsing, filtering, prompt, CSV log, HTML)
├── .env                     # Local secrets & runtime settings (git-ignored / do not commit)
├── .env.example             # Template with all supported env vars
├── requirements.txt         # Python dependencies
├── README.md                # Hebrew setup, Pocket Casts, Gmail App Password & Task Scheduler guide
├── state.json               # Persisted processed_guids and last_run timestamp
└── usage_log.csv            # Persistent per-call token & estimated USD log
```

---

## 4. Setup, Environment & Run Commands

### Required `.env` Variables (never commit actual values)
- `GEMINI_API_KEY` — Google AI Studio API key
- `GEMINI_MODEL` — Currently `gemini-3.5-flash-lite`
- `GMAIL_USER` — Sender Gmail address
- `GMAIL_APP_PASSWORD` — 16-character Google App Password
- `RECIPIENT_EMAIL` — Destination email address
- `POCKETCASTS_LIST_URL` — Live Pocket Casts shared list URL (falls back to `OPML_PATH=subscriptions.opml`)
- `LOOKBACK_HOURS=24`, `MAX_EPISODES_PER_RUN=2` (lowered in `.env` from `20` to `2` for cost control), `MIN_DURATION_MINUTES=7`, `MAX_DURATION_MINUTES=180`
- `EXCLUDE_TITLE_KEYWORDS`, `ENABLE_RELEVANCE_GATE=false`, `INTEREST_TOPICS`
- `YOUTUBE_CHANNELS_PATH=youtube_channels.json`, `STATE_PATH=state.json`, `USAGE_LOG_PATH=usage_log.csv`, `MAX_MONTHLY_TOKENS=2000000`
- `REQUEST_DELAY_SECONDS=4`, `FEED_TIMEOUT_SECONDS=15`, `FEED_WORKERS=10`

### Setup & Common Commands (Windows PowerShell)
```powershell
# Create venv & install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Run unit tests (10 tests)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Dry run (scans feeds + YouTube captions without calling Gemini or sending email)
.\.venv\Scripts\python.exe main.py --dry-run

# Initialize state (marks all current episodes as seen without summarizing)
.\.venv\Scripts\python.exe main.py --init-state

# Test single newest episode end-to-end
.\.venv\Scripts\python.exe main.py --test-one

# Normal daily run
.\.venv\Scripts\python.exe main.py
```

---

## 5. Coding Rules & Conventions
- **Zero-Cost Before Audio:** Never download audio or call Gemini on an episode before metadata pre-filtering and YouTube transcript cross-lookup have been attempted.
- **Strict Cleanup:** Temporary local audio directories (`tempfile.TemporaryDirectory`) and remote Gemini uploaded files (`client.files.delete`) must always be cleaned up in `finally` blocks.
- **Error Isolation:** Individual feed timeouts/404s or single-episode API errors (e.g., transient `503 UNAVAILABLE`) must log and continue without aborting the entire run. Only successfully processed or intentionally filtered episodes are persisted to `state.json`.
- **Summarization Prompt & Thinking Budget:**
  - Configured with `types.ThinkingConfig(thinking_budget=2048)` on summarization calls (not on `check_relevance`, to save gate tokens).
  - Output strictly in sharp, bolded Hebrew with 3 visible sections: `**בשורה התחתונה:**`, `**כלים ופעולות יישומיות (פרקטיקה):**` (with explicit fallback `"אין המלצות יישומיות ישירות בפרק זה"`), and `**ידע מעניין ותובנות מפתיעות:**` (omitted if empty). Ads/sponsors/banter are silently filtered out.
- **Email Format:** RTL (`dir="rtl"`), grouped by podcast, source badge (`תמליל` vs `אודיו`), daily + month-to-date footer stats, and red warning banner at top if `MAX_MONTHLY_TOKENS` is reached.

---

## 6. Current Status & Recent Changes
- **Working & Verified:**
  - All 10 unit tests in `tests/test_pipeline.py` pass (`OK`).
  - Live Pocket Casts list (`311` podcasts) fetches and parses cleanly (5 dead 404 feeds isolated gracefully).
  - First full production run completed on `2026-12-14`: scanned 311 feeds, found 46 recent episodes, summarized **20 episodes**, recorded **20 GUIDs** in `state.json` and **20 rows** in `usage_log.csv` (`1,690,536` tokens / `$1.7134` estimated USD), and sent the HTML digest email to the configured recipient.
  - Updated `.env` to `MAX_EPISODES_PER_RUN=2` per user request to keep upcoming runs small and economical.
- **Known Edge Cases / Observations:**
  - `gemini-2.5-flash` is deprecated/404 for this API key; `gemini-3.5-flash-lite` is active and verified.
  - Transient `503 UNAVAILABLE` responses from Gemini occurred on 2 episodes during the 20-episode run; they were isolated and left unrecorded in `state.json` for retry.
  - `ffmpeg` is not currently installed on PATH on this machine, so audio fallbacks upload raw RSS MP3s (works fine, though installing `ffmpeg` would shrink upload sizes and speed up uploads).
  - Month-to-date usage currently sits at `1,690,536 / 2,000,000` tokens (`84.5%` of `MAX_MONTHLY_TOKENS`).

---

## 7. Next Steps / Roadmap
1. **Install `ffmpeg` (Recommended):** Add `ffmpeg` to Windows PATH (e.g., `winget install Gyan.FFmpeg`) so Stage 3 audio compression (`-ac 1 -ar 16000 -b:a 24k`) activates automatically.
2. **Add Retry with Backoff:** Add exponential backoff (e.g., 2–3 retries via `tenacity`, already installed as a transitive dependency) around `generate_content` for transient `503 UNAVAILABLE` / `429` errors.
3. **Enable AI Relevance Gate & Tune Budget:** Test `ENABLE_RELEVANCE_GATE=true` with tailored `INTEREST_TOPICS` in `.env` and adjust `MAX_MONTHLY_TOKENS` / `MAX_EPISODES_PER_RUN` based on daily volume.
4. **Windows Task Scheduler Setup:** Configure the daily automated task pointing to `.\.venv\Scripts\python.exe main.py` with `Start in` set to `C:\Users\dorde\PodcastSummery`.
