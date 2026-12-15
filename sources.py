"""Feed discovery and episode fetching from Pocket Casts OPML and YouTube channels."""

from __future__ import annotations

import calendar
import json
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import feedparser
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = "daily-podcast-digest/1.0 (+https://github.com/daily-podcast-digest)"


@dataclass
class Episode:
    guid: str
    podcast_name: str
    title: str
    description: str
    published_at: datetime
    duration_minutes: float | None
    audio_url: str | None
    link: str
    source_type: str  # "rss" | "youtube"
    youtube_video_id: str | None = None


@dataclass(frozen=True)
class FeedSource:
    name: str
    url: str
    source_type: str = "rss"


def _strip_html(raw_html: str | None) -> str:
    if not raw_html:
        return ""
    text = BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def parse_duration_minutes(raw_duration: Any) -> float | None:
    """Parse iTunes duration ('HH:MM:SS', 'MM:SS', or seconds) into minutes."""
    if raw_duration is None:
        return None
    if isinstance(raw_duration, (int, float)):
        return round(float(raw_duration) / 60.0, 2) if raw_duration >= 0 else None

    s = str(raw_duration).strip()
    if not s:
        return None

    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return None
        if len(nums) == 3:
            seconds = nums[0] * 3600 + nums[1] * 60 + nums[2]
        elif len(nums) == 2:
            seconds = nums[0] * 60 + nums[1]
        else:
            return None
        return round(seconds / 60.0, 2)

    try:
        seconds = float(s)
        return round(seconds / 60.0, 2) if seconds >= 0 else None
    except ValueError:
        return None


def _parse_entry_datetime(entry: Any) -> datetime | None:
    struct_time = entry.get("published_parsed") or entry.get("updated_parsed")
    if not struct_time:
        return None
    try:
        ts = calendar.timegm(struct_time)
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    except Exception:
        return None


def _extract_audio_url(entry: Any) -> str | None:
    enclosures = entry.get("enclosures") or []
    for enc in enclosures:
        href = enc.get("href") or enc.get("url")
        enc_type = (enc.get("type") or "").lower()
        if href and ("audio" in enc_type or enc_type == ""):
            return str(href).strip()
    for enc in enclosures:
        href = enc.get("href") or enc.get("url")
        if href:
            return str(href).strip()

    for link in entry.get("links") or []:
        if link.get("rel") == "enclosure" and link.get("href"):
            return str(link["href"]).strip()
    return None


def _parse_opml_root(root: ET.Element) -> list[FeedSource]:
    """Extract deduplicated RSS FeedSources from an OPML XML root element."""
    sources: list[FeedSource] = []
    seen_urls: set[str] = set()

    for outline in root.iter("outline"):
        xml_url = outline.attrib.get("xmlUrl") or outline.attrib.get("xmlurl")
        if not xml_url:
            continue
        xml_url = xml_url.strip()
        if xml_url in seen_urls:
            continue
        seen_urls.add(xml_url)
        name = (
            outline.attrib.get("title")
            or outline.attrib.get("text")
            or xml_url
        ).strip()
        sources.append(FeedSource(name=name, url=xml_url, source_type="rss"))

    return sources


def parse_opml(opml_path: Path) -> list[FeedSource]:
    """Parse Pocket Casts OPML export into a deduplicated list of RSS FeedSources."""
    if not opml_path.exists():
        logger.warning("OPML file not found: %s", opml_path)
        return []

    tree = ET.parse(opml_path)
    return _parse_opml_root(tree.getroot())


def extract_pocketcasts_list_uuid(list_url: str) -> str | None:
    """Extract the UUID from a Pocket Casts shared list URL."""
    match = re.search(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        list_url,
    )
    return match.group(0) if match else None


