"""CLI entrypoint and daily orchestrator for daily-podcast-digest."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from config import Config, load_config
from emailer import RunStats, SummarizedEpisode, send_digest_email
from processor import (
    download_and_compress_audio,
    metadata_prefilter,
    prepare_episode_content,
)
from sources import Episode, fetch_all_episodes
from summarizer import GeminiSummarizer, UsageTracker, get_monthly_usage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("daily-podcast-digest")


def load_state(state_path: Path) -> dict:
    if not state_path.exists():
        return {"processed_guids": [], "last_run": None}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"processed_guids": [], "last_run": None}
        data.setdefault("processed_guids", [])
        return data
    except Exception as exc:
        logger.warning("Failed to read %s (%s); starting fresh state", state_path, exc)
        return {"processed_guids": [], "last_run": None}


def save_state(state_path: Path, processed_guids: set[str]) -> None:
    payload = {
        "processed_guids": sorted(processed_guids),
        "last_run": datetime.now(timezone.utc).isoformat(),
    }
    state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def run_init_state(config: Config) -> int:
    """Mark all currently existing episodes as seen without summarizing."""
    logger.info("Running --init-state: scanning all feeds in %s...", config.opml_path)
    episodes, total_feeds, failed_feeds = fetch_all_episodes(
        opml_path=config.opml_path,
        youtube_channels_path=config.youtube_channels_path,
        lookback_hours=config.lookback_hours,
        timeout_seconds=config.feed_timeout_seconds,
        max_workers=config.feed_workers,
        ignore_lookback=True,
        pocketcasts_list_url=config.pocketcasts_list_url,
    )
    state = load_state(config.state_path)
    seen = set(state.get("processed_guids", []))
    before = len(seen)
    for ep in episodes:
        seen.add(ep.guid)
    save_state(config.state_path, seen)
    logger.info(
        "State initialized: %d feeds (%d failed), %d new GUIDs recorded (total: %d).",
        total_feeds,
        failed_feeds,
        len(seen) - before,
        len(seen),
    )
    return 0


def run_dry_run(config: Config) -> int:
    """Scan feeds, run pre-filter + YouTube caption check, and print plan without Gemini/email."""
    logger.info("Running --dry-run (no Gemini tokens or email will be used)...")
    episodes, total_feeds, failed_feeds = fetch_all_episodes(
        opml_path=config.opml_path,
        youtube_channels_path=config.youtube_channels_path,
        lookback_hours=config.lookback_hours,
        timeout_seconds=config.feed_timeout_seconds,
        max_workers=config.feed_workers,
        pocketcasts_list_url=config.pocketcasts_list_url,
    )
    state = load_state(config.state_path)
    seen = set(state.get("processed_guids", []))
    unseen = [ep for ep in episodes if ep.guid not in seen]

    print(f"\nFeeds scanned: {total_feeds} (failed: {failed_feeds})")
    print(f"Episodes in last {config.lookback_hours}h: {len(episodes)} | Unseen: {len(unseen)}\n")

    if not unseen:
        print("No unseen episodes found.")
        return 0

    header = f"{'MODE':<10} | {'EST. TOKENS':>11} | {'DUR':>6} | {'PODCAST':<24} | {'EPISODE TITLE'}"
    print(header)
    print("-" * len(header))

    total_est_tokens = 0
    would_process = 0
    for ep in unseen:
        if would_process >= config.max_episodes_per_run:
            print(f"... capped at MAX_EPISODES_PER_RUN={config.max_episodes_per_run}")
            break

        decision = metadata_prefilter(ep, config)
        dur_str = f"{ep.duration_minutes:.0f}m" if ep.duration_minutes is not None else "n/a"
        pod_short = ep.podcast_name[:24]

        if not decision.passed:
            print(f"{'SKIP':<10} | {0:>11,} | {dur_str:>6} | {pod_short:<24} | {ep.title} [{decision.reason}]")
            continue

        prep = prepare_episode_content(ep)
        if prep.mode == "skipped":
            print(f"{'SKIP':<10} | {0:>11,} | {dur_str:>6} | {pod_short:<24} | {ep.title} [{prep.skip_reason}]")
            continue

        mode_label = "TEXT (YT)" if prep.mode == "transcript" else "AUDIO"
        total_est_tokens += prep.estimated_tokens
        would_process += 1
        print(f"{mode_label:<10} | {prep.estimated_tokens:>11,} | {dur_str:>6} | {pod_short:<24} | {ep.title}")

    print("-" * len(header))
    print(f"Would summarize: {would_process} episodes | Estimated total tokens: {total_est_tokens:,}\n")
    return 0


def _pace_request(delay_seconds: float) -> None:
    if delay_seconds > 0:
        time.sleep(delay_seconds)


def run_digest(config: Config, test_one: bool = False) -> int:
    """Run the full daily digest pipeline (or single-episode --test-one)."""
    summarizer = GeminiSummarizer(
        api_key=config.gemini_api_key,
        model=config.gemini_model,
        usage_log_path=config.usage_log_path,
    )
    tracker = UsageTracker()

    episodes, total_feeds, failed_feeds = fetch_all_episodes(
        opml_path=config.opml_path,
        youtube_channels_path=config.youtube_channels_path,
        lookback_hours=config.lookback_hours,
        timeout_seconds=config.feed_timeout_seconds,
        max_workers=config.feed_workers,
        pocketcasts_list_url=config.pocketcasts_list_url,
    )
    logger.info("Scanned %d feeds (%d failed). Found %d recent episodes.", total_feeds, failed_feeds, len(episodes))

    state = load_state(config.state_path)
    seen = set(state.get("processed_guids", []))
    candidates = [ep for ep in episodes if ep.guid not in seen]

    if test_one and not candidates and episodes:
        logger.info("No unseen episodes; --test-one falling back to newest available episode.")
        candidates = [episodes[0]]

    stats = RunStats(
        scanned=len(candidates),
        max_monthly_tokens=config.max_monthly_tokens,
    )
    summarized_items: list[SummarizedEpisode] = []
    limit = 1 if test_one else config.max_episodes_per_run

    for ep in candidates:
        if len(summarized_items) >= limit:
            break

        monthly_tokens_so_far, _ = get_monthly_usage(config.usage_log_path)
        if config.max_monthly_tokens > 0 and monthly_tokens_so_far >= config.max_monthly_tokens:
            logger.warning(
                "Monthly token cap reached (%d / %d tokens). Stopping further episode processing.",
                monthly_tokens_so_far,
                config.max_monthly_tokens,
            )
            stats.monthly_cap_reached = True
            break

        decision = metadata_prefilter(ep, config)
        if not decision.passed:
            logger.info("Skipping [%s - %s]: %s", ep.podcast_name, ep.title, decision.reason)
            stats.skipped += 1
            seen.add(ep.guid)
            continue

        if config.enable_relevance_gate:
            try:
                is_relevant = summarizer.check_relevance(ep, config.interest_topics, tracker)
                _pace_request(config.request_delay_seconds)
                if not is_relevant:
                    logger.info("Skipped by AI relevance gate: %s - %s", ep.podcast_name, ep.title)
                    stats.skipped += 1
                    seen.add(ep.guid)
                    continue
            except Exception as exc:
                logger.warning("Relevance gate failed for '%s' (%s); proceeding anyway", ep.title, exc)

        try:
            prep = prepare_episode_content(ep)
            if prep.mode == "skipped":
                logger.info("Skipping [%s - %s]: %s", ep.podcast_name, ep.title, prep.skip_reason)
                stats.skipped += 1
                seen.add(ep.guid)
                continue

            if prep.mode == "transcript":
                logger.info("Summarizing via YouTube transcript: %s - %s", ep.podcast_name, ep.title)
                summary_text, usage = summarizer.summarize_transcript(ep, prep.transcript_text, tracker)
                link_url = prep.youtube_url or ep.link
            else:
                logger.info("Summarizing via audio fallback: %s - %s", ep.podcast_name, ep.title)
                assert ep.audio_url is not None
                with download_and_compress_audio(ep.audio_url) as audio_path:
                    summary_text, usage = summarizer.summarize_audio(ep, audio_path, tracker)
                link_url = ep.link

            summarized_items.append(
                SummarizedEpisode(
                    episode=ep,
                    summary_markdown=summary_text,
                    source_mode=prep.mode,
                    link_url=link_url,
                    tokens_used=usage.total_tokens,
                )
            )
            stats.summarized += 1
            if prep.mode == "transcript":
                stats.text_count += 1
            else:
                stats.audio_count += 1
            seen.add(ep.guid)
            save_state(config.state_path, seen)
            _pace_request(config.request_delay_seconds)

        except Exception as exc:
            logger.error("Failed processing '%s - %s': %s", ep.podcast_name, ep.title, exc)
            stats.skipped += 1

    save_state(config.state_path, seen)
    monthly_tokens, monthly_cost_usd = get_monthly_usage(config.usage_log_path)
    stats.total_tokens = tracker.total_tokens
    stats.estimated_cost_usd = tracker.total_cost_usd
    stats.monthly_tokens = monthly_tokens
    stats.monthly_cost_usd = monthly_cost_usd

    logger.info("Run complete. %s", tracker.format_report())
    logger.info(
        "Month-to-date usage: %d / %d tokens ($%.4f USD)",
        monthly_tokens,
        config.max_monthly_tokens,
        monthly_cost_usd,
    )

    if summarized_items or stats.monthly_cap_reached:
        prefix = "[TEST] " if test_one else ""
        send_digest_email(config, summarized_items, stats, subject_prefix=prefix)
        logger.info("Digest email sent to %s (%d episodes).", config.recipient_email, len(summarized_items))
    else:
        logger.info("No episodes summarized; skipping email.")

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="daily-podcast-digest: Token-efficient Hebrew podcast summarizer.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Scan feeds and check YouTube captions without using Gemini or sending email.")
    group.add_argument("--test-one", action="store_true", help="Process only the single newest episode end-to-end and send a test email.")
    group.add_argument("--init-state", action="store_true", help="Mark all currently existing episodes as seen without summarizing.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config()

    if args.init_state:
        return run_init_state(config)
    if args.dry_run:
        return run_dry_run(config)
    return run_digest(config, test_one=args.test_one)


if __name__ == "__main__":
    sys.exit(main())
