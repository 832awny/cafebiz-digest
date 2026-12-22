"""Scraper and filter for latest articles from cafebiz.vn."""

from __future__ import annotations

import html
import io
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
}

# Ordered by priority. home.rss is newest across all categories; category feeds
# ensure we always reach 50 clean articles even after filtering out unwanted topics.
RSS_FEEDS = [
    ("https://cafebiz.vn/rss/home.rss", None),
    ("https://cafebiz.vn/rss/cau-chuyen-kinh-doanh.rss", "KINH DOANH"),
    ("https://cafebiz.vn/rss/vi-mo.rss", "VĨ MÔ"),
    ("https://cafebiz.vn/rss/cong-nghe.rss", "CÔNG NGHỆ"),
    ("https://cafebiz.vn/rss/song.rss", "SỐNG"),
]

# Keywords to exclude (matched case-insensitively on title, sapo, and category)
EXCLUDED_CATEGORY_KEYWORDS = [
    "thoi su",
    "thoi tiet",
    "showbiz",
    "giai tri",
    "sao",
    "hau truong",
    "phap luat",
    "hinh su",
    "an ninh",
    "giao thong",
    "tai nan",
    "doi song showbiz",
]

EXCLUDED_TEXT_KEYWORDS = [
    # Thời tiết / thiên tai
    "du bao thoi tiet",
    "khong khi lanh",
    "ap thap nhiet doi",
    "bao so ",
    "sieu bao",
    "mua lon",
    "ngap lut",
    "lu quet",
    "sat lo dat",
    "nang nong gay gat",
    "ret dam",
    "ret hai",
    "nhiet do giam sau",
    "gio mua dong bac",
    "lu lut",
    # Showbiz / Drama
    "showbiz",
    "drama",
    "scandal",
    "boc phot",
    "to cao nhau",
    "ly hon",
    "chia tay ban trai",
    "chia tay ban gai",
    "lo anh nong",
    "hoa hau",
    "a hau",
    "ca si",
    "dien vien",
    "nghe si",
    "tiktoker",
    "hotgirl",
    "hot girl",
    "kol bi tay chay",
    "phat ngon gay soc",
    "danh ghen",
    "tieu tam",
    "ngoai tinh",
    "tin don tinh ai",
    "chuyen tinh cam",
    "dam cuoi khung",
    "khoe nhan kim cuong",
    "v-biz",
    "vbiz",
    "c-biz",
    "cbiz",
    "k-biz",
    "kbiz",
    "sao viet",
    "sao han",
    "sao hoa ngu",
    "phan cam",
    "cu dan mang day song",
    "cong dong mang xon xao",
    # Thời sự / vụ án thuần túy
    "khoi to vu an",
    "bat tam giam",
    "giet nguoi",
    "tai nan giao thong",
    "chay lon tai",
    "hoa hoan",
    "vu an mang",
    "truy na",
    "duong day ca do",
    "lua dao chiem doat tai san",
    "xet xu so tham",
    "tuyen an tu",
    "van dong bau cu",
]


@dataclass
class Article:
    url: str
    title: str
    category: str  # Normalized: KINH DOANH | VĨ MÔ | CÔNG NGHỆ | SỐNG
    published_at: Optional[datetime] = None
    published_str: str = ""
    sapo: str = ""
    body: str = ""
    image_url: str = ""
    image_caption: str = ""
    image_bytes: Optional[bytes] = None
    highlights: list[str] = field(default_factory=list)
    summary_paragraphs: list[str] = field(default_factory=list)


def _strip_accents(text: str) -> str:
    """Normalize Vietnamese text to lowercase ASCII for reliable keyword filtering."""
    text = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def _normalize_category(raw_cat: str, fallback: Optional[str] = None) -> str:
    norm = _strip_accents(raw_cat or "")
    if any(k in norm for k in ("cong nghe", "ai ", "tech", "so hoa", "khoa hoc", "vien thong", "phan mem")):
        return "CÔNG NGHỆ"
    if any(k in norm for k in ("vi mo", "tai chinh", "ngan hang", "chung khoan", "tien te", "bat dong san", "chinh sach", "kinh te")):
        return "VĨ MÔ"
    if any(k in norm for k in ("song", "phong cach", "suc khoe", "du lich", "am thuc", "van hoa", "giao duc", "xa hoi", "tieu dung")):
        return "SỐNG"
    if any(k in norm for k in ("kinh doanh", "doanh nghiep", "nhan vat", "khoi nghiep", "thuong truong", "quan tri", "thi truong", "ceo")):
        return "KINH DOANH"
    if fallback:
        return fallback
    return "KINH DOANH"


