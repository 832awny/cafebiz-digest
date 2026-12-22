"""Build timestamped JSON archive for CafeBiz Digest (14-day retention)."""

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
RETENTION_DAYS = 14


def _parse_entry_dt(entry: dict) -> datetime | None:
    iso = entry.get("updated_iso") or ""
    if iso:
        try:
            dt = datetime.fromisoformat(iso)
            return dt if dt.tzinfo else dt.replace(tzinfo=VN_TZ)
        except ValueError:
            pass
    run_id = entry.get("id") or ""
    try:
        return datetime.strptime(run_id, "%Y-%m-%d_%H%M").replace(tzinfo=VN_TZ)
    except ValueError:
        return None


def _load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read %s (%s); starting fresh.", path, exc)
        return default


def build_web_data(
    articles: list[Article],
    data_dir: str | Path = "docs/data/cafebiz",
    retention_days: int = RETENTION_DAYS,
) -> Path:
    """Save a new CafeBiz run snapshot, update index.json (newest first), and prune old runs."""
    now = datetime.now(VN_TZ)
    run_id = now.strftime("%Y-%m-%d_%H%M")
    filename = f"{run_id}.json"

    out_dir = Path(data_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    counts = Counter(a.category for a in articles)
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
        "id": run_id,
        "title": "CAFEBIZ DIGEST",
        "subtitle": f"Bản tin tổng hợp {len(articles)} bài báo mới nhất (Kinh doanh • Vĩ mô • Công nghệ • Sống)",
        "updated_at": now.strftime("%d/%m/%Y %H:%M"),
        "updated_iso": now.isoformat(),
        "total_articles": len(articles),
        "category_stats": category_stats,
        "articles": items,
    }

    snapshot_path = out_dir / filename
    snapshot_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Saved CafeBiz snapshot to %s (%d articles).", snapshot_path, len(articles))

    # Update index.json (newest first) & prune snapshots older than retention_days
    index_path = out_dir / "index.json"
    existing_index = _load_json(index_path, {"runs": []})
    runs = existing_index.get("runs", []) if isinstance(existing_index, dict) else []

    new_entry = {
        "id": run_id,
        "file": filename,
        "label": f"Đợt {now.strftime('%d/%m/%Y %H:%M')} ({len(articles)} bài)",
        "updated_at": now.strftime("%d/%m/%Y %H:%M"),
        "updated_iso": now.isoformat(),
        "total_articles": len(articles),
        "category_stats": category_stats,
    }

    # Replace if same minute run_id already exists
    runs = [r for r in runs if r.get("id") != run_id]
    runs.append(new_entry)

    cutoff = now - timedelta(days=retention_days)
    kept_runs: list[dict] = []
    kept_files: set[str] = set()

    for entry in runs:
        entry_dt = _parse_entry_dt(entry)
        entry_file = entry.get("file") or f"{entry.get('id', '')}.json"
        if entry_dt is not None and entry_dt < cutoff:
            old_path = out_dir / entry_file
            if old_path.exists():
                try:
                    old_path.unlink()
                    logger.info("Pruned expired CafeBiz snapshot: %s", old_path.name)
                except OSError as exc:
                    logger.warning("Failed to delete expired snapshot %s: %s", old_path, exc)
            continue
        if (out_dir / entry_file).exists():
            kept_runs.append(entry)
            kept_files.add(entry_file)

    # Also remove stray expired .json files not listed in index.json
    for fp in out_dir.glob("*.json"):
        if fp.name == "index.json" or fp.name in kept_files:
            continue
        try:
            stem_dt = datetime.strptime(fp.stem, "%Y-%m-%d_%H%M").replace(tzinfo=VN_TZ)
            if stem_dt < cutoff:
                fp.unlink()
                logger.info("Pruned stray expired CafeBiz snapshot: %s", fp.name)
        except ValueError:
            pass

    kept_runs.sort(
        key=lambda r: _parse_entry_dt(r) or datetime(1970, 1, 1, tzinfo=VN_TZ),
        reverse=True,
    )

    index_payload = {
        "updated_at": now.strftime("%d/%m/%Y %H:%M"),
        "updated_iso": now.isoformat(),
        "retention_days": retention_days,
        "runs": kept_runs,
    }
    index_path.write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Updated %s (%d active run(s)).", index_path, len(kept_runs))
    return snapshot_path
