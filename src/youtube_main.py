"""Main entrypoint for YouTube Digest (3 channels, state tracking, 60-day archive)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .summarizer import call_gemini_json
from .telegram_sender import DEFAULT_WEB_URL, send_youtube_notification
from .youtube_scraper import (
    YouTubeVideo,
    fetch_new_youtube_videos,
    load_seen_state,
    save_seen_state,
)

logger = logging.getLogger("youtube-digest")

VN_TZ = timezone(timedelta(hours=7))
CHANNEL_ORDER = ["Tài chính & Kinh doanh", "Thầy Trần Việt Quân", "CafeLand"]
BATCH_SIZE = 5
RETENTION_DAYS = 60


def _fallback_summarize_video(video: YouTubeVideo) -> None:
    """Clean extractive fallback if Gemini is unavailable or fails."""
    source_text = video.transcript if video.transcript_source == "transcript" else (video.description or video.title)
    cleaned = re.sub(r"\s+", " ", source_text).strip()
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if len(s.strip()) >= 25]

    if not video.highlights:
        if sentences:
            video.highlights = [
                s[:220].rstrip(" ,;") + ("..." if len(s) > 220 else "")
                for s in sentences[:3]
            ]
        else:
            note = "Chưa có phụ đề chi tiết — tóm tắt từ thông tin tiêu đề video."
            video.highlights = [video.title, note]

    if not video.summary_paragraphs:
        if len(sentences) >= 2:
            video.summary_paragraphs = [" ".join(sentences[:3])[:500]]
        elif cleaned:
            video.summary_paragraphs = [cleaned[:400]]
        else:
            video.summary_paragraphs = [f"Video từ kênh {video.channel_tag}: {video.title}."]


def summarize_videos(videos: list[YouTubeVideo], api_key: str | None = None) -> list[YouTubeVideo]:
    """Summarize YouTube videos in batches using Gemini API (shared fallback models)."""
    key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        logger.warning("GEMINI_API_KEY not set; using extractive fallback summaries for YouTube videos.")
        for v in videos:
            _fallback_summarize_video(v)
        return videos

    total = len(videos)
    for start in range(0, total, BATCH_SIZE):
        batch = videos[start : start + BATCH_SIZE]
        logger.info("Summarizing YouTube videos %d-%d of %d...", start + 1, start + len(batch), total)

        payload = []
        for idx, v in enumerate(batch):
            content_text = v.transcript[:4500] if v.transcript_source == "transcript" else v.description[:2000]
            payload.append(
                {
                    "id": idx,
                    "channel": v.channel_tag,
                    "source_type": "phụ đề video" if v.transcript_source == "transcript" else "tiêu đề & mô tả",
                    "title": v.title,
                    "content": content_text,
                }
            )

        prompt = (
            "Bạn là biên tập viên tóm tắt video YouTube chuyên sâu (tài chính, kinh doanh, triết lý sống, bất động sản).\n"
            "Hãy đọc dữ liệu từng video dưới đây và trả về một JSON array; mỗi phần tử gồm:\n"
            '- "id": số nguyên khớp với id đầu vào\n'
            '- "highlights": mảng gồm ĐÚNG 3 đến 4 ý chính súc tích, thực tế (không thêm ký hiệu bullet ở đầu dòng)\n'
            '- "summary_paragraphs": mảng gồm 1 đến 2 đoạn tóm tắt ngắn gọn, rõ ràng (không bịa số liệu ngoài nội dung cung cấp; nếu chỉ có tiêu đề & mô tả thì nêu rõ dựa trên thông tin mô tả video)\n\n'
            "Chỉ trả về JSON array hợp lệ, không thêm markdown hay giải thích.\n\n"
            f"Dữ liệu đầu vào:\n{json.dumps(payload, ensure_ascii=False)}"
        )

        results = call_gemini_json(key, prompt)
        if not results:
            for v in batch:
                _fallback_summarize_video(v)
            continue

        by_id = {int(item["id"]): item for item in results if isinstance(item, dict) and "id" in item}
        for idx, v in enumerate(batch):
            item = by_id.get(idx)
            if not item:
                _fallback_summarize_video(v)
                continue
            hl = item.get("highlights") or []
            v.highlights = [str(x).lstrip("•-–— ").strip() for x in hl if str(x).strip()][:4]
            sp = item.get("summary_paragraphs") or []
            v.summary_paragraphs = [str(x).strip() for x in sp if str(x).strip()][:2]
            if not v.highlights or not v.summary_paragraphs:
                _fallback_summarize_video(v)

        if start + BATCH_SIZE < total:
            time.sleep(1.5)

    return videos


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


def save_youtube_archive(
    videos: list[YouTubeVideo],
    data_dir: str | Path = "docs/data/youtube",
    retention_days: int = RETENTION_DAYS,
) -> tuple[Path, list[dict]]:
    """Save timestamped YouTube snapshot and update index.json (60+ day retention)."""
    now = datetime.now(VN_TZ)
    run_id = now.strftime("%Y-%m-%d_%H%M")
    filename = f"{run_id}.json"

    out_dir = Path(data_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    counts = Counter(v.channel_tag for v in videos)
    channel_stats: dict[str, int] = {}
    for tag in CHANNEL_ORDER:
        if counts.get(tag, 0) > 0:
            channel_stats[tag] = counts[tag]
    for tag, count in counts.items():
        if tag not in channel_stats:
            channel_stats[tag] = count

    items = []
    for idx, v in enumerate(videos, start=1):
        items.append(
            {
                "id": idx,
                "video_id": v.video_id,
                "channel_tag": v.channel_tag,
                "channel_handle": v.channel_handle,
                "title": v.title,
                "url": v.url,
                "thumbnail_url": v.thumbnail_url,
                "upload_date": v.upload_date,
                "duration": v.duration_str,
                "transcript_source": v.transcript_source,
                "highlights": v.highlights[:4],
                "summary_paragraphs": v.summary_paragraphs[:2],
            }
        )

    payload = {
        "id": run_id,
        "title": "YOUTUBE DIGEST",
        "subtitle": f"Tóm tắt {len(videos)} video mới từ 3 kênh theo dõi",
        "updated_at": now.strftime("%d/%m/%Y %H:%M"),
        "updated_iso": now.isoformat(),
        "total_videos": len(videos),
        "channel_stats": channel_stats,
        "videos": items,
    }

    snapshot_path = out_dir / filename
    snapshot_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Saved YouTube snapshot to %s (%d videos).", snapshot_path, len(videos))

    # Update index.json (newest first), prune only older than retention_days (>= 60 days)
    index_path = out_dir / "index.json"
    existing_index = _load_json(index_path, {"runs": []})
    runs = existing_index.get("runs", []) if isinstance(existing_index, dict) else []

    new_entry = {
        "id": run_id,
        "file": filename,
        "label": f"Đợt {now.strftime('%d/%m/%Y %H:%M')} ({len(videos)} video)",
        "updated_at": now.strftime("%d/%m/%Y %H:%M"),
        "updated_iso": now.isoformat(),
        "total_videos": len(videos),
        "channel_stats": channel_stats,
    }

    runs = [r for r in runs if r.get("id") != run_id]
    runs.append(new_entry)

    cutoff = now - timedelta(days=retention_days)
    kept_runs: list[dict] = []
    for entry in runs:
        entry_dt = _parse_entry_dt(entry)
        entry_file = entry.get("file") or f"{entry.get('id', '')}.json"
        if entry_dt is not None and entry_dt < cutoff:
            old_path = out_dir / entry_file
            if old_path.exists():
                try:
                    old_path.unlink()
                    logger.info("Pruned expired YouTube snapshot: %s", old_path.name)
                except OSError as exc:
                    logger.warning("Failed to delete expired YouTube snapshot %s: %s", old_path, exc)
            continue
        if (out_dir / entry_file).exists():
            kept_runs.append(entry)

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
    return snapshot_path, items


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Summarize new YouTube videos from 3 channels and send a Telegram notification."
    )
    parser.add_argument("--count", type=int, default=50, help="Max total new videos to summarize (default: 50).")
    parser.add_argument(
        "--per-channel",
        type=int,
        default=25,
        help="Max latest videos to inspect per channel via yt-dlp (default: 25).",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default="docs/data/youtube",
        help="Directory for YouTube snapshot archive, index.json, and state.json.",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=RETENTION_DAYS,
        help=f"Days to retain YouTube archive history (default: {RETENTION_DAYS}).",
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

    data_dir = Path(args.data_dir)
    state_path = data_dir / "state.json"
    seen_ids = load_seen_state(state_path)
    logger.info("Loaded %d previously seen video ID(s) from %s.", len(seen_ids), state_path)

    videos = fetch_new_youtube_videos(
        seen_ids=seen_ids,
        max_total=args.count,
        per_channel_scan=args.per_channel,
    )

    if not videos:
        logger.info("No new YouTube videos found since last run.")
        if not args.skip_telegram:
            send_youtube_notification(
                [],
                web_url=args.web_url,
                bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
                chat_id=os.getenv("TELEGRAM_CHAT_ID"),
            )
        return 0

    summarize_videos(videos, api_key=os.getenv("GEMINI_API_KEY"))

    snapshot_path, items = save_youtube_archive(
        videos,
        data_dir=data_dir,
        retention_days=args.retention_days,
    )

    # Persist newly summarized IDs into state.json
    new_seen = seen_ids | {v.video_id for v in videos}
    save_seen_state(new_seen, updated_iso=datetime.now(VN_TZ).isoformat(), state_path=state_path)
    logger.info("Updated %s (%d total seen IDs).", state_path, len(new_seen))

    if args.skip_telegram:
        logger.info("Skipping Telegram notification (--skip-telegram). Data ready at: %s", snapshot_path)
    else:
        send_youtube_notification(
            items,
            web_url=args.web_url,
            bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            chat_id=os.getenv("TELEGRAM_CHAT_ID"),
        )

    logger.info("Done!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