def fetch_pocketcasts_list(list_url: str, timeout_seconds: int = 15) -> list[FeedSource]:
    """Fetch podcast RSS feeds from a live Pocket Casts shared list URL.

    Tries the public .json endpoint first, then .opml, then HTML OPML link extraction.
    """
    uuid = extract_pocketcasts_list_uuid(list_url)
    base_url = f"https://lists.pocketcasts.com/{uuid}" if uuid else list_url.rstrip("/")
    headers = {"User-Agent": USER_AGENT}

    # 1. Try JSON endpoint
    try:
        resp = requests.get(f"{base_url}.json", timeout=timeout_seconds, headers=headers)
        if resp.ok:
            data = resp.json()
            podcasts = data.get("podcasts") or []
            sources: list[FeedSource] = []
            seen_urls: set[str] = set()
            for pod in podcasts:
                if not isinstance(pod, dict):
                    continue
                feed_url = (pod.get("feed") or pod.get("feed_url") or "").strip()
                if not feed_url or feed_url in seen_urls:
                    continue
                seen_urls.add(feed_url)
                title = (pod.get("title") or feed_url).strip()
                sources.append(FeedSource(name=title, url=feed_url, source_type="rss"))
            if sources:
                logger.info("Loaded %d podcasts from Pocket Casts list JSON (%s)", len(sources), base_url)
                return sources
    except Exception as exc:
        logger.debug("Pocket Casts JSON fetch failed (%s): %s", base_url, exc)

    # 2. Try .opml endpoint
    try:
        resp = requests.get(f"{base_url}.opml", timeout=timeout_seconds, headers=headers)
        if resp.ok and "<opml" in resp.text.lower():
            root = ET.fromstring(resp.content)
            sources = _parse_opml_root(root)
            if sources:
                logger.info("Loaded %d podcasts from Pocket Casts list OPML (%s)", len(sources), base_url)
                return sources
    except Exception as exc:
        logger.debug("Pocket Casts OPML fetch failed (%s): %s", base_url, exc)

    # 3. Fallback: scrape HTML page for an .opml link
    try:
        resp = requests.get(list_url, timeout=timeout_seconds, headers=headers)
        if resp.ok:
            soup = BeautifulSoup(resp.text, "html.parser")
            for a_tag in soup.find_all("a", href=True):
                href = str(a_tag["href"]).strip()
                if ".opml" in href.lower():
                    opml_resp = requests.get(href, timeout=timeout_seconds, headers=headers)
                    if opml_resp.ok:
                        root = ET.fromstring(opml_resp.content)
                        sources = _parse_opml_root(root)
                        if sources:
                            logger.info("Loaded %d podcasts from scraped OPML link (%s)", len(sources), href)
                            return sources
    except Exception as exc:
        logger.warning("Pocket Casts HTML scrape failed (%s): %s", list_url, exc)

    return []


def parse_youtube_channels(json_path: Path) -> tuple[list[FeedSource], list[dict[str, str]]]:
    """Parse optional youtube_channels.json.

    Returns:
        - rss_sources: YouTube channel Atom feeds (fast HTTP fetch)
        - ytdlp_channels: Channel URLs/@handles requiring yt-dlp lookup
    """
    if not json_path.exists():
        return [], []

    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse %s: %s", json_path, exc)
        return [], []

    if not isinstance(data, list):
        logger.warning("%s must contain a JSON array", json_path)
        return [], []

    rss_sources: list[FeedSource] = []
    ytdlp_channels: list[dict[str, str]] = []

    for item in data:
        if isinstance(item, str):
            val = item.strip()
            name = val
            channel_id = val if val.startswith("UC") and " " not in val else None
            url = val if val.startswith("http") else None
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("channel_id") or item.get("url") or "YouTube").strip()
            channel_id = str(item.get("channel_id") or "").strip() or None
            url = str(item.get("url") or "").strip() or None
        else:
            continue

        if url and "feeds/videos.xml" in url:
            rss_sources.append(FeedSource(name=name, url=url, source_type="youtube"))
        elif channel_id:
            feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
            rss_sources.append(FeedSource(name=name, url=feed_url, source_type="youtube"))
        elif url and "/channel/UC" in url:
            match = re.search(r"/channel/(UC[\w-]+)", url)
            if match:
                feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={match.group(1)}"
                rss_sources.append(FeedSource(name=name, url=feed_url, source_type="youtube"))
            else:
                ytdlp_channels.append({"name": name, "url": url})
        elif url:
            ytdlp_channels.append({"name": name, "url": url})

    return rss_sources, ytdlp_channels


def _fetch_single_rss(
    source: FeedSource,
    cutoff: datetime | None,
    timeout_seconds: int,
) -> list[Episode]:
    """Fetch and parse a single RSS or YouTube Atom feed with timeout."""
    resp = requests.get(
        source.url,
        timeout=timeout_seconds,
        headers={"User-Agent": USER_AGENT},
    )
    resp.raise_for_status()

    parsed = feedparser.parse(resp.content)
    feed_title = (parsed.feed.get("title") or source.name or "").strip()
    episodes: list[Episode] = []

    for entry in parsed.entries:
        published_at = _parse_entry_datetime(entry)
        if published_at is None:
            # If no date is present, skip when filtering by lookback, include in init-state
            if cutoff is not None:
                continue
            published_at = datetime.now(timezone.utc)

        if cutoff is not None and published_at < cutoff:
            continue

        title = str(entry.get("title") or "Untitled Episode").strip()
        link = str(entry.get("link") or "").strip()
        audio_url = _extract_audio_url(entry)
        raw_guid = entry.get("id") or entry.get("guid") or audio_url or link or f"{feed_title}::{title}"
        guid = str(raw_guid).strip()

        raw_desc = (
            entry.get("summary")
            or entry.get("description")
            or (entry.get("content", [{}])[0].get("value") if entry.get("content") else "")
        )
        description = _strip_html(raw_desc)
        duration_minutes = parse_duration_minutes(entry.get("itunes_duration"))

        yt_video_id = entry.get("yt_videoid")
        if not yt_video_id and source.source_type == "youtube" and link:
            m = re.search(r"[?&]v=([\w-]{11})", link)
            if m:
                yt_video_id = m.group(1)

        if source.source_type == "rss" and not audio_url and not link:
            continue

        episodes.append(
            Episode(
                guid=guid,
                podcast_name=feed_title or source.name,
                title=title,
                description=description,
                published_at=published_at,
                duration_minutes=duration_minutes,
                audio_url=audio_url,
                link=link or (audio_url or ""),
                source_type=source.source_type,
                youtube_video_id=str(yt_video_id) if yt_video_id else None,
            )
        )

    return episodes