def _is_excluded(title: str, sapo: str, raw_category: str = "") -> bool:
    cat_norm = _strip_accents(raw_category)
    for kw in EXCLUDED_CATEGORY_KEYWORDS:
        if kw in cat_norm:
            return True

    combined = _strip_accents(f"{title} {sapo}")
    for kw in EXCLUDED_TEXT_KEYWORDS:
        if kw in combined:
            return True
    return False


def _parse_pubdate(pub_str: str) -> Optional[datetime]:
    if not pub_str:
        return None
    cleaned = pub_str.strip()
    # Fix short timezone offset like "+07" -> "+0700"
    cleaned = re.sub(r"\s([+-]\d{2})$", r" \g<1>00", cleaned)
    try:
        dt = parsedate_to_datetime(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=VN_TZ)
        return dt.astimezone(VN_TZ)
    except Exception:
        return None


def _clean_text(text: str) -> str:
    text = html.unescape(text or "")
    return re.sub(r"\s+", " ", text).strip()


def _extract_img_from_rss_desc(desc_html: str) -> tuple[str, str]:
    """Extract fallback image URL and clean sapo text from RSS description HTML."""
    soup = BeautifulSoup(desc_html or "", "html.parser")
    img = soup.find("img")
    img_url = img.get("src", "").strip() if img else ""
    text = _clean_text(soup.get_text(" "))
    return img_url, text


