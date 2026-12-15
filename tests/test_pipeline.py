"""Unit tests for daily-podcast-digest core logic."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from config import Config
from emailer import RunStats, SummarizedEpisode, build_digest_html
from main import parse_args
from processor import compute_title_similarity, metadata_prefilter
from sources import Episode, extract_pocketcasts_list_uuid, parse_duration_minutes, parse_opml
from summarizer import TokenUsage, append_usage_log, build_summary_prompt, get_monthly_usage


def _sample_config(**overrides) -> Config:
    base = dict(
        gemini_api_key="test-key",
        gemini_model="gemini-2.5-flash",
        gmail_user="sender@gmail.com",
        gmail_app_password="app-password",
        recipient_email="rcpt@gmail.com",
        lookback_hours=24,
        max_episodes_per_run=20,
        min_duration_minutes=7,
        max_duration_minutes=180,
        exclude_title_keywords=["שידור חוזר", "Trailer", "Promo"],
        enable_relevance_gate=False,
        interest_topics=["AI"],
    )
    base.update(overrides)
    return Config(**base)


def _sample_episode(**overrides) -> Episode:
    base = dict(
        guid="ep-1",
        podcast_name="Tech Talks",
        title="The Future of AI Agents",
        description="Deep dive into agentic workflows.",
        published_at=datetime.now(timezone.utc),
        duration_minutes=45.0,
        audio_url="https://example.com/ep1.mp3",
        link="https://example.com/ep1",
        source_type="rss",
    )
    base.update(overrides)
    return Episode(**base)


class PipelineTests(unittest.TestCase):
    def test_parse_duration_minutes(self) -> None:
        self.assertEqual(parse_duration_minutes("01:00:00"), 60.0)
        self.assertEqual(parse_duration_minutes("45:30"), 45.5)
        self.assertEqual(parse_duration_minutes("3600"), 60.0)
        self.assertIsNone(parse_duration_minutes("invalid"))

    def test_parse_opml_deduplicates(self) -> None:
        opml_content = """<?xml version="1.0" encoding="UTF-8"?>
        <opml version="1.0">
          <body>
            <outline text="feeds">
              <outline type="rss" text="Show A" xmlUrl="https://example.com/a.xml" />
              <outline type="rss" text="Show A Dup" xmlUrl="https://example.com/a.xml" />
              <outline type="rss" title="Show B" xmlUrl="https://example.com/b.xml" />
            </outline>
          </body>
        </opml>
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "subs.opml"
            path.write_text(opml_content, encoding="utf-8")
            sources = parse_opml(path)
            self.assertEqual(len(sources), 2)
            self.assertEqual(sources[0].name, "Show A")
            self.assertEqual(sources[1].name, "Show B")

    def test_metadata_prefilter(self) -> None:
        cfg = _sample_config()
        self.assertTrue(metadata_prefilter(_sample_episode(duration_minutes=30.0), cfg).passed)
        self.assertFalse(metadata_prefilter(_sample_episode(duration_minutes=4.0), cfg).passed)
        self.assertFalse(metadata_prefilter(_sample_episode(duration_minutes=200.0), cfg).passed)
        self.assertFalse(metadata_prefilter(_sample_episode(title="Season 2 Trailer"), cfg).passed)
        self.assertFalse(metadata_prefilter(_sample_episode(title="פרק מיוחד - שידור חוזר"), cfg).passed)

    def test_title_similarity(self) -> None:
        sim = compute_title_similarity("Lex Fridman", "Demis Hassabis: DeepMind", "Demis Hassabis: DeepMind | Lex Fridman Podcast")
        self.assertGreaterEqual(sim, 0.65)
        low_sim = compute_title_similarity("Lex Fridman", "Demis Hassabis: DeepMind", "Cooking Pasta 101")
        self.assertLess(low_sim, 0.65)

    def test_build_digest_html_rtl(self) -> None:
        ep = _sample_episode()
        item = SummarizedEpisode(
            episode=ep,
            summary_markdown="**בשורה התחתונה:**\nסיכום קצר.\n\n**נקודות מפתח:**\n- נקודה ראשונה",
            source_mode="transcript",
            link_url="https://youtube.com/watch?v=123",
            tokens_used=1500,
        )
        html_out = build_digest_html([item], RunStats(scanned=5, skipped=4, summarized=1, total_tokens=1500, estimated_cost_usd=0.001))
        self.assertIn('dir="rtl"', html_out)
        self.assertIn("תמליל", html_out)
        self.assertIn("Tech Talks", html_out)
        self.assertIn("1,500", html_out)

    def test_cli_flags(self) -> None:
        self.assertTrue(parse_args(["--dry-run"]).dry_run)
        self.assertTrue(parse_args(["--test-one"]).test_one)
        self.assertTrue(parse_args(["--init-state"]).init_state)

    def test_extract_pocketcasts_list_uuid(self) -> None:
        url = "https://lists.pocketcasts.com/f7561e64-482e-4580-96d7-389e0b9c3bca"
        self.assertEqual(extract_pocketcasts_list_uuid(url), "f7561e64-482e-4580-96d7-389e0b9c3bca")
        self.assertIsNone(extract_pocketcasts_list_uuid("https://example.com/no-uuid"))

    def test_build_summary_prompt_sections(self) -> None:
        prompt = build_summary_prompt(_sample_episode(), transcript_text="Sample transcript")
        self.assertIn("**בשורה התחתונה:**", prompt)
        self.assertIn("**כלים ופעולות יישומיות (פרקטיקה):**", prompt)
        self.assertIn("**ידע מעניין ותובנות מפתיעות:**", prompt)
        self.assertIn("אין המלצות יישומיות ישירות בפרק זה", prompt)
        self.assertIn("Sample transcript", prompt)

    def test_usage_log_and_monthly_aggregation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage_log.csv"
            ep = _sample_episode()
            usage = TokenUsage(prompt_tokens=1000, thinking_tokens=500, candidates_tokens=250, is_audio=False)
            append_usage_log(log_path, ep, "youtube_transcript", usage)
            append_usage_log(log_path, ep, "rss_audio", TokenUsage(prompt_tokens=2000, thinking_tokens=0, candidates_tokens=250, is_audio=True))
            tokens, cost = get_monthly_usage(log_path)
            self.assertEqual(tokens, 4000)
            self.assertGreater(cost, 0.0)

    def test_email_footer_and_cap_notice(self) -> None:
        ep = _sample_episode()
        item = SummarizedEpisode(
            episode=ep,
            summary_markdown="**בשורה התחתונה:**\nסיכום.",
            source_mode="transcript",
            link_url="https://youtube.com/watch?v=123",
            tokens_used=1500,
        )
        stats = RunStats(
            scanned=10,
            skipped=9,
            summarized=1,
            text_count=1,
            audio_count=0,
            total_tokens=1500,
            estimated_cost_usd=0.002,
            monthly_tokens=2000000,
            monthly_cost_usd=1.25,
            max_monthly_tokens=2000000,
            monthly_cap_reached=True,
        )
        html_out = build_digest_html([item], stats)
        self.assertIn("הושגה מכסת הטוקנים החודשית", html_out)
        self.assertIn("תמליל: 1 | אודיו: 0", html_out)
        self.assertIn("100.0% מהתקרה", html_out)


if __name__ == "__main__":
    unittest.main()