def _fetch_ytdlp_channel(
    channel: dict[str, str],
    cutoff: datetime | None,
) -> list[Episode]:
    """Fetch recent videos from a YouTube channel URL/@handle via yt-dlp without downloading."""
    try:
        import yt_dlp
    except ImportError:
        logger.warning("yt-dlp not installed; skipping YouTube channel %s", channel["url"])
        return []

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "playlistend": 10,
    }
    episodes: list[Episode] = []
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(channel["url"], download=False)
        if not info:
            return []
        channel_name = info.get("channel") or info.get("uploader") or channel["name"]
        for entry in info.get("entries") or []:
            if not entry:
                continue
            video_id = entry.get("id")
            title = str(entry.get("title") or "").strip()
            if not video_id or not title:
                continue

            ts = entry.get("timestamp")
            if ts:
                published_at = datetime.fromtimestamp(float(ts), tz=timezone.utc)
            elif entry.get("upload_date"):
                try:
                    published_at = datetime.strptime(entry["upload_date"], "%Y%m%d").replace(
                        tzinfo=timezone.utc
                    )
                except ValueError:
                    published_at = datetime.now(timezone.utc)
            else:
                # Flat extraction sometimes omits timestamp; skip unless init-state
                if cutoff is not None:
                    continue
                published_at = datetime.now(timezone.utc)

            if cutoff is not None and published_at < cutoff:
                continue

            duration_sec = entry.get("duration")
            duration_minutes = round(float(duration_sec) / 60.0, 2) if duration_sec else None
            url = entry.get("url") or f"https://www.youtube.com/watch?v={video_id}"
            if not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={video_id}"

            episodes.append(
                Episode(
                    guid=f"yt:{video_id}",
                    podcast_name=str(channel_name).strip(),
                    title=title,
                    description=str(entry.get("description") or "").strip(),
                    published_at=published_at,
                    duration_minutes=duration_minutes,
                    audio_url=None,
                    link=url,
                    source_type="youtube",
                    youtube_video_id=str(video_id),
                )
            )
    return episodes


def fetch_all_episodes(
    opml_path: Path,
    youtube_channels_path: Path,
    lookback_hours: int,
    timeout_seconds: int = 15,
    max_workers: int = 10,
    ignore_lookback: bool = False,
    pocketcasts_list_url: str = "",
) -> tuple[list[Episode], int, int]:
    """Fetch episodes from Pocket Casts live list (or OPML fallback) and YouTube channels.

    Returns:
        (episodes_sorted_newest_first, total_feeds_count, failed_feeds_count)
    """
    rss_sources: list[FeedSource] = []
    if pocketcasts_list_url:
        rss_sources = fetch_pocketcasts_list(pocketcasts_list_url, timeout_seconds=timeout_seconds)
        if not rss_sources:
            logger.warning("Falling back to local OPML (%s) because live Pocket Casts list returned no feeds.", opml_path)

    if not rss_sources:
        rss_sources = parse_opml(opml_path)
    yt_rss_sources, ytdlp_channels = parse_youtube_channels(youtube_channels_path)
    all_rss = rss_sources + yt_rss_sources

    cutoff = (
        None
        if ignore_lookback
        else datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    )

    episodes: list[Episode] = []
    failed_feeds = 0

    if all_rss:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(_fetch_single_rss, src, cutoff, timeout_seconds): src
                for src in all_rss
            }
            for future in as_completed(future_map):
                src = future_map[future]
                try:
                    feed_episodes = future.result()
                    episodes.extend(feed_episodes)
                except Exception as exc:
                    failed_feeds += 1
                    logger.warning("Feed failed [%s] (%s): %s", src.name, src.url, exc)

    for ch in ytdlp_channels:
        try:
            episodes.extend(_fetch_ytdlp_channel(ch, cutoff))
        except Exception as exc:
            failed_feeds += 1
            logger.warning("YouTube channel failed [%s]: %s", ch["name"], exc)

    episodes.sort(key=lambda ep: ep.published_at, reverse=True)
    total_feeds = len(all_rss) + len(ytdlp_channels)
    return episodes, total_feeds, failed_feeds
