"""Gemini API summarizer producing highlights and executive body paragraphs."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Optional

import requests

from .scraper import Article

logger = logging.getLogger(__name__)

GEMINI_MODELS = [
    "gemini-flash-latest",
]

BATCH_SIZE = 5
RATE_LIMIT_WAIT_SECONDS = 60
RETRY_503_WAIT_SECONDS = 20
MAX_RETRIES = 2

_discovered_models_cache: Optional[list[str]] = None


def _get_candidate_models(api_key: str) -> list[str]:
    """Start with gemini-flash-latest; lazily append live generateContent Flash models if needed."""
    global _discovered_models_cache
    if _discovered_models_cache is not None:
        return _discovered_models_cache

    models = list(GEMINI_MODELS)
    try:
        resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=20,
        )
        if resp.ok:
            data = resp.json()
            extra: list[str] = []
            for m in data.get("models", []):
                methods = m.get("supportedGenerationMethods") or []
                name = str(m.get("name") or "").replace("models/", "")
                if "generateContent" not in methods or not name:
                    continue
                if "flash" in name.lower() and not any(bad in name.lower() for bad in ("image", "tts", "audio", "embedding", "lite-preview-old")):
                    if name not in models and name not in extra:
                        extra.append(name)
            models.extend(extra[:4])
            logger.info("Candidate Gemini models: %s", models)
    except Exception as exc:
        logger.debug("Could not fetch Gemini model list: %s", exc)

    _discovered_models_cache = models
    return models


def _call_gemini(api_key: str, prompt: str, model: str, parts: Optional[list[dict]] = None, timeout: int = 90) -> Optional[str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    content_parts = parts if parts is not None else [{"text": prompt}]
    payload = {
        "contents": [{"parts": content_parts}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
    except requests.exceptions.Timeout as exc:
        raise RuntimeError("TIMEOUT") from exc
    if resp.status_code == 404:
        raise RuntimeError(f"MODEL_NOT_FOUND:{model}")
    if resp.status_code == 429:
        raise RuntimeError("RATE_LIMITED")
    if resp.status_code == 503:
        raise RuntimeError("SERVICE_UNAVAILABLE")
    resp.raise_for_status()
    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        return None
    out_parts = candidates[0].get("content", {}).get("parts", [])
    if not out_parts:
        return None
    return out_parts[0].get("text")


def _extract_json_object(raw_text: str) -> dict:
    raw_text = (raw_text or "").strip()
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
            return parsed[0]
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", raw_text, flags=re.DOTALL)
    if match:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Could not parse JSON object from Gemini response")


def call_gemini_video_json(api_key: str, video_url: str, prompt: str) -> Optional[dict]:
    """Pass a public YouTube URL directly to Gemini via fileData (video/mp4) and return parsed JSON."""
    parts = [
        {
            "fileData": {
                "fileUri": video_url,
                "mimeType": "video/mp4",
            }
        },
        {"text": prompt},
    ]
    last_err: Optional[Exception] = None
    for model in _get_candidate_models(api_key):
        for attempt in range(MAX_RETRIES + 1):
            try:
                raw = _call_gemini(api_key, prompt, model, parts=parts, timeout=180)
                return _extract_json_object(raw or "")
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if "MODEL_NOT_FOUND:" in msg:
                    logger.warning("Gemini model '%s' returned 404; trying next fallback model.", model)
                    break
                if "RATE_LIMITED" in msg and attempt < MAX_RETRIES:
                    logger.warning(
                        "Gemini (%s) rate-limited (429) on %s; waiting %ds before retry %d/%d...",
                        model, video_url, RATE_LIMIT_WAIT_SECONDS, attempt + 1, MAX_RETRIES,
                    )
                    time.sleep(RATE_LIMIT_WAIT_SECONDS)
                    continue
                if ("SERVICE_UNAVAILABLE" in msg or "TIMEOUT" in msg) and attempt < MAX_RETRIES:
                    logger.warning(
                        "Gemini (%s) transient error (%s) on %s; waiting %ds before retry %d/%d...",
                        model, msg, video_url, RETRY_503_WAIT_SECONDS, attempt + 1, MAX_RETRIES,
                    )
                    time.sleep(RETRY_503_WAIT_SECONDS)
                    continue
                logger.warning("Gemini (%s) direct video call failed for %s: %s", model, video_url, exc)
                break

    logger.error("Direct Gemini video summarization failed for %s (%s).", video_url, last_err)
    return None


def call_gemini_object_json(api_key: str, prompt: str) -> Optional[dict]:
    """Text-only Gemini JSON object caller with model fallback (404 fail-fast, 503/timeout & 429 retry)."""
    last_err: Optional[Exception] = None
    for model in _get_candidate_models(api_key):
        for attempt in range(MAX_RETRIES + 1):
            try:
                raw = _call_gemini(api_key, prompt, model, timeout=90)
                return _extract_json_object(raw or "")
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if "MODEL_NOT_FOUND:" in msg:
                    logger.warning("Gemini model '%s' returned 404; trying next fallback model.", model)
                    break
                if "RATE_LIMITED" in msg and attempt < MAX_RETRIES:
                    logger.warning(
                        "Gemini (%s) rate-limited (429); waiting %ds before retry %d/%d...",
                        model, RATE_LIMIT_WAIT_SECONDS, attempt + 1, MAX_RETRIES,
                    )
                    time.sleep(RATE_LIMIT_WAIT_SECONDS)
                    continue
                if ("SERVICE_UNAVAILABLE" in msg or "TIMEOUT" in msg) and attempt < MAX_RETRIES:
                    logger.warning(
                        "Gemini (%s) transient error (%s); waiting %ds before retry %d/%d...",
                        model, msg, RETRY_503_WAIT_SECONDS, attempt + 1, MAX_RETRIES,
                    )
                    time.sleep(RETRY_503_WAIT_SECONDS)
                    continue
                logger.warning("Gemini (%s) text call failed: %s", model, exc)
                break

    logger.error("Text Gemini object call failed (%s).", last_err)
    return None


def _extract_json_array(raw_text: str) -> list[dict]:
    raw_text = (raw_text or "").strip()
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict) and "items" in parsed and isinstance(parsed["items"], list):
            return parsed["items"]
    except json.JSONDecodeError:
        pass
    match = re.search(r"\[.*\]", raw_text, flags=re.DOTALL)
    if match:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, list):
            return parsed
    raise ValueError("Could not parse JSON array from Gemini response")


def _fallback_summarize(article: Article) -> None:
    """Clean extractive fallback if Gemini fails or rate-limits on a batch."""
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", article.body.replace("\n", " "))
        if len(s.strip()) >= 35
    ]
    if not article.highlights:
        picks = sentences[:3] if sentences else ([article.sapo] if article.sapo else [article.title])
        article.highlights = [p[:220].rstrip(" ,;") + ("..." if len(p) > 220 else "") for p in picks]

    if not article.summary_paragraphs:
        if len(sentences) >= 4:
            p1 = " ".join(sentences[:2])
            p2 = " ".join(sentences[2:4])
            article.summary_paragraphs = [p1, p2]
        elif sentences:
            article.summary_paragraphs = [" ".join(sentences[:3])]
        else:
            article.summary_paragraphs = [article.sapo or article.title]


def call_gemini_json(api_key: str, prompt: str) -> Optional[list[dict]]:
    """Shared Gemini JSON caller with model fallback (404 fail-fast, 503/timeout & 429 retry)."""
    last_err: Optional[Exception] = None
    for model in _get_candidate_models(api_key):
        for attempt in range(MAX_RETRIES + 1):
            try:
                raw = _call_gemini(api_key, prompt, model)
                return _extract_json_array(raw or "")
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if "MODEL_NOT_FOUND:" in msg:
                    logger.warning("Gemini model '%s' returned 404; trying next fallback model.", model)
                    break
                if "RATE_LIMITED" in msg and attempt < MAX_RETRIES:
                    logger.warning(
                        "Gemini (%s) rate-limited (429); waiting %ds before retry %d/%d...",
                        model, RATE_LIMIT_WAIT_SECONDS, attempt + 1, MAX_RETRIES,
                    )
                    time.sleep(RATE_LIMIT_WAIT_SECONDS)
                    continue
                if ("SERVICE_UNAVAILABLE" in msg or "TIMEOUT" in msg) and attempt < MAX_RETRIES:
                    logger.warning(
                        "Gemini (%s) transient error (%s); waiting %ds before retry %d/%d...",
                        model, msg, RETRY_503_WAIT_SECONDS, attempt + 1, MAX_RETRIES,
                    )
                    time.sleep(RETRY_503_WAIT_SECONDS)
                    continue
                logger.warning("Gemini (%s) call failed: %s", model, exc)
                break

    logger.error("All Gemini attempts failed (%s).", last_err)
    return None


def _summarize_batch(api_key: str, batch: list[Article]) -> None:
    articles_payload = []
    for idx, art in enumerate(batch):
        articles_payload.append(
            {
                "id": idx,
                "category": art.category,
                "title": art.title,
                "sapo": art.sapo,
                "content": art.body[:3200],
            }
        )

    prompt = (
        "Bạn là biên tập viên cao cấp của bản tin CAFEBIZ DIGEST.\n"
        "Hãy đọc danh sách các bài báo dưới đây và với MỖI bài, trả về một object JSON gồm:\n"
        '- "id": số nguyên khớp với id đầu vào\n'
        '- "highlights": mảng gồm ĐÚNG 3 đến 4 điểm nổi bật ngắn gọn, giàu số liệu/thông tin chính (mỗi ý 1 câu súc tích, không bắt đầu bằng dấu gạch đầu dòng hay ký hiệu bullet)\n'
        '- "summary_paragraphs": mảng gồm ĐÚNG 2 đoạn văn tóm tắt mạch lạc, khách quan, giàu thông tin (mỗi đoạn khoảng 2–4 câu, không lặp nguyên văn sapo)\n'
        '- "sapo": 1 câu sapo ngắn gọn, sắc sảo (nếu sapo gốc đã hay thì giữ nguyên hoặc tinh chỉnh nhẹ)\n'
        '- "category": chọn ĐÚNG 1 trong 4 nhãn: "KINH DOANH", "VĨ MÔ", "CÔNG NGHỆ", "SỐNG"\n\n'
        "Chỉ trả về JSON array hợp lệ, không thêm markdown hay giải thích.\n\n"
        f"Dữ liệu đầu vào:\n{json.dumps(articles_payload, ensure_ascii=False)}"
    )

    results = call_gemini_json(api_key, prompt)
    if not results:
        logger.warning("Using extractive fallback for CafeBiz batch.")
        for art in batch:
            _fallback_summarize(art)
        return

    by_id = {int(item["id"]): item for item in results if isinstance(item, dict) and "id" in item}
    for idx, art in enumerate(batch):
        item = by_id.get(idx)
        if not item:
            _fallback_summarize(art)
            continue
        hl = item.get("highlights") or []
        art.highlights = [str(x).lstrip("•-–— ").strip() for x in hl if str(x).strip()][:4]
        sp = item.get("summary_paragraphs") or []
        art.summary_paragraphs = [str(x).strip() for x in sp if str(x).strip()][:2]
        if item.get("sapo") and str(item["sapo"]).strip():
            art.sapo = str(item["sapo"]).strip()
        if item.get("category") in {"KINH DOANH", "VĨ MÔ", "CÔNG NGHỆ", "SỐNG"}:
            art.category = item["category"]
        if not art.highlights or not art.summary_paragraphs:
            _fallback_summarize(art)


def summarize_articles(articles: list[Article], api_key: Optional[str] = None) -> list[Article]:
    """Summarize all articles in batches using Gemini API."""
    key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        logger.warning("GEMINI_API_KEY not set; using extractive fallback summaries.")
        for art in articles:
            _fallback_summarize(art)
        return articles

    total = len(articles)
    for start in range(0, total, BATCH_SIZE):
        batch = articles[start : start + BATCH_SIZE]
        logger.info("Summarizing articles %d-%d of %d...", start + 1, start + len(batch), total)
        _summarize_batch(key, batch)
        if start + BATCH_SIZE < total:
            time.sleep(1.5)

    return articles
