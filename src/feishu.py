from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Mapping

from src.http_client import http_post_json

logger = logging.getLogger(__name__)

# Feishu interactive card payload limit is ~30KB; keep markdown chunks well below it.
DEFAULT_MAX_CHUNK_BYTES = 18000


@dataclass
class FeishuTarget:
    name: str
    webhook_url: str
    secret: str = ""
    keyword: str = ""


def mask_webhook_url(url: str) -> str:
    clean = (url or "").strip()
    if len(clean) <= 16:
        return "***"
    return f"{clean[:32]}...{clean[-6:]}"


def _split_url_list(raw: str) -> list[str]:
    return [u.strip() for u in re.split(r"[,;\n\r]+", raw or "") if u.strip()]


def resolve_feishu_targets(env: Mapping[str, str] | None = None) -> list[FeishuTarget]:
    """Collect all configured Feishu bot webhook targets from environment variables.

    Supported formats (can be combined; duplicate URLs are automatically deduplicated):
    1. Primary + numbered slots:
       - FEISHU_WEBHOOK_URL (+ FEISHU_WEBHOOK_SECRET, FEISHU_KEYWORD)
       - FEISHU_WEBHOOK_URL_2 (+ FEISHU_WEBHOOK_SECRET_2, FEISHU_KEYWORD_2)
       - ... up to FEISHU_WEBHOOK_URL_10
    2. Comma/newline-separated URLs in FEISHU_WEBHOOK_URL or FEISHU_WEBHOOK_URLS
    3. JSON list in FEISHU_WEBHOOKS_JSON: [{"url": "...", "secret": "...", "keyword": "..."}]
    """
    source = env if env is not None else os.environ
    targets: list[FeishuTarget] = []
    seen_urls: set[str] = set()
    default_keyword = (source.get("FEISHU_KEYWORD") or "").strip()

    def _add(name: str, url: str, secret: str = "", keyword: str = "") -> None:
        clean_url = url.strip()
        if not clean_url or clean_url in seen_urls:
            return
        seen_urls.add(clean_url)
        targets.append(
            FeishuTarget(
                name=name,
                webhook_url=clean_url,
                secret=secret.strip(),
                keyword=keyword.strip(),
            )
        )

    # 1. Primary slot (also supports comma/newline-separated URLs)
    primary_raw = (source.get("FEISHU_WEBHOOK_URL") or "").strip()
    primary_secret = (source.get("FEISHU_WEBHOOK_SECRET") or "").strip()
    primary_urls = _split_url_list(primary_raw)
    for idx, url in enumerate(primary_urls, start=1):
        label = "feishu-1" if len(primary_urls) == 1 else f"feishu-1.{idx}"
        _add(label, url, secret=primary_secret, keyword=default_keyword)

    # 2. Numbered slots: FEISHU_WEBHOOK_URL_2 .. FEISHU_WEBHOOK_URL_10
    for slot in range(2, 11):
        raw_url = (source.get(f"FEISHU_WEBHOOK_URL_{slot}") or "").strip()
        if not raw_url:
            continue
        slot_secret = (source.get(f"FEISHU_WEBHOOK_SECRET_{slot}") or "").strip()
        slot_keyword = (source.get(f"FEISHU_KEYWORD_{slot}") or default_keyword).strip()
        slot_urls = _split_url_list(raw_url)
        for idx, url in enumerate(slot_urls, start=1):
            label = f"feishu-{slot}" if len(slot_urls) == 1 else f"feishu-{slot}.{idx}"
            _add(label, url, secret=slot_secret, keyword=slot_keyword)

    # 3. Extra batch list: FEISHU_WEBHOOK_URLS
    extra_urls = _split_url_list(source.get("FEISHU_WEBHOOK_URLS") or "")
    for idx, url in enumerate(extra_urls, start=1):
        _add(f"feishu-extra-{idx}", url, secret="", keyword=default_keyword)

    # 4. Optional JSON array: FEISHU_WEBHOOKS_JSON
    raw_json = (source.get("FEISHU_WEBHOOKS_JSON") or "").strip()
    if raw_json:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            for idx, entry in enumerate(parsed, start=1):
                if isinstance(entry, str):
                    _add(f"feishu-json-{idx}", entry, keyword=default_keyword)
                elif isinstance(entry, dict):
                    _add(
                        entry.get("name") or f"feishu-json-{idx}",
                        entry.get("url") or entry.get("webhook_url") or "",
                        secret=entry.get("secret") or "",
                        keyword=entry.get("keyword") or default_keyword,
                    )

    return targets