def fetch_rss_candidates(session: requests.Session) -> list[dict]:
    """Fetch candidate article metadata from CafeBiz RSS feeds, deduplicated and sorted newest-first."""
    seen_urls: set[str] = set()
    candidates: list[dict] = []

    for feed_url, default_cat in RSS_FEEDS:
        try:
            resp = session.get(feed_url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except Exception as exc:
            logger.warning("Failed to fetch RSS %s: %s", feed_url, exc)
            continue

        for item in root.findall("./channel/item"):
            link = (item.findtext("link") or "").strip()
            if not link or link in seen_urls:
                continue
            parsed = urlparse(link)
            if "cafebiz.vn" not in parsed.netloc:
                continue

            title = _clean_text(item.findtext("title") or "")
            raw_desc = item.findtext("description") or ""
            img_url, sapo = _extract_img_from_rss_desc(raw_desc)
            pub_dt = _parse_pubdate(item.findtext("pubDate") or "")

            if not title:
                continue
            if _is_excluded(title, sapo, default_cat or ""):
                logger.info("Filtered out (RSS): %s", title)
                continue

            seen_urls.add(link)
            candidates.append(
                {
                    "url": link,
                    "title": title,
                    "sapo": sapo,
                    "rss_image": img_url,
                    "default_category": default_cat,
                    "published_at": pub_dt,
                }
            )

    candidates.sort(
        key=lambda c: c["published_at"] or datetime(1970, 1, 1, tzinfo=VN_TZ),
        reverse=True,
    )
    logger.info("Collected %d filtered RSS candidates.", len(candidates))
    return candidates


def _download_image(session: requests.Session, url: str) -> Optional[bytes]:
    """Download an image and convert it to clean RGB JPEG/PNG bytes for python-docx."""
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        resp = session.get(url, headers={**HEADERS, "Referer": "https://cafebiz.vn/"}, timeout=15)
        resp.raise_for_status()
        content = resp.content
        if len(content) < 2048:
            return None
        with Image.open(io.BytesIO(content)) as img:
            img = img.convert("RGB")
            # Resize overly large images to keep the .docx file compact for Telegram (<50MB)
            max_w = 1000
            if img.width > max_w:
                ratio = max_w / img.width
                img = img.resize((max_w, int(img.height * ratio)), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=82, optimize=True)
            return buf.getvalue()
    except Exception as exc:
        logger.debug("Could not download image %s: %s", url, exc)
        return None


def scrape_article_detail(session: requests.Session, candidate: dict) -> Optional[Article]:
    """Fetch full article HTML and extract category, sapo, image + caption, and body text."""
    url = candidate["url"]
    try:
        resp = session.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception as exc:
        logger.warning("Failed to fetch article %s: %s", url, exc)
        return None

    # Raw category from page breadcrumb
    raw_cat = ""
    cat_el = soup.select_one(".timeandcatdetail .cat, .cat, meta[property='article:section']")
    if cat_el:
        raw_cat = cat_el.get("content", "") if cat_el.name == "meta" else _clean_text(cat_el.get_text(" "))

    # Sapo
    sapo_el = soup.select_one(".sapo")
    sapo = _clean_text(sapo_el.get_text(" ")) if sapo_el else candidate["sapo"]
    # Remove trailing boilerplate like "(CafeBiz) - "
    sapo = re.sub(r"^\(?\s*CafeBiz\s*\)?\s*[-–—]\s*", "", sapo, flags=re.IGNORECASE).strip()

    if _is_excluded(candidate["title"], sapo, raw_cat):
        logger.info("Filtered out (detail): [%s] %s", raw_cat, candidate["title"])
        return None

    category = _normalize_category(raw_cat, fallback=candidate.get("default_category"))

    # Published timestamp
    pub_dt = candidate.get("published_at")
    if pub_dt is None:
        meta_time = soup.select_one("meta[property='article:published_time']")
        if meta_time and meta_time.get("content"):
            try:
                pub_dt = datetime.fromisoformat(meta_time["content"].replace("Z", "+00:00")).astimezone(VN_TZ)
            except Exception:
                pass
    pub_str = pub_dt.strftime("%d/%m/%Y %H:%M") if pub_dt else datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M")

    # Body text
    content_el = soup.select_one(".detail-content")
    body_paragraphs: list[str] = []
    img_url = ""
    img_caption = ""

    if content_el:
        # Grab first meaningful photo & caption inside content
        for fig in content_el.select("div.VCSortableInPreviewMode, figure"):
            img_tag = fig.find("img")
            if img_tag:
                src = (img_tag.get("data-original") or img_tag.get("src") or "").strip()
                if src.startswith("http") and "avatar" not in src.lower():
                    img_url = src
                    cap_el = fig.select_one(".PhotoCMS_Caption, figcaption")
                    if cap_el:
                        img_caption = _clean_text(cap_el.get_text(" "))
                    break

        for p in content_el.find_all("p"):
            # Skip captions inside photo containers
            if p.find_parent(class_="PhotoCMS_Caption"):
                continue
            txt = _clean_text(p.get_text(" "))
            if len(txt) >= 35:
                body_paragraphs.append(txt)

    if not img_url:
        og_img = soup.select_one("meta[property='og:image']")
        if og_img and og_img.get("content"):
            img_url = og_img["content"].strip()
    if not img_url:
        img_url = candidate.get("rss_image", "")

    if not img_caption and img_url:
        img_caption = f"Ảnh minh họa: {candidate['title']}"

    # Download image bytes
    image_bytes = _download_image(session, img_url)

    body = "\n\n".join(body_paragraphs[:18])
    if not body and sapo:
        body = sapo

    return Article(
        url=url,
        title=candidate["title"],
        category=category,
        published_at=pub_dt,
        published_str=pub_str,
        sapo=sapo,
        body=body,
        image_url=img_url,
        image_caption=img_caption,
        image_bytes=image_bytes,
    )


def fetch_latest_articles(target_count: int = 50) -> list[Article]:
    """Return up to target_count latest clean articles from cafebiz.vn."""
    session = requests.Session()
    candidates = fetch_rss_candidates(session)

    articles: list[Article] = []
    for cand in candidates:
        if len(articles) >= target_count:
            break
        art = scrape_article_detail(session, cand)
        if art is None:
            continue
        if len(art.body) < 80:
            logger.debug("Skipping too-short article: %s", art.title)
            continue
        articles.append(art)
        if len(articles) % 10 == 0 or len(articles) == target_count:
            logger.info("Scraped %d/%d articles...", len(articles), target_count)

    logger.info("Final scraped article count: %d", len(articles))
    return articles
