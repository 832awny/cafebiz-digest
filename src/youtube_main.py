"""Main entrypoint for YouTube Digest using direct Gemini video reading (fileData)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .summarizer import call_gemini_object_json, call_gemini_video_json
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
RETENTION_DAYS = 60
MIN_DESCRIPTION_FALLBACK_LEN = 200
GEMINI_SLEEP_SECONDS = 5


def _build_transcript_prompt(video: YouTubeVideo) -> str:
    return (
        "Bạn là biên tập viên phân tích chuyên sâu về tài chính, kinh doanh, triết lý sống và bất động sản.\n"
        f"Hãy đọc kỹ phụ đề video dưới đây từ kênh \"{video.channel_tag}\" "
        f"(tiêu đề gốc: \"{video.title}\").\n\n"
        "YÊU CẦU BẮT BUỘC (100% TIẾNG VIỆT):\n"
        '- "title_vi": Tiêu đề tiếng Việt ngắn gọn, rõ nghĩa, đúng nội dung chính (nếu gốc tiếng Anh phải dịch chuẩn).\n'
        '- "highlights": Mảng gồm 3 đến 5 ý chính CỤ THỂ (nêu rõ số liệu, luận điểm, bài học thực tế; TUYỆT ĐỐI CẤM lặp lại tiêu đề).\n'
        '- "summary": 1 đoạn văn tóm tắt ngắn gọn (3–4 câu) thể hiện trọn vẹn nội dung cốt lõi.\n\n'
        f"Phụ đề video:\n{video.transcript[:7000]}\n\n"
        "Chỉ trả về MỘT object JSON hợp lệ, không thêm markdown hay giải thích ngoài JSON:\n"
        '{"title_vi": "...", "highlights": ["...", "...", "..."], "summary": "..."}'
    )


def _build_video_prompt(video: YouTubeVideo) -> str:
    return (
        "Bạn là biên tập viên phân tích chuyên sâu về tài chính, kinh doanh, triết lý sống và bất động sản.\n"
        f"Hãy trực tiếp xem và nghe kỹ nội dung video này từ kênh \"{video.channel_tag}\" "
        f"(tiêu đề gốc: \"{video.title}\").\n\n"
        "YÊU CẦU BẮT BUỘC (100% TIẾNG VIỆT):\n"
        '- "title_vi": Tiêu đề tiếng Việt ngắn gọn, rõ nghĩa, đúng nội dung chính của video (nếu tiêu đề gốc là tiếng Anh phải dịch chuẩn sang tiếng Việt).\n'
        '- "highlights": Mảng gồm 3 đến 5 ý chính CỤ THỂ (phải nêu rõ số liệu, luận điểm, dẫn chứng, hoặc bài học thực tế được nói trong video; TUYỆT ĐỐI CẤM viết chung chung hay lặp lại tiêu đề; không thêm dấu gạch đầu dòng ở đầu câu).\n'
        '- "summary": 1 đoạn văn tóm tắt ngắn gọn (3–4 câu) thể hiện trọn vẹn nội dung cốt lõi và thông điệp của video.\n\n'
        "Chỉ trả về MỘT object JSON hợp lệ, không thêm markdown hay giải thích ngoài JSON:\n"
        '{"title_vi": "...", "highlights": ["...", "...", "..."], "summary": "..."}'
    )


def _build_description_fallback_prompt(video: YouTubeVideo) -> str:
    return (
        "Bạn là biên tập viên phân tích chuyên sâu.\n"
        "Không đọc được video trực tiếp, hãy tóm tắt dựa trên tiêu đề và mô tả chi tiết dưới đây của video "
        f"từ kênh \"{video.channel_tag}\".\n"
        "YÊU CẦU BẮT BUỘC (100% TIẾNG VIỆT):\n"
        '- "title_vi": Tiêu đề tiếng Việt chuẩn, rõ nghĩa.\n'
        '- "highlights": 3 đến 5 gạch đầu dòng Ý CHÍNH cụ thể rút ra từ phần mô tả (không lặp lại tiêu đề, không bịa số liệu).\n'
        '- "summary": 1 đoạn văn tóm tắt ngắn gọn (3–4 câu) về nội dung chính.\n\n'
        f"Tiêu đề gốc: {video.title}\n"
        f"Mô tả video:\n{video.description[:4000]}\n\n"
        "Chỉ trả về MỘT object JSON hợp lệ."
    )


def _apply_gemini_result(video: YouTubeVideo, result: dict, source: str) -> bool:
    title_vi = str(result.get("title_vi") or "").strip()
    raw_hl = result.get("highlights") or []
    highlights = [str(x).lstrip("•-–—* ").strip() for x in raw_hl if str(x).strip()][:5]
    summary = str(result.get("summary") or "").strip()

    if len(highlights) < 2 or not summary:
        return False

    if title_vi:
        video.title = title_vi
    video.highlights = highlights
    video.summary_paragraphs = [summary]
    video.transcript_source = source
    return True


def summarize_videos(videos: list[YouTubeVideo], api_key: str | None = None) -> list[YouTubeVideo]:
    """Summarize each video safely: transcript text first, direct video URL fallback, then long description."""
    key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        logger.error("GEMINI_API_KEY is not set; cannot summarize videos with Gemini.")
        return []

    summarized: list[YouTubeVideo] = []
    total = len(videos)

    for idx, video in enumerate(videos, start=1):
        try:
            ok = False

            # 1. Prefer text transcript first (much faster & lower token/rate-limit cost)
            if video.transcript and len(video.transcript) >= 80:
                logger.info(
                    "[%d/%d] Summarizing via transcript (%d chars): %s",
                    idx, total, len(video.transcript), video.title,
                )
                tr_prompt = _build_transcript_prompt(video)
                tr_result = call_gemini_object_json(key, tr_prompt, context=video.video_id)
                if tr_result and _apply_gemini_result(video, tr_result, source="transcript"):
                    summarized.append(video)
                    ok = True
                    logger.info("[%d/%d] OK (transcript) -> %s", idx, total, video.title)

            # 2. Fall back to direct YouTube URL reading via Gemini fileData when no transcript
            if not ok:
                logger.info(
                    "[%d/%d] Summarizing via Gemini direct video: %s (%s)",
                    idx, total, video.title, video.url,
                )
                direct_prompt = _build_video_prompt(video)
                result = call_gemini_video_json(key, video.url, direct_prompt)
                if result and _apply_gemini_result(video, result, source="video"):
                    summarized.append(video)
                    ok = True
                    logger.info("[%d/%d] OK (direct video) -> %s", idx, total, video.title)

            # 3. Last resort: description fallback only when substantial (> 200 chars)
            if not ok and len(video.description.strip()) > MIN_DESCRIPTION_FALLBACK_LEN:
                logger.info(
                    "[%d/%d] Trying description fallback (%d chars)...",
                    idx, total, len(video.description.strip()),
                )
                fb_prompt = _build_description_fallback_prompt(video)
                fb_result = call_gemini_object_json(key, fb_prompt, context=video.video_id)
                if fb_result and _apply_gemini_result(video, fb_result, source="description"):
                    summarized.append(video)
                    ok = True
                    logger.info("[%d/%d] OK (description fallback) -> %s", idx, total, video.title)

            if not ok:
                logger.warning("[%d/%d] SKIPPED (no usable summary): %s", idx, total, video.video_id)
        except Exception as exc:
            logger.warning("[%d/%d] SKIPPED due to error on %s: %s", idx, total, video.video_id, exc)

        if idx < total:
            logger.info("Sleeping %ds before next video...", GEMINI_SLEEP_SECONDS)
            time.sleep(GEMINI_SLEEP_SECONDS)

    return summarized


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
                "highlights": v.highlights[:5],
                "summary_paragraphs": v.summary_paragraphs[:1],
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
        description="Summarize new YouTube videos directly via Gemini API and send a Telegram notification."
    )
    parser.add_argument("--count", type=int, default=10, help="Max total new videos to summarize (default: 10).")
    parser.add_argument(
        "--per-channel",
        type=int,
        default=4,
        help="Max new videos to pick per channel (default: 4, capped at --count 10).",
    )
    parser.add_argument(
        "--scan-per-channel",
        type=int,
        default=20,
        help="Max latest videos to inspect per channel via yt-dlp (default: 20).",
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

    candidates = fetch_new_youtube_videos(
        seen_ids=seen_ids,
        max_total=args.count,
        per_channel_limit=args.per_channel,
        scan_per_channel=args.scan_per_channel,
    )

    if not candidates:
        logger.info("No new YouTube videos found since last run.")
        if not args.skip_telegram:
            send_youtube_notification(
                [],
                web_url=args.web_url,
                bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
                chat_id=os.getenv("TELEGRAM_CHAT_ID"),
            )
        return 0

    summarized = summarize_videos(candidates, api_key=os.getenv("GEMINI_API_KEY"))
    if not summarized:
        logger.warning("No videos produced valid summaries in this run; state.json not updated.")
        return 0

    snapshot_path, items = save_youtube_archive(
        summarized,
        data_dir=data_dir,
        retention_days=args.retention_days,
    )

    # Persist only successfully summarized video IDs into state.json
    new_seen = seen_ids | {v.video_id for v in summarized}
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
