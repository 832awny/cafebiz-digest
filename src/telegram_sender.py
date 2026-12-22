"""Send concise Telegram notifications for CafeBiz Digest and YouTube Digest."""

from __future__ import annotations

import logging
import os
from collections import Counter
from datetime import datetime, timedelta, timezone

import requests

from .scraper import Article

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))

DEFAULT_WEB_URL = "https://832awny.github.io/cafebiz-digest/"
CATEGORY_ORDER = ["KINH DOANH", "VĨ MÔ", "CÔNG NGHỆ", "SỐNG"]
CHANNEL_ORDER = ["Tài chính & Kinh doanh", "Thầy Trần Việt Quân", "CafeLand"]


def _send_telegram_message(message: str, bot_token: str | None = None, chat_id: str | None = None) -> None:
    token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    target_chat = (chat_id or os.getenv("TELEGRAM_CHAT_ID") or "").strip()

    if not token or not target_chat:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID environment variables.")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": target_chat,
            "text": message,
            "parse_mode": "Markdown",
            "disable_web_page_preview": False,
        },
        timeout=30,
    )

    if not resp.ok:
        raise RuntimeError(f"Telegram API error ({resp.status_code}): {resp.text}")

    logger.info("Successfully sent notification to Telegram chat %s.", target_chat)


def build_message(articles: list[Article], web_url: str = DEFAULT_WEB_URL) -> str:
    """Build a short Markdown summary message for CafeBiz Digest."""
    now_str = datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M")
    counts = Counter(a.category for a in articles)

    ordered_parts = [f"{cat}: {counts[cat]}" for cat in CATEGORY_ORDER if counts.get(cat, 0) > 0]
    for cat, count in counts.items():
        if cat not in CATEGORY_ORDER:
            ordered_parts.append(f"{cat}: {count}")
    breakdown = " • ".join(ordered_parts)

    return (
        f"📰 *CAFEBIZ DIGEST* — {now_str} (GMT+7)\n"
        f"Đã cập nhật *{len(articles)} bài báo mới nhất* (đã lọc thời sự, thời tiết, showbiz/drama).\n"
        f"📊 Chuyên mục: {breakdown}\n"
        f"🌐 Đọc ngay: {web_url}"
    )


def send_digest_notification(
    articles: list[Article],
    web_url: str = DEFAULT_WEB_URL,
    bot_token: str | None = None,
    chat_id: str | None = None,
) -> None:
    """Send a short text message with CafeBiz stats and the GitHub Pages link."""
    message = build_message(articles, web_url=web_url)
    _send_telegram_message(message, bot_token=bot_token, chat_id=chat_id)


def build_youtube_message(videos: list[dict], web_url: str = DEFAULT_WEB_URL) -> str:
    """Build a short Markdown summary message for YouTube Digest."""
    now_str = datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M")
    counts = Counter(v.get("channel_tag", "Khác") for v in videos)

    lines = [
        f"• {tag}: *{counts[tag]} video*"
        for tag in CHANNEL_ORDER
        if counts.get(tag, 0) > 0
    ]
    for tag, count in counts.items():
        if tag not in CHANNEL_ORDER:
            lines.append(f"• {tag}: *{count} video*")

    breakdown = "\n".join(lines) if lines else "• Không có video mới trong đợt này."
    return (
        f"🎥 *YOUTUBE DIGEST* — {now_str} (GMT+7)\n"
        f"Đã tóm tắt *{len(videos)} video mới* từ 3 kênh theo dõi.\n"
        f"{breakdown}\n"
        f"🌐 Xem ngay: {web_url}"
    )


def send_youtube_notification(
    videos: list[dict],
    web_url: str = DEFAULT_WEB_URL,
    bot_token: str | None = None,
    chat_id: str | None = None,
) -> None:
    """Send a short text message with YouTube video counts per channel and the GitHub Pages link."""
    message = build_youtube_message(videos, web_url=web_url)
    _send_telegram_message(message, bot_token=bot_token, chat_id=chat_id)
