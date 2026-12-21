from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from typing import Any

from src.http_client import http_post_json

logger = logging.getLogger(__name__)

# Feishu interactive card payload limit is ~30KB; keep markdown chunks well below it.
DEFAULT_MAX_CHUNK_BYTES = 18000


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
                "template": "blue",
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
) -> list[dict[str, Any]]:
    if not webhook_url:
        raise RuntimeError("未配置 FEISHU_WEBHOOK_URL，无法推送至飞书群机器人。")

    chunks = split_markdown_for_cards(markdown_report, max_bytes=max_chunk_bytes)
    total = len(chunks)
    base_title = f"国产芯片与大模型每日情报日报（{report_date}）"
    if keyword and keyword not in base_title:
        base_title = f"[{keyword}] {base_title}"

    responses: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks, start=1):
        title = base_title if total == 1 else f"{base_title} ({idx}/{total})"
        subtitle_parts = ["覆盖技术发布 · 开源适配 · 市场反馈 · 上市进程 · 外部动态"]
        if model_tag:
            subtitle_parts.append(f"引擎: {model_tag}")
        subtitle = " | ".join(subtitle_parts)

        payload = build_card_payload(
            title=title,
            subtitle=subtitle,
            markdown_body=chunk,
            report_url=report_url if idx == total else "",
            secret=secret,
        )

        data = http_post_json(webhook_url, payload, timeout=20)
        code = data.get("code", data.get("StatusCode"))
        if code != 0:
            raise RuntimeError(f"Feishu webhook returned error: {data}")
        logger.info("Feishu card %d/%d sent successfully.", idx, total)
        responses.append(data)
        if idx < total:
            time.sleep(1.0)

    return responses
