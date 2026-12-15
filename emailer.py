"""RTL Hebrew HTML email builder and Gmail SMTP sender."""

from __future__ import annotations

import html
import re
import smtplib
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from config import Config
from sources import Episode


@dataclass
class SummarizedEpisode:
    episode: Episode
    summary_markdown: str
    source_mode: str  # "transcript" | "audio"
    link_url: str
    tokens_used: int = 0


@dataclass
class RunStats:
    scanned: int = 0
    skipped: int = 0
    summarized: int = 0
    text_count: int = 0
    audio_count: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    monthly_tokens: int = 0
    monthly_cost_usd: float = 0.0
    max_monthly_tokens: int = 2_000_000
    monthly_cap_reached: bool = False


def _format_inline_md(text: str) -> str:
    escaped = html.escape(text)
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)


def markdown_to_rtl_html(md_text: str) -> str:
    """Convert structured Hebrew markdown summary into clean HTML."""
    lines = [line.rstrip() for line in md_text.splitlines()]
    html_parts: list[str] = []
    in_list = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            continue

        if stripped.startswith("- ") or stripped.startswith("* "):
            if not in_list:
                html_parts.append('<ul style="margin:6px 0 12px 0;padding-right:20px;padding-left:0;">')
                in_list = True
            item_html = _format_inline_md(stripped[2:].strip())
            html_parts.append(f'<li style="margin-bottom:6px;line-height:1.55;">{item_html}</li>')
        else:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            para_html = _format_inline_md(stripped)
            html_parts.append(f'<p style="margin:6px 0 8px 0;line-height:1.6;">{para_html}</p>')

    if in_list:
        html_parts.append("</ul>")

    return "\n".join(html_parts)


