"""Build JSON data payload for the GitHub Pages web reader."""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .scraper import Article

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))

CATEGORY_ORDER = ["KINH DOANH", "VĨ MÔ", "CÔNG NGHỆ", "SỐNG"]


def build_web_data(
    articles: list[Article],
    output_path: str | Path = "docs/data/latest.json",
) -> Path:
    """Serialize summarized articles into docs/data/latest.json for GitHub Pages."""
    now = datetime.now(VN_TZ)
    counts = Counter(a.category for a in articles)

    # Keep consistent display order, then any unexpected category if present
    category_stats: dict[str, int] = {}
    for cat in CATEGORY_ORDER:
        if counts.get(cat, 0) > 0:
            category_stats[cat] = counts[cat]
    for cat, count in counts.items():
        if cat not in category_stats:
            category_stats[cat] = count

    items = []
    for idx, art in enumerate(articles, start=1):
        items.append(
            {
                "id": idx,
                "category": art.category,
                "published_at": art.published_str,
                "title": art.title,
                "sapo": art.sapo,
                "highlights": art.highlights[:4],
                "summary_paragraphs": art.summary_paragraphs[:2],
                "image_url": art.image_url or "",
                "image_caption": art.image_caption or "",
                "url": art.url,
            }
        )

    payload = {
        "title": "CAFEBIZ DIGEST",
        "subtitle": f"Bản tin tổng hợp {len(articles)} bài báo mới nhất (Kinh doanh • Vĩ mô • Công nghệ • Sống)",
        "updated_at": now.strftime("%d/%m/%Y %H:%M"),
        "updated_iso": now.isoformat(),
        "total_articles": len(articles),
        "category_stats": category_stats,
        "articles": items,
    }

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Saved web digest JSON to %s (%d articles).", out, len(articles))
    return out