def generate_feishu_sign(secret: str, timestamp: str) -> str:
    """Compute Feishu custom bot HMAC-SHA256 signature."""
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(
        string_to_sign.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def strip_leading_h1(markdown_text: str) -> str:
    lines = markdown_text.strip().splitlines()
    if lines and lines[0].startswith("# "):
        return "\n".join(lines[1:]).lstrip("\n")
    return markdown_text.strip()


def split_markdown_for_cards(
    markdown_text: str,
    max_bytes: int = DEFAULT_MAX_CHUNK_BYTES,
) -> list[str]:
    text = strip_leading_h1(markdown_text)
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]

    sections = re.split(r"(?=\n##\s+)", text)
    chunks: list[str] = []
    current = ""

    def _flush() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip())
            current = ""

    for sec in sections:
        sec = sec.strip()
        if not sec:
            continue
        candidate = f"{current}\n\n{sec}".strip() if current else sec
        if len(candidate.encode("utf-8")) <= max_bytes:
            current = candidate
            continue

        _flush()
        if len(sec.encode("utf-8")) <= max_bytes:
            current = sec
            continue

        buf = ""
        for line in sec.splitlines():
            line_candidate = f"{buf}\n{line}".strip() if buf else line
            if len(line_candidate.encode("utf-8")) <= max_bytes:
                buf = line_candidate
            else:
                if buf:
                    chunks.append(buf.strip())
                buf = line
        if buf:
            current = buf

    _flush()
    return chunks or [text]


def build_card_payload(
    *,
    title: str,
    subtitle: str,
    markdown_body: str,
    report_url: str = "",
    secret: str = "",
    timestamp: str | None = None,
    header_template: str = "blue",
) -> dict[str, Any]:
    elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": markdown_body,
        }
    ]

    if report_url:
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "markdown",
                "content": f"📄 [查看 GitHub 完整归档报告]({report_url})",
            }
        )

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {
                "wide_screen_mode": True,
                "update_multi": True,
            },
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": title,
                },
                "subtitle": {
                    "tag": "plain_text",
                    "content": subtitle,
                },
                "template": header_template or "blue",
            },
            "body": {
                "elements": elements,
            },
        },
    }

    if secret:
        ts = timestamp or str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = generate_feishu_sign(secret, ts)

    return payload


def send_report_to_feishu(
    *,
    webhook_url: str,
    report_date: str,
    markdown_report: str,
    model_tag: str = "",
    report_url: str = "",
    secret: str = "",
    keyword: str = "",
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES,
    title_prefix: str = "",
    subtitle_text: str = "",
    header_template: str = "blue",
) -> list[dict[str, Any]]:
    if not webhook_url:
        raise RuntimeError("未配置 FEISHU_WEBHOOK_URL，无法推送至飞书群机器人。")

    chunks = split_markdown_for_cards(markdown_report, max_bytes=max_chunk_bytes)
    total = len(chunks)
    resolved_prefix = title_prefix.strip() or "国产芯片与大模型每日情报日报"
    base_title = f"{resolved_prefix}（{report_date}）"
    if keyword and keyword not in base_title:
        base_title = f"[{keyword}] {base_title}"

    resolved_subtitle = (
        subtitle_text.strip()
        or "覆盖技术发布 · 开源适配 · 市场反馈 · 上市进程 · 外部动态"
    )

    responses: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks, start=1):
        title = base_title if total == 1 else f"{base_title} ({idx}/{total})"
        subtitle_parts = [resolved_subtitle]
        if model_tag:
            subtitle_parts.append(f"引擎: {model_tag}")
        subtitle = " | ".join(subtitle_parts)

        payload = build_card_payload(
            title=title,
            subtitle=subtitle,
            markdown_body=chunk,
            report_url=report_url if idx == total else "",
            secret=secret,
            header_template=header_template,
        )

        data = http_post_json(webhook_url, payload, timeout=20)
        code = data.get("code", data.get("StatusCode"))
        if code != 0:
            raise RuntimeError(f"Feishu webhook returned error: {data}")
        logger.info("Feishu card %d/%d sent successfully (%s).", idx, total, mask_webhook_url(webhook_url))
        responses.append(data)
        if idx < total:
            time.sleep(1.0)

    return responses


def send_report_to_feishu_targets(
    *,
    targets: list[FeishuTarget],
    report_date: str,
    markdown_report: str,
    model_tag: str = "",
    report_url: str = "",
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES,
    title_prefix: str = "",
    subtitle_text: str = "",
    header_template: str = "blue",
) -> dict[str, list[dict[str, Any]]]:
    """Send the daily report to multiple Feishu group webhooks with fault isolation."""
    if not targets:
        raise RuntimeError(
            "未配置任何飞书机器人 Webhook（请配置 FEISHU_WEBHOOK_URL 或 FEISHU_WEBHOOK_URL_2 等）。"
        )

    results: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []

    for idx, target in enumerate(targets, start=1):
        logger.info(
            "Pushing report to Feishu target %d/%d [%s] (%s)",
            idx,
            len(targets),
            target.name,
            mask_webhook_url(target.webhook_url),
        )
        try:
            results[target.name] = send_report_to_feishu(
                webhook_url=target.webhook_url,
                report_date=report_date,
                markdown_report=markdown_report,
                model_tag=model_tag,
                report_url=report_url,
                secret=target.secret,
                keyword=target.keyword,
                max_chunk_bytes=max_chunk_bytes,
                title_prefix=title_prefix,
                subtitle_text=subtitle_text,
                header_template=header_template,
            )
        except Exception as exc:
            err_msg = f"{target.name} ({mask_webhook_url(target.webhook_url)}): {exc}"
            logger.error("Failed pushing to Feishu target [%s]: %s", target.name, exc)
            errors.append(err_msg)

    if errors:
        raise RuntimeError(
            f"飞书推送部分或全部失败（成功 {len(results)}/{len(targets)}）：" + " ; ".join(errors)
        )

    return results
