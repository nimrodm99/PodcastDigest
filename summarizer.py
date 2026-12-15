"""Gemini API summarizer, relevance gate, and token/cost tracker."""

from __future__ import annotations

import csv
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from google import genai
from google.genai import types

from sources import Episode

logger = logging.getLogger(__name__)

# Estimated Gemini 2.5 Flash pricing (USD per 1M tokens)
PRICING_USD_PER_1M = {
    "text_input": 0.30,
    "audio_input": 1.00,
    "output": 2.50,
}


USAGE_LOG_FIELDS = [
    "timestamp",
    "date",
    "month",
    "podcast_name",
    "episode_title",
    "source_type",
    "prompt_tokens",
    "thinking_tokens",
    "output_tokens",
    "total_tokens",
    "estimated_usd",
]


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    thinking_tokens: int = 0
    candidates_tokens: int = 0
    is_audio: bool = False

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.thinking_tokens + self.candidates_tokens

    @property
    def estimated_cost_usd(self) -> float:
        in_rate = PRICING_USD_PER_1M["audio_input"] if self.is_audio else PRICING_USD_PER_1M["text_input"]
        out_rate = PRICING_USD_PER_1M["output"]
        return (
            (self.prompt_tokens / 1_000_000) * in_rate
            + ((self.candidates_tokens + self.thinking_tokens) / 1_000_000) * out_rate
        )


@dataclass
class UsageTracker:
    records: list[TokenUsage] = field(default_factory=list)

    def add(self, usage: TokenUsage) -> None:
        self.records.append(usage)

    @property
    def total_prompt_tokens(self) -> int:
        return sum(r.prompt_tokens for r in self.records)

    @property
    def total_thinking_tokens(self) -> int:
        return sum(r.thinking_tokens for r in self.records)

    @property
    def total_candidates_tokens(self) -> int:
        return sum(r.candidates_tokens for r in self.records)

    @property
    def total_tokens(self) -> int:
        return sum(r.total_tokens for r in self.records)

    @property
    def total_cost_usd(self) -> float:
        return sum(r.estimated_cost_usd for r in self.records)

    def format_report(self) -> str:
        return (
            f"Tokens used: {self.total_tokens:,} "
            f"(prompt: {self.total_prompt_tokens:,}, thinking: {self.total_thinking_tokens:,}, "
            f"output: {self.total_candidates_tokens:,}) | "
            f"Estimated cost: ${self.total_cost_usd:.4f} USD"
        )


def _extract_usage(response: object, is_audio: bool = False) -> TokenUsage:
    meta = getattr(response, "usage_metadata", None)
    if not meta:
        return TokenUsage(is_audio=is_audio)
    return TokenUsage(
        prompt_tokens=int(getattr(meta, "prompt_token_count", 0) or 0),
        thinking_tokens=int(getattr(meta, "thoughts_token_count", 0) or 0),
        candidates_tokens=int(getattr(meta, "candidates_token_count", 0) or 0),
        is_audio=is_audio,
    )


def append_usage_log(
    usage_log_path: Path,
    episode: Episode,
    source_type: str,
    usage: TokenUsage,
) -> None:
    """Append a single Gemini API call usage record to usage_log.csv."""
    now = datetime.now(timezone.utc)
    file_exists = usage_log_path.exists() and usage_log_path.stat().st_size > 0
    row = {
        "timestamp": now.isoformat(),
        "date": now.strftime("%Y-%m-%d"),
        "month": now.strftime("%Y-%m"),
        "podcast_name": episode.podcast_name,
        "episode_title": episode.title,
        "source_type": source_type,
        "prompt_tokens": usage.prompt_tokens,
        "thinking_tokens": usage.thinking_tokens,
        "output_tokens": usage.candidates_tokens,
        "total_tokens": usage.total_tokens,
        "estimated_usd": f"{usage.estimated_cost_usd:.6f}",
    }
    with usage_log_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=USAGE_LOG_FIELDS)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def get_monthly_usage(usage_log_path: Path, month: str | None = None) -> tuple[int, float]:
    """Return (total_tokens, total_estimated_usd) for the given YYYY-MM (defaults to current UTC month)."""
    if not usage_log_path.exists():
        return 0, 0.0

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    total_tokens = 0
    total_usd = 0.0

    with usage_log_path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if (row.get("month") or "").strip() != target_month:
                continue
            try:
                total_tokens += int(row.get("total_tokens") or 0)
                total_usd += float(row.get("estimated_usd") or 0.0)
            except ValueError:
                continue

    return total_tokens, total_usd


