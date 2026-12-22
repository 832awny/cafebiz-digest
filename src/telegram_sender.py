"""Send the generated CafeBiz Digest .docx file to Telegram."""

from __future__ import annotations

import logging
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .scraper import Article

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))


def build_caption(articles: list[Article]) -> str:
    now_str = datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M")
    counts = Counter(a.category for a in articles)
    breakdown = " • ".join(f"{k}: {v}" for k, v in counts.most_common())
    return (
        f"📰 *CAFEBIZ DIGEST* — {now_str} (GMT+7)\n"
        f"Tổng hợp *{len(articles)} bài báo mới nhất* (đã lọc thời sự, thời tiết, showbiz/drama).\n"
        f"Chuyên mục: {breakdown}"
    )


def send_docx_to_telegram(
    docx_path: str | Path,
    articles: list[Article],
    bot_token: str | None = None,
    chat_id: str | None = None,
) -> None:
    token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    target_chat = (chat_id or os.getenv("TELEGRAM_CHAT_ID") or "").strip()

    if not token or not target_chat:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID environment variables.")

    path = Path(docx_path)
    if not path.exists():
        raise FileNotFoundError(f"Digest file not found: {path}")

    caption = build_caption(articles)
    url = f"https://api.telegram.org/bot{token}/sendDocument"

    with path.open("rb") as f:
        resp = requests.post(
            url,
            data={
                "chat_id": target_chat,
                "caption": caption,
                "parse_mode": "Markdown",
            },
            files={
                "document": (
                    path.name,
                    f,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            timeout=120,
        )

    if not resp.ok:
        raise RuntimeError(f"Telegram API error ({resp.status_code}): {resp.text}")

    logger.info("Successfully sent %s to Telegram chat %s.", path.name, target_chat)
