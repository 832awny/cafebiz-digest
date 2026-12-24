"""Fetch recent videos from target YouTube channels using yt-dlp (no API key, no subtitle pull)."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

YOUTUBE_CHANNELS = [
    {
        "tag": "Tài chính & Kinh doanh",
        "handle": "@TaichinhKinhdoanhTV",
        "url": "https://www.youtube.com/@TaichinhKinhdoanhTV/videos",
        "filter_mode": "none",
    },
    {
        "tag": "Thầy Trần Việt Quân",
        "handle": "@ThayTranVietQuan",
        "url": "https://www.youtube.com/@ThayTranVietQuan/videos",
        "filter_mode": "none",
    },
    {
        "tag": "CafeLand",
        "handle": "@CAFELANDVIETNAM",
        "url": "https://www.youtube.com/@CAFELANDVIETNAM/videos",
        "filter_mode": "cafeland",
    },
]

# CafeLand filtering rules:
# Exclude daily news bulletins / hot news; keep project analysis, planning, real estate laws/decrees.
CAFELAND_EXCLUDE_KEYWORDS = [
    "ban tin",
    "tin nong",
    "thoi su",
    "diem tin",
    "tin tuc 24h",
    "tin sang",
    "tin trua",
    "tin chieu",
    "tin toi",
    "tin nhanh",
    "chao buoi sang",
    "tin bds hom nay",
    "tin bat dong san hom nay",
    "toan canh 24h",
    "tin moi nhat",
    "nhat ky",
    "cafeland news",
    "ban tin nha dat",
    "ban tin thi truong",
]

CAFELAND_INCLUDE_KEYWORDS = [
    "quy hoach",
    "du an",
    "luat",
    "nghi dinh",
    "thong tu",
    "bang gia dat",
    "phap ly",
    "so do",
    "so hong",
    "giai phong mat bang",
    "den bu",
    "tai dinh cu",
    "cao toc",
    "vanh dai",
    "metro",
    "san bay",
    "cau ",
    "ha tang",
    "phan tich",
    "goc nhin",
    "dat nen",
    "chung cu",
    "nha o xa hoi",
    "khu do thi",
    "tien do",
    "chinh sach",
    "dat dai",
    "sua doi",
    "bat dong san",
    "nha dat",
    "dau tu",
    "gia nha",
    "thi truong bds",
]


@dataclass
class YouTubeVideo:
    video_id: str
    channel_tag: str
    channel_handle: str
    title: str
    url: str
    thumbnail_url: str = ""
    description: str = ""
    upload_date: str = ""
    duration_str: str = ""
    duration_seconds: int = 0
    transcript: str = ""
    transcript_source: str = "video"  # "transcript" | "video" | "description"
    highlights: list[str] = field(default_factory=list)
    summary_paragraphs: list[str] = field(default_factory=list)


def _strip_accents(text: str) -> str:
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def _should_keep_cafeland(title: str, description: str = "") -> bool:
    """Keep only project analysis, planning, and real estate law/decree videos from CafeLand."""
    title_norm = _strip_accents(title)
    combined_norm = _strip_accents(f"{title} {description[:500]}")

    for kw in CAFELAND_EXCLUDE_KEYWORDS:
        if kw in title_norm:
            return False

    return any(kw in combined_norm for kw in CAFELAND_INCLUDE_KEYWORDS)


def _format_duration(seconds: Optional[float | int]) -> str:
    if not seconds:
        return ""
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _format_upload_date(raw: str) -> str:
    raw = (raw or "").strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[6:8]}/{raw[4:6]}/{raw[0:4]}"
    return raw


def _pick_thumbnail(entry: dict, video_id: str) -> str:
    thumbs = entry.get("thumbnails") or []
    if thumbs and isinstance(thumbs, list):
        best = thumbs[-1].get("url")
        if best:
            return best
    if entry.get("thumbnail"):
        return str(entry["thumbnail"])
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def load_seen_state(state_path: str | Path = "docs/data/youtube/state.json") -> set[str]:
    path = Path(state_path)
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ids = data.get("seen_video_ids", []) if isinstance(data, dict) else []
        return {str(x) for x in ids if x}
    except Exception as exc:
        logger.warning("Failed to load state.json (%s); treating as empty.", exc)
        return set()


def save_seen_state(
    seen_ids: set[str],
    updated_iso: str,
    state_path: str | Path = "docs/data/youtube/state.json",
) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(seen_ids)[-5000:]
    payload = {
        "updated_iso": updated_iso,
        "total_seen": len(ordered),
        "seen_video_ids": ordered,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _run_ytdlp_flat_playlist(channel_url: str, max_items: int = 20) -> list[dict]:
    """Use yt-dlp --flat-playlist with Vietnamese language hint to list latest video metadata."""
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--extractor-args",
        "youtube:lang=vi",
        "--playlist-end",
        str(max_items),
        channel_url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    except FileNotFoundError:
        logger.error("yt-dlp module not found. Please install yt-dlp.")
        return []
    except Exception as exc:
        logger.warning("yt-dlp failed for %s: %s", channel_url, exc)
        return []

    if proc.returncode != 0 and not proc.stdout.strip():
        logger.warning("yt-dlp returned %d for %s: %s", proc.returncode, channel_url, proc.stderr.strip()[:300])
        return []

    entries: list[dict] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def _fetch_transcript_text(video_id: str, max_chars: int = 8000) -> str:
    """Try fetching Vietnamese (or English) text transcript first; return empty string on any error."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return ""

    try:
        if hasattr(YouTubeTranscriptApi, "fetch"):
            api = YouTubeTranscriptApi()
            fetched = api.fetch(video_id, languages=["vi", "vi-VN", "en"])
            parts = [
                getattr(snippet, "text", "") if not isinstance(snippet, dict) else snippet.get("text", "")
                for snippet in fetched
            ]
        else:
            fetched = YouTubeTranscriptApi.get_transcript(video_id, languages=["vi", "vi-VN", "en"])
            parts = [snippet.get("text", "") for snippet in fetched]

        text = " ".join(p.replace("\n", " ").strip() for p in parts if p)
        text = " ".join(text.split())
        return text[:max_chars]
    except Exception as exc:
        logger.debug("No transcript for %s (%s); will fall back to direct video.", video_id, exc)
        return ""


