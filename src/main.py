"""Main entrypoint for cafebiz-digest."""

from __future__ import annotations

import argparse
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .docx_builder import build_digest_docx
from .scraper import fetch_latest_articles
from .summarizer import summarize_articles
from .telegram_sender import send_docx_to_telegram

VN_TZ = timezone(timedelta(hours=7))


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate CafeBiz Digest .docx and send to Telegram.")
    parser.add_argument("--count", type=int, default=50, help="Number of articles to include (default: 50).")
    parser.add_argument("--output-dir", type=str, default="output", help="Directory for the generated .docx file.")
    parser.add_argument("--skip-telegram", action="store_true", help="Build .docx without sending to Telegram.")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("cafebiz-digest")

    logger.info("Starting CafeBiz Digest (target=%d articles)...", args.count)
    articles = fetch_latest_articles(target_count=args.count)
    if not articles:
        logger.error("No articles were collected from cafebiz.vn.")
        return 1

    summarize_articles(articles, api_key=os.getenv("GEMINI_API_KEY"))

    today_tag = datetime.now(VN_TZ).strftime("%Y%m%d_%H%M")
    out_file = Path(args.output_dir) / f"CafeBiz_Digest_{today_tag}.docx"
    build_digest_docx(articles, out_file)

    if args.skip_telegram:
        logger.info("Skipping Telegram upload (--skip-telegram). File ready at: %s", out_file)
    else:
        send_docx_to_telegram(
            out_file,
            articles,
            bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            chat_id=os.getenv("TELEGRAM_CHAT_ID"),
        )

    logger.info("Done!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
