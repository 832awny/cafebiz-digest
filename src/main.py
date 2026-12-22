"""Main entrypoint for cafebiz-digest (14-day archived web edition)."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from .scraper import fetch_latest_articles
from .summarizer import summarize_articles
from .telegram_sender import DEFAULT_WEB_URL, send_digest_notification
from .web_builder import RETENTION_DAYS, build_web_data


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build CafeBiz Digest JSON archive for GitHub Pages and send a Telegram notification."
    )
    parser.add_argument("--count", type=int, default=50, help="Number of articles to include (default: 50).")
    parser.add_argument(
        "--data-dir",
        type=str,
        default="docs/data/cafebiz",
        help="Directory for CafeBiz snapshot archive and index.json (default: docs/data/cafebiz).",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=RETENTION_DAYS,
        help=f"Days to retain historical snapshots (default: {RETENTION_DAYS}).",
    )
    parser.add_argument(
        "--web-url",
        type=str,
        default=DEFAULT_WEB_URL,
        help=f"Published GitHub Pages URL (default: {DEFAULT_WEB_URL}).",
    )
    parser.add_argument("--skip-telegram", action="store_true", help="Build JSON without sending Telegram notification.")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("cafebiz-digest")

    logger.info("Starting CafeBiz Digest archive build (target=%d articles)...", args.count)
    articles = fetch_latest_articles(target_count=args.count)
    if not articles:
        logger.error("No articles were collected from cafebiz.vn.")
        return 1

    summarize_articles(articles, api_key=os.getenv("GEMINI_API_KEY"))

    out_file = build_web_data(
        articles,
        data_dir=Path(args.data_dir),
        retention_days=args.retention_days,
    )

    if args.skip_telegram:
        logger.info("Skipping Telegram notification (--skip-telegram). Data ready at: %s", out_file)
    else:
        send_digest_notification(
            articles,
            web_url=args.web_url,
            bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            chat_id=os.getenv("TELEGRAM_CHAT_ID"),
        )

    logger.info("Done!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