def fetch_new_youtube_videos(
    seen_ids: set[str],
    max_total: int = 10,
    per_channel_limit: int = 4,
    scan_per_channel: int = 20,
) -> list[YouTubeVideo]:
    """Scan all 3 YouTube channels evenly and return up to max_total unseen videos."""
    collected: list[YouTubeVideo] = []
    session_seen = set(seen_ids)

    for ch in YOUTUBE_CHANNELS:
        if len(collected) >= max_total:
            break

        tag = ch["tag"]
        handle = ch["handle"]
        url = ch["url"]
        filter_mode = ch["filter_mode"]

        remaining_total = max_total - len(collected)
        channel_cap = min(per_channel_limit, remaining_total)

        logger.info("Scanning YouTube channel: %s (%s) [cap=%d]...", tag, handle, channel_cap)
        entries = _run_ytdlp_flat_playlist(url, max_items=scan_per_channel)
        logger.info("Found %d raw entries for %s.", len(entries), tag)

        ch_added = 0
        for entry in entries:
            if ch_added >= channel_cap:
                break

            vid = str(entry.get("id") or "").strip()
            title = str(entry.get("title") or "").strip()
            if not vid or not title:
                continue

            # Stop scanning older items on this channel once we hit a previously summarized video
            if vid in seen_ids:
                logger.info("Reached already-summarized video %s on %s; stopping scan for this channel.", vid, tag)
                break
            if vid in session_seen:
                continue

            desc = str(entry.get("description") or "").strip()
            if filter_mode == "cafeland" and not _should_keep_cafeland(title, desc):
                logger.info("Filtered out (CafeLand daily news/non-analysis): %s", title)
                continue

            video_url = f"https://www.youtube.com/watch?v={vid}"
            dur_sec = int(entry.get("duration") or 0)
            transcript = _fetch_transcript_text(vid)
            src = "transcript" if len(transcript) >= 80 else "video"

            collected.append(
                YouTubeVideo(
                    video_id=vid,
                    channel_tag=tag,
                    channel_handle=handle,
                    title=title,
                    url=video_url,
                    thumbnail_url=_pick_thumbnail(entry, vid),
                    description=desc,
                    upload_date=_format_upload_date(str(entry.get("upload_date") or "")),
                    duration_str=_format_duration(dur_sec),
                    duration_seconds=dur_sec,
                    transcript=transcript,
                    transcript_source=src,
                )
            )
            session_seen.add(vid)
            ch_added += 1

        logger.info("Selected %d new video(s) from %s.", ch_added, tag)

    logger.info("Total new YouTube videos selected: %d", len(collected))
    return collected
