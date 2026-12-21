from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class HttpRequestError(RuntimeError):
    def __init__(self, status_code: int, message: str, body: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def http_get_text(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> str:
    merged = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        merged.update(headers)
    req = urllib.request.Request(url, headers=merged, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return raw.decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise HttpRequestError(
            exc.code,
            f"HTTP {exc.code} GET {url}: {body}",
            body=body,
        ) from exc


def http_get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> Any:
    text = http_get_text(url, headers=headers, timeout=timeout)
    return json.loads(text)


def http_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> Any:
    merged = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Content-Type": "application/json; charset=utf-8",
    }
    if headers:
        merged.update(headers)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=merged, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise HttpRequestError(
            exc.code,
            f"HTTP {exc.code} POST {url}: {body}",
            body=body,
        ) from exc
