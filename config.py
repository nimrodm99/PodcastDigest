"""Configuration loader for daily-podcast-digest."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _parse_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _parse_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class Config:
    gemini_api_key: str
    gemini_model: str
    gmail_user: str
    gmail_app_password: str
    recipient_email: str
    lookback_hours: int
    max_episodes_per_run: int
    min_duration_minutes: int
    max_duration_minutes: int
    exclude_title_keywords: list[str] = field(default_factory=list)
    enable_relevance_gate: bool = False
    interest_topics: list[str] = field(default_factory=list)
    pocketcasts_list_url: str = ""
    opml_path: Path = Path("subscriptions.opml")
    youtube_channels_path: Path = Path("youtube_channels.json")
    state_path: Path = Path("state.json")
    usage_log_path: Path = Path("usage_log.csv")
    max_monthly_tokens: int = 2_000_000
    request_delay_seconds: float = 4.0
    feed_timeout_seconds: int = 15
    feed_workers: int = 10


def load_config(env_path: str | Path | None = None) -> Config:
    """Load configuration from .env and environment variables."""
    load_dotenv(dotenv_path=env_path)

    return Config(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
        gmail_user=os.getenv("GMAIL_USER", "").strip(),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
        recipient_email=os.getenv("RECIPIENT_EMAIL", "").strip(),
        lookback_hours=_parse_int(os.getenv("LOOKBACK_HOURS"), 24),
        max_episodes_per_run=_parse_int(os.getenv("MAX_EPISODES_PER_RUN"), 20),
        min_duration_minutes=_parse_int(os.getenv("MIN_DURATION_MINUTES"), 7),
        max_duration_minutes=_parse_int(os.getenv("MAX_DURATION_MINUTES"), 180),
        exclude_title_keywords=_parse_csv(os.getenv("EXCLUDE_TITLE_KEYWORDS")),
        enable_relevance_gate=_parse_bool(os.getenv("ENABLE_RELEVANCE_GATE"), False),
        interest_topics=_parse_csv(os.getenv("INTEREST_TOPICS")),
        pocketcasts_list_url=os.getenv("POCKETCASTS_LIST_URL", "").strip(),
        opml_path=Path(os.getenv("OPML_PATH", "subscriptions.opml")),
        youtube_channels_path=Path(os.getenv("YOUTUBE_CHANNELS_PATH", "youtube_channels.json")),
        state_path=Path(os.getenv("STATE_PATH", "state.json")),
        usage_log_path=Path(os.getenv("USAGE_LOG_PATH", "usage_log.csv")),
        max_monthly_tokens=_parse_int(os.getenv("MAX_MONTHLY_TOKENS"), 2_000_000),
        request_delay_seconds=_parse_float(os.getenv("REQUEST_DELAY_SECONDS"), 4.0),
        feed_timeout_seconds=_parse_int(os.getenv("FEED_TIMEOUT_SECONDS"), 15),
        feed_workers=_parse_int(os.getenv("FEED_WORKERS"), 10),
    )
