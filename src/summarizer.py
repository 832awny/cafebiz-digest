"""Gemini API summarizer producing highlights and executive body paragraphs."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Callable, Optional, TypeVar

import requests

from .scraper import Article

logger = logging.getLogger(__name__)

# Priority order: gemini-3-flash-preview first (deprecated 2.5 models removed).
GEMINI_MODELS = [
    "gemini-3-flash-preview",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
]

BATCH_SIZE = 5
ALL_RATE_LIMITED_WAIT_SECONDS = 60

# Session-scoped model circuit breakers so dead/rate-limited models are skipped immediately.
dead_models: set[str] = set()
rate_limited_models: set[str] = set()

T = TypeVar("T")


def _get_candidate_models(api_key: str) -> list[str]:
    """Return configured models in priority order, excluding dead/rate-limited ones."""
    return [m for m in GEMINI_MODELS if m not in dead_models and m not in rate_limited_models]


def _call_gemini(
    api_key: str,
    prompt: str,
    model: str,
    parts: Optional[list[dict]] = None,
    timeout: int = 60,
) -> Optional[str]:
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
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"NETWORK_ERROR:{exc}") from exc

    if resp.status_code == 404:
        raise RuntimeError(f"MODEL_NOT_FOUND:{model}")
    if resp.status_code == 429:
        raise RuntimeError("RATE_LIMITED")
    if resp.status_code == 403:
        raise RuntimeError("FORBIDDEN")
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


def _run_with_model_circuit_breaker(
    api_key: str,
    prompt: str,
    parser: Callable[[str], T],
    parts: Optional[list[dict]] = None,
    timeout: int = 60,
    context: str = "",
) -> Optional[T]:
    """Try active models without retrying a 404/429 model. Wait 60s ONLY if every live model hit 429."""
    last_err: Optional[Exception] = None
    waited_all_429 = False

    while True:
        available = _get_candidate_models(api_key)
        if not available:
            alive = [m for m in GEMINI_MODELS if m not in dead_models]
            if alive and all(m in rate_limited_models for m in alive) and not waited_all_429:
                logger.warning(
                    "All %d live Gemini model(s) hit 429%s; waiting %ds once before retrying...",
                    len(alive),
                    f" ({context})" if context else "",
                    ALL_RATE_LIMITED_WAIT_SECONDS,
                )
                time.sleep(ALL_RATE_LIMITED_WAIT_SECONDS)
                rate_limited_models.clear()
                waited_all_429 = True
                continue
            logger.error("No usable Gemini models remaining (%s).", last_err or "all dead/rate-limited")
            return None

        for model in available:
            try:
                raw = _call_gemini(api_key, prompt, model, parts=parts, timeout=timeout)
                return parser(raw or "")
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if "MODEL_NOT_FOUND:" in msg:
                    dead_models.add(model)
                    logger.warning(
                        "Gemini model '%s' returned 404; added to dead_models for this run.",
                        model,
                    )
                    continue
                if "RATE_LIMITED" in msg:
                    rate_limited_models.add(model)
                    logger.warning(
                        "Gemini model '%s' returned 429; added to rate_limited_models for this run.",
                        model,
                    )
                    continue
                if "FORBIDDEN" in msg:
                    logger.warning(
                        "Gemini (%s) returned 403 Forbidden%s; skipping item.",
                        model,
                        f" ({context})" if context else "",
                    )
                    return None
                logger.warning(
                    "Gemini (%s) failed (%s)%s; trying next model.",
                    model,
                    msg,
                    f" [{context}]" if context else "",
                )
                continue

        # Re-check loop only to trigger the single 60s wait when every live model hit 429.
        remaining = _get_candidate_models(api_key)
        if remaining:
            break

    logger.error("All Gemini attempts failed%s (%s).", f" ({context})" if context else "", last_err)
    return None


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
    return _run_with_model_circuit_breaker(
        api_key=api_key,
        prompt=prompt,
        parser=_extract_json_object,
        parts=parts,
        timeout=120,
        context=video_url,
    )


def call_gemini_object_json(api_key: str, prompt: str, context: str = "") -> Optional[dict]:
    """Text-only Gemini JSON object caller using the session circuit breaker."""
    return _run_with_model_circuit_breaker(
        api_key=api_key,
        prompt=prompt,
        parser=_extract_json_object,
        timeout=60,
        context=context,
    )


def call_gemini_json(api_key: str, prompt: str) -> Optional[list[dict]]:
    """Shared Gemini JSON array caller using the session circuit breaker."""
    return _run_with_model_circuit_breaker(
        api_key=api_key,
        prompt=prompt,
        parser=_extract_json_array,
        timeout=60,
    )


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