def build_digest_html(items: list[SummarizedEpisode], stats: RunStats) -> str:
    """Build a mobile-friendly RTL HTML email grouped by podcast."""
    grouped: dict[str, list[SummarizedEpisode]] = defaultdict(list)
    for item in items:
        grouped[item.episode.podcast_name].append(item)

    today_str = datetime.now().strftime("%d/%m/%Y")
    sections_html: list[str] = []

    for podcast_name, ep_items in grouped.items():
        cards: list[str] = []
        for item in ep_items:
            ep = item.episode
            is_transcript = item.source_mode == "transcript"
            badge_text = "תמליל" if is_transcript else "אודיו"
            badge_bg = "#e6f4ea" if is_transcript else "#e8f0fe"
            badge_fg = "#137333" if is_transcript else "#1967d2"

            duration_str = (
                f"{int(round(ep.duration_minutes))} דק׳"
                if ep.duration_minutes is not None
                else "משך לא ידוע"
            )
            summary_html = markdown_to_rtl_html(item.summary_markdown)
            safe_title = html.escape(ep.title)
            safe_link = html.escape(item.link_url or ep.link or "#")

            cards.append(
                f"""
                <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:16px;margin-bottom:14px;">
                  <div style="margin-bottom:8px;">
                    <span style="display:inline-block;background:{badge_bg};color:{badge_fg};font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;margin-left:8px;">{badge_text}</span>
                    <span style="color:#6b7280;font-size:12px;">⏱ {duration_str}</span>
                  </div>
                  <h3 style="margin:0 0 10px 0;font-size:17px;color:#111827;line-height:1.4;">
                    <a href="{safe_link}" style="color:#1a73e8;text-decoration:none;">{safe_title}</a>
                  </h3>
                  <div style="color:#1f2937;font-size:14px;">
                    {summary_html}
                  </div>
                  <div style="margin-top:10px;">
                    <a href="{safe_link}" style="display:inline-block;font-size:13px;color:#1a73e8;text-decoration:none;font-weight:600;">להאזנה / צפייה בפרק ←</a>
                  </div>
                </div>
                """
            )

        sections_html.append(
            f"""
            <div style="margin-bottom:24px;">
              <h2 style="margin:0 0 12px 0;font-size:19px;color:#0f172a;border-bottom:2px solid #e2e8f0;padding-bottom:6px;">
                🎙️ {html.escape(podcast_name)}
              </h2>
              {"".join(cards)}
            </div>
            """
        )

    cap_notice_html = ""
    if stats.monthly_cap_reached:
        cap_notice_html = (
            f'<div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;'
            f'border-radius:10px;padding:14px 16px;margin-bottom:18px;font-size:14px;line-height:1.55;">'
            f'<strong>⚠️ הושגה מכסת הטוקנים החודשית:</strong> '
            f'נוצלו {stats.monthly_tokens:,} מתוך {stats.max_monthly_tokens:,} טוקנים החודש. '
            f'עיבוד פרקים נוספים נעצר אוטומטית כדי למנוע חריגת עלויות.'
            f"</div>"
        )

    monthly_pct = (
        (stats.monthly_tokens / stats.max_monthly_tokens) * 100.0
        if stats.max_monthly_tokens > 0
        else 0.0
    )

    body_content = (
        "".join(sections_html)
        if sections_html
        else '<p style="color:#4b5563;font-size:15px;">לא נמצאו פרקים חדשים לסיכום ב-24 השעות האחרונות.</p>'
    )

    return f"""<!DOCTYPE html>
<html lang="he" dir="rtl">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>סיכום פודקאסטים יומי</title>
</head>
<body dir="rtl" style="margin:0;padding:0;background-color:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;direction:rtl;text-align:right;">
  <div style="max-width:680px;margin:0 auto;padding:16px;">
    <div style="background:linear-gradient(135deg,#1e293b,#0f172a);color:#ffffff;border-radius:12px;padding:20px 22px;margin-bottom:20px;">
      <h1 style="margin:0 0 6px 0;font-size:22px;">🎧 סיכום הפודקאסטים היומי</h1>
      <div style="font-size:13px;color:#cbd5e1;">{today_str} • {stats.summarized} פרקים מסוכמים</div>
    </div>

    {cap_notice_html}
    {body_content}

    <div style="margin-top:24px;padding:14px 16px;background:#e5e7eb;border-radius:8px;color:#374151;font-size:12px;line-height:1.7;">
      <div>
        <strong>סיכום יומי:</strong>
        סוכמו {stats.summarized} פרקים (תמליל: {stats.text_count} | אודיו: {stats.audio_count}) •
        נסרקו {stats.scanned} • דולגו {stats.skipped} •
        טוקנים היום: {stats.total_tokens:,} (עלות משוערת: ${stats.estimated_cost_usd:.4f})
      </div>
      <div style="margin-top:4px;">
        <strong>מצטבר חודשי:</strong>
        {stats.monthly_tokens:,} / {stats.max_monthly_tokens:,} טוקנים ({monthly_pct:.1f}% מהתקרה) •
        עלות חודשית משוערת: ${stats.monthly_cost_usd:.4f}
      </div>
    </div>
  </div>
</body>
</html>
"""


def send_digest_email(
    config: Config,
    items: list[SummarizedEpisode],
    stats: RunStats,
    subject_prefix: str = "",
) -> None:
    """Send the HTML digest via Gmail SMTP (smtp.gmail.com:465)."""
    if not config.gmail_user or not config.gmail_app_password or not config.recipient_email:
        raise ValueError("GMAIL_USER, GMAIL_APP_PASSWORD, and RECIPIENT_EMAIL must be set in .env")

    today_str = datetime.now().strftime("%d/%m/%Y")
    subject = f"{subject_prefix}🎧 סיכום פודקאסטים יומי - {today_str} ({stats.summarized} פרקים)"
    html_body = build_digest_html(items, stats)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.gmail_user
    msg["To"] = config.recipient_email
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
        server.login(config.gmail_user, config.gmail_app_password)
        server.sendmail(config.gmail_user, [config.recipient_email], msg.as_string())
