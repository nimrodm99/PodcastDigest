"""3-stage token & cost optimization pipeline for podcast episodes."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Iterator

import requests

from config import Config
from sources import Episode

logger = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.65
GEMINI_AUDIO_TOKENS_PER_MINUTE = 1920  # ~32 tokens/sec for Gemini audio


@dataclass
class FilterDecision:
    passed: bool
    reason: str = ""


@dataclass
class PreparedContent:
    mode: str  # "transcript" | "audio" | "skipped"
    skip_reason: str = ""
    transcript_text: str = ""
    youtube_url: str | None = None
    estimated_tokens: int = 0


def _normalize_text(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def compute_title_similarity(podcast_name: str, episode_title: str, yt_title: str) -> float:
    """Compute best SequenceMatcher ratio between episode title and YouTube video title."""
    norm_yt = _normalize_text(yt_title)
    norm_ep = _normalize_text(episode_title)
    norm_full = _normalize_text(f"{podcast_name} {episode_title}")
    if not norm_yt or not norm_ep:
        return 0.0
    return max(
        SequenceMatcher(None, norm_ep, norm_yt).ratio(),
        SequenceMatcher(None, norm_full, norm_yt).ratio(),
    )


def metadata_prefilter(episode: Episode, config: Config) -> FilterDecision:
    """Stage 1: Zero-cost metadata pre-filter (duration + excluded title keywords)."""
    if episode.duration_minutes is not None:
        if episode.duration_minutes < config.min_duration_minutes:
            return FilterDecision(
                passed=False,
                reason=f"too_short ({episode.duration_minutes:.1f}m < {config.min_duration_minutes}m)",
            )
        if episode.duration_minutes > config.max_duration_minutes:
            return FilterDecision(
                passed=False,
                reason=f"too_long ({episode.duration_minutes:.1f}m > {config.max_duration_minutes}m)",
            )

    title_lower = episode.title.lower()
    for kw in config.exclude_title_keywords:
        if kw.lower() in title_lower:
            return FilterDecision(passed=False, reason=f"excluded_keyword ({kw})")

    return FilterDecision(passed=True)


def search_youtube_match(podcast_name: str, episode_title: str) -> tuple[str, str] | None:
    """Search YouTube via yt-dlp without downloading. Returns (video_id, yt_title) if >= 0.65 match."""
    try:
        import yt_dlp
    except ImportError:
        logger.debug("yt-dlp not installed; skipping YouTube cross-lookup")
        return None

    query = f'ytsearch1:"{podcast_name} {episode_title}"'
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(query, download=False)
    except Exception as exc:
        logger.debug("YouTube search failed for '%s': %s", episode_title, exc)
        return None

    if not info:
        return None

    entries = info.get("entries") or []
    if not entries:
        return None

    top = entries[0]
    if not top:
        return None

    video_id = top.get("id")
    yt_title = str(top.get("title") or "").strip()
    if not video_id or not yt_title:
        return None

    similarity = compute_title_similarity(podcast_name, episode_title, yt_title)
    if similarity < SIMILARITY_THRESHOLD:
        logger.debug(
            "YouTube match rejected (sim=%.2f < %.2f): '%s' vs '%s'",
            similarity,
            SIMILARITY_THRESHOLD,
            episode_title,
            yt_title,
        )
        return None

    logger.info(
        "YouTube match found (sim=%.2f): '%s' -> %s",
        similarity,
        yt_title,
        video_id,
    )
    return str(video_id), yt_title


def fetch_youtube_transcript(video_id: str, languages: tuple[str, ...] = ("he", "en")) -> str | None:
    """Fetch YouTube captions (he/en) via youtube-transcript-api (supports v0.6.x and v1.x)."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        logger.debug("youtube-transcript-api not installed")
        return None

    try:
        # v1.x instance API
        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):
            fetched = api.fetch(video_id, languages=list(languages))
            parts = [
                getattr(item, "text", None) or (item.get("text") if isinstance(item, dict) else "")
                for item in fetched
            ]
        else:
            # v0.6.x static API
            items = YouTubeTranscriptApi.get_transcript(video_id, languages=list(languages))
            parts = [item.get("text", "") for item in items]

        text = " ".join(p.strip() for p in parts if p and p.strip())
        text = re.sub(r"\s+", " ", text).strip()
        return text if len(text) > 100 else None
    except Exception as exc:
        logger.debug("No YouTube transcript for %s: %s", video_id, exc)
        return None


def lookup_youtube_transcript(episode: Episode) -> tuple[str | None, str | None]:
    """Stage 2: Return (transcript_text, youtube_url) if a matching YouTube transcript exists."""
    video_id = episode.youtube_video_id
    if not video_id:
        match = search_youtube_match(episode.podcast_name, episode.title)
        if not match:
            return None, None
        video_id, _ = match

    transcript = fetch_youtube_transcript(video_id, languages=("he", "en"))
    if not transcript:
        return None, None

    return transcript, f"https://www.youtube.com/watch?v={video_id}"


def estimate_audio_tokens(duration_minutes: float | None) -> int:
    """Estimate Gemini audio tokens (~32 tokens/sec -> 1920 tokens/min)."""
    mins = duration_minutes if duration_minutes is not None else 30.0
    return max(1000, int(mins * GEMINI_AUDIO_TOKENS_PER_MINUTE))


def estimate_text_tokens(text: str) -> int:
    """Rough token estimate (~4 chars per token for mixed Hebrew/English)."""
    return max(200, len(text) // 4)


def prepare_episode_content(episode: Episode) -> PreparedContent:
    """Run Stage 2 (YouTube transcript cross-lookup) and determine processing mode."""
    transcript, yt_url = lookup_youtube_transcript(episode)
    if transcript:
        return PreparedContent(
            mode="transcript",
            transcript_text=transcript,
            youtube_url=yt_url,
            estimated_tokens=estimate_text_tokens(transcript),
        )

    if episode.audio_url:
        return PreparedContent(
            mode="audio",
            estimated_tokens=estimate_audio_tokens(episode.duration_minutes),
        )

    return PreparedContent(
        mode="skipped",
        skip_reason="no_transcript_or_audio_url",
    )


@contextmanager
def download_and_compress_audio(audio_url: str) -> Iterator[Path]:
    """Stage 3: Download RSS audio to temp dir and compress with ffmpeg if available.

    Always cleans up the temporary directory in a finally block.
    """
    with tempfile.TemporaryDirectory(prefix="podcast_digest_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        raw_file = tmp_path / "raw_audio.mp3"
        compressed_file = tmp_path / "compressed_audio.mp3"

        logger.info("Downloading audio: %s", audio_url)
        with requests.get(
            audio_url,
            stream=True,
            timeout=60,
            headers={"User-Agent": "daily-podcast-digest/1.0"},
        ) as resp:
            resp.raise_for_status()
            with raw_file.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 64):
                    if chunk:
                        f.write(chunk)

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            logger.info("Compressing audio via ffmpeg (-ac 1 -ar 16000 -b:a 24k)")
            cmd = [
                ffmpeg_bin,
                "-y",
                "-i",
                str(raw_file),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-b:a",
                "24k",
                str(compressed_file),
            ]
            result = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=180,
                check=False,
            )
            if result.returncode == 0 and compressed_file.exists() and compressed_file.stat().st_size > 0:
                yield compressed_file
                return
            logger.warning("ffmpeg compression failed (code %s); using raw audio", result.returncode)

        yield raw_file