def build_summary_prompt(episode: Episode, transcript_text: str | None = None) -> str:
    """Build the Hebrew podcast summarization prompt with strict signal-over-noise filtering."""
    instructions = f"""אתה עורך תוכן חד וממוקד המסכם פרקי פודקאסט בעברית טבעית, תמציתית וישירה (Signal-over-Noise).
פרטי הפרק:
- פודקאסט: {episode.podcast_name}
- כותרת הפרק: {episode.title}

הנחיות מחייבות:
1. **סינון רעש מוחלט:** סנן החוצה לחלוטין פרסומות, חסויות (sponsors), קידום עצמי, פטפוטי פתיחה/סיום (intro/outro banter), הודעות מנהלתיות וחזרות. אל תזכיר אותם ואל תכתוב עליהם.
2. **שפה וסגנון:** כתוב אך ורק בעברית חדה, תמציתית וישירה (גם אם הפודקאסט המקורי באנגלית). הדגש מונחי מפתח באמצעות `**טקסט מודגש**` כדי שניתן יהיה לסרוק את המייל תוך 30 שניות.
3. **מבנה מדויק:** חלק את הסיכום לסעיפים הבאים בלבד (השמט סעיף שאין לו תוכן אמיתי בפרק, למעט סעיף הפרקטיקה שבו יש לציין זאת במפורש):

**בשורה התחתונה:**
משפט-שניים חדים: מה הרעיון המרכזי של הפרק ולמי/למה הוא רלוונטי.

**כלים ופעולות יישומיות (פרקטיקה):**
- רק צעדים קונקרטיים, הרגלים, פרוטוקולים, כלים או המלצות שאפשר ליישם בפועל ביום-יום או בעבודה.
- אם הפרק תיאורטי בלבד — כתוב בדיוק: "אין המלצות יישומיות ישירות בפרק זה".

**ידע מעניין ותובנות מפתיעות:**
- עובדות לא טריוויאליות, מחקרים, דוגמאות היסטוריות, זוויות חשיבה לא שגרתיות או חיבורים מעניינים שעלו בשיחה (השמט סעיף זה לחלוטין אם אין תוכן אמיתי).

הערה: אל תדפיס סעיף "ממה להתעלם" או הערות מטא — הצג רק את הסעיפים שלעיל.
"""
    if transcript_text is not None:
        return f"{instructions}\nתמליל הפרק:\n{transcript_text}"
    return f"{instructions}\nסכם את קובץ האודיו המצורף לפי ההנחיות."


class GeminiSummarizer:
    """Wrapper around the official google-genai SDK."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        usage_log_path: Path = Path("usage_log.csv"),
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required")
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.usage_log_path = usage_log_path
        self.summary_config = types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_budget=2048)
        )

    def check_relevance(
        self,
        episode: Episode,
        interest_topics: list[str],
        tracker: UsageTracker,
    ) -> bool:
        """Optional AI Relevance Gate: returns True for PROCESS, False for SKIP."""
        topics_str = ", ".join(interest_topics) if interest_topics else "טכנולוגיה, מדע, כלכלה, יזמות"
        desc_snippet = (episode.description or "")[:1000]
        prompt = (
            "You are a strict content filter. Decide if the user would be interested in this podcast episode.\n"
            f"User interest topics: {topics_str}\n"
            f"Podcast: {episode.podcast_name}\n"
            f"Episode title: {episode.title}\n"
            f"Description: {desc_snippet}\n\n"
            "Reply with a single word only: PROCESS or SKIP."
        )
        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
        )
        usage = _extract_usage(response, is_audio=False)
        tracker.add(usage)
        append_usage_log(self.usage_log_path, episode, "relevance_gate", usage)
        decision = (response.text or "").strip().upper()
        return "SKIP" not in decision

    def summarize_transcript(
        self,
        episode: Episode,
        transcript_text: str,
        tracker: UsageTracker,
    ) -> tuple[str, TokenUsage]:
        """Summarize an episode from its text transcript."""
        prompt = build_summary_prompt(episode, transcript_text=transcript_text)
        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=self.summary_config,
        )
        usage = _extract_usage(response, is_audio=False)
        tracker.add(usage)
        append_usage_log(self.usage_log_path, episode, "youtube_transcript", usage)
        return (response.text or "").strip(), usage

    def summarize_audio(
        self,
        episode: Episode,
        audio_path: Path,
        tracker: UsageTracker,
    ) -> tuple[str, TokenUsage]:
        """Upload compressed audio to Gemini Files API, summarize, and always delete remote file."""
        uploaded_file = self.client.files.upload(file=str(audio_path))
        try:
            # Wait briefly if Gemini is still processing the uploaded audio
            for _ in range(30):
                state = getattr(getattr(uploaded_file, "state", None), "name", None)
                if state != "PROCESSING":
                    break
                time.sleep(2)
                uploaded_file = self.client.files.get(name=uploaded_file.name)

            prompt = build_summary_prompt(episode, transcript_text=None)
            response = self.client.models.generate_content(
                model=self.model,
                contents=[uploaded_file, prompt],
                config=self.summary_config,
            )
            usage = _extract_usage(response, is_audio=True)
            tracker.add(usage)
            append_usage_log(self.usage_log_path, episode, "rss_audio", usage)
            return (response.text or "").strip(), usage
        finally:
            try:
                self.client.files.delete(name=uploaded_file.name)
            except Exception as exc:
                logger.warning("Failed to delete remote Gemini file %s: %s", uploaded_file.name, exc)
