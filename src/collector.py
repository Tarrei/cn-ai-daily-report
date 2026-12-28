from __future__ import annotations

import email.utils
import html
import logging
import os
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from src.http_client import HttpRequestError, http_get_json, http_get_text, http_post_json

logger = logging.getLogger(__name__)

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "from",
    "isappinstalled",
    "oc",
}


@dataclass
class NewsItem:
    title: str
    url: str
    source: str
    published_at: str
    category: str
    snippet: str = ""
    origin: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def clean_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        filtered_query = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in TRACKING_PARAMS
        ]
        normalized = parsed._replace(
            scheme=parsed.scheme.lower() or "https",
            netloc=parsed.netloc.lower(),
            path=parsed.path.rstrip("/") or "/",
            query=urlencode(filtered_query, doseq=True),
            fragment="",
        )
        return urlunparse(normalized)
    except Exception:
        return url


def normalize_title(title: str) -> str:
    text = (title or "").lower().strip()
    text = re.sub(r"\s+[-–—|]\s+[^-–—|]{1,30}$", "", text)
    text = re.sub(r"[\W_]+", "", text)
    return text


def parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        iso = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def parse_rss_or_atom(
    xml_text: str,
    *,
    default_source: str,
    category: str,
    origin: str,
    cutoff_utc: datetime | None = None,
    limit: int = 20,
) -> list[NewsItem]:
    items: list[NewsItem] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("Failed to parse XML from %s: %s", default_source, exc)
        return items

    root_tag = _strip_ns(root.tag).lower()
    entries: list[ET.Element] = []

    if root_tag == "rss" or root.find("channel") is not None:
        channel = root.find("channel")
        if channel is not None:
            entries = [el for el in channel if _strip_ns(el.tag).lower() == "item"]
    elif root_tag == "feed":
        entries = [el for el in root if _strip_ns(el.tag).lower() == "entry"]
    else:
        entries = [
            el
            for el in root.iter()
            if _strip_ns(el.tag).lower() in {"item", "entry"}
        ]

    for entry in entries:
        title = ""
        url = ""
        source = default_source
        pub_raw = ""
        snippet = ""

        for child in entry:
            tag = _strip_ns(child.tag).lower()
            text = (child.text or "").strip()
            if tag == "title" and not title:
                title = clean_html(text)
            elif tag == "link":
                href = (child.attrib.get("href") or "").strip()
                if href and not url:
                    url = href
                elif text and not url:
                    url = text
            elif tag in {"pubdate", "published", "updated", "date"} and not pub_raw:
                pub_raw = text
            elif tag in {"description", "summary", "content"} and not snippet:
                snippet = clean_html(text)[:320]
            elif tag == "source" and text:
                source = clean_html(text)

        if not title or not url:
            continue

        pub_dt = parse_datetime(pub_raw)
        if cutoff_utc and pub_dt and pub_dt < cutoff_utc:
            continue

        items.append(
            NewsItem(
                title=title,
                url=url,
                source=source,
                published_at=pub_dt.isoformat() if pub_dt else "",
                category=category,
                snippet=snippet,
                origin=origin,
            )
        )
        if len(items) >= limit:
            break

    return items


def collect_google_news(
    queries: list[dict[str, Any]],
    cutoff_utc: datetime,
) -> list[NewsItem]:
    collected: list[NewsItem] = []
    for cfg in queries:
        query = cfg.get("query", "").strip()
        if not query:
            continue
        params = {
            "q": query,
            "hl": cfg.get("hl", "zh-CN"),
            "gl": cfg.get("gl", "CN"),
            "ceid": cfg.get("ceid", "CN:zh-Hans"),
        }
        url = f"https://news.google.com/rss/search?{urlencode(params)}"
        label = cfg.get("label", cfg.get("category", "google_news"))
        try:
            xml_text = http_get_text(url, timeout=18)
            items = parse_rss_or_atom(
                xml_text,
                default_source="Google News",
                category=cfg.get("category", "general"),
                origin=f"google_news:{label}",
                cutoff_utc=cutoff_utc,
                limit=int(cfg.get("limit", 15)),
            )
            logger.info("Google News [%s]: %d items", label, len(items))
            collected.extend(items)
        except Exception as exc:
            logger.warning("Google News query [%s] failed: %s", label, exc)
    return collected


def collect_rss_feeds(
    feeds: list[dict[str, Any]],
    keywords: list[str],
    cutoff_utc: datetime,
) -> list[NewsItem]:
    collected: list[NewsItem] = []
    lowered_keywords = [k.lower() for k in keywords if k]

    for feed in feeds:
        url = feed.get("url", "").strip()
        name = feed.get("name", url)
        if not url:
            continue
        try:
            xml_text = http_get_text(url, timeout=15)
            raw_items = parse_rss_or_atom(
                xml_text,
                default_source=name,
                category=feed.get("category", "media_rss"),
                origin=f"rss:{name}",
                cutoff_utc=cutoff_utc,
                limit=int(feed.get("limit", 25)),
            )
            matched = []
            for item in raw_items:
                haystack = f"{item.title} {item.snippet}".lower()
                if not lowered_keywords or any(k in haystack for k in lowered_keywords):
                    matched.append(item)
            logger.info("RSS [%s]: %d/%d relevant items", name, len(matched), len(raw_items))
            collected.extend(matched)
        except Exception as exc:
            logger.warning("RSS feed [%s] failed: %s", name, exc)
    return collected


def collect_github_releases(
    repos: list[str],
    cutoff_utc: datetime,
    github_token: str = "",
) -> list[NewsItem]:
    collected: list[NewsItem] = []
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    for repo in repos:
        repo = repo.strip()
        if not repo:
            continue
        url = f"https://api.github.com/repos/{repo}/releases?per_page=3"
        try:
            releases = http_get_json(url, headers=headers, timeout=15)
            if not isinstance(releases, list):
                continue
            count = 0
            for rel in releases:
                pub_dt = parse_datetime(rel.get("published_at") or rel.get("created_at") or "")
                if cutoff_utc and pub_dt and pub_dt < cutoff_utc:
                    continue
                tag = rel.get("tag_name", "")
                name = rel.get("name") or tag
                html_url = rel.get("html_url", "")
                body = clean_html(rel.get("body") or "")[:360]
                if not html_url:
                    continue
                collected.append(
                    NewsItem(
                        title=f"[GitHub Release] {repo} {name}",
                        url=html_url,
                        source=f"GitHub/{repo}",
                        published_at=pub_dt.isoformat() if pub_dt else "",
                        category="oss_release",
                        snippet=body,
                        origin="github_release",
                    )
                )
                count += 1
            if count:
                logger.info("GitHub Releases [%s]: %d recent releases", repo, count)
        except HttpRequestError as exc:
            if exc.status_code == 404:
                continue
            logger.warning("GitHub releases [%s] failed: %s", repo, exc)
        except Exception as exc:
            logger.warning("GitHub releases [%s] failed: %s", repo, exc)
    return collected


def collect_github_org_activity(
    orgs: list[str],
    cutoff_utc: datetime,
    github_token: str = "",
) -> list[NewsItem]:
    if not orgs:
        return []
    collected: list[NewsItem] = []
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    for org in orgs:
        org = org.strip()
        if not org:
            continue
        url = f"https://api.github.com/orgs/{org}/repos?sort=pushed&per_page=25"
        try:
            repos = http_get_json(url, headers=headers, timeout=15)
            if not isinstance(repos, list):
                continue
            count = 0
            for repo in repos:
                pushed_dt = parse_datetime(repo.get("pushed_at") or repo.get("updated_at") or "")
                if cutoff_utc and pushed_dt and pushed_dt < cutoff_utc:
                    continue
                full_name = repo.get("full_name") or ""
                html_url = repo.get("html_url") or ""
                desc = clean_html(repo.get("description") or "")[:280]
                if not full_name or not html_url:
                    continue
                collected.append(
                    NewsItem(
                        title=f"[GitHub Repo Update] {full_name}",
                        url=html_url,
                        source=f"GitHub/{org}",
                        published_at=pushed_dt.isoformat() if pushed_dt else "",
                        category="oss_activity",
                        snippet=desc,
                        origin=f"github_org:{org}",
                    )
                )
                count += 1
            if count:
                logger.info("GitHub Org [%s]: %d active repos", org, count)
        except Exception as exc:
            logger.warning("GitHub org [%s] activity check failed: %s", org, exc)
    return collected


def collect_github_search_issues(
    search_configs: list[dict[str, Any]],
    cutoff_utc: datetime,
    github_token: str = "",
) -> list[NewsItem]:
    if not search_configs:
        return []
    collected: list[NewsItem] = []
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    cutoff_date = cutoff_utc.strftime("%Y-%m-%d")

    for cfg in search_configs:
        raw_q = (cfg.get("query") or "").strip()
        if not raw_q:
            continue
        label = cfg.get("label", "github_search")
        limit = min(int(cfg.get("limit", 15)), 30)
        full_q = f"{raw_q} updated:>={cutoff_date}"
        params = urlencode(
            {"q": full_q, "sort": "updated", "order": "desc", "per_page": limit}
        )
        url = f"https://api.github.com/search/issues?{params}"
        try:
            data = http_get_json(url, headers=headers, timeout=18)
            entries = data.get("items") or []
            for entry in entries[:limit]:
                updated_dt = parse_datetime(entry.get("updated_at") or entry.get("created_at") or "")
                if cutoff_utc and updated_dt and updated_dt < cutoff_utc:
                    continue
                html_url = entry.get("html_url") or ""
                title = clean_html(entry.get("title") or "")
                if not html_url or not title:
                    continue
                kind = "PR" if "pull_request" in entry else "Issue"
                repo_api = entry.get("repository_url") or ""
                repo_name = "/".join(repo_api.rstrip("/").split("/")[-2:]) if repo_api else "GitHub"
                state = entry.get("state") or ""
                body = clean_html(entry.get("body") or "")[:260]
                collected.append(
                    NewsItem(
                        title=f"[GitHub {kind} · {state}] {repo_name}: {title}",
                        url=html_url,
                        source=f"GitHub/{repo_name}",
                        published_at=updated_dt.isoformat() if updated_dt else "",
                        category="oss_activity",
                        snippet=body,
                        origin=f"github_search:{label}",
                    )
                )
            logger.info("GitHub Search [%s]: %d items", label, len(entries[:limit]))
        except Exception as exc:
            logger.warning("GitHub search [%s] failed: %s", label, exc)
    return collected


def collect_tavily(queries: list[str], api_key: str) -> list[NewsItem]:
    if not api_key or not queries:
        return []
    collected: list[NewsItem] = []
    for query in queries:
        try:
            data = http_post_json(
                "https://api.tavily.com/search",
                {
                    "api_key": api_key,
                    "query": query,
                    "topic": "news",
                    "days": 2,
                    "max_results": 8,
                    "include_answer": False,
                },
                timeout=20,
            )
            for r in data.get("results", []):
                title = (r.get("title") or "").strip()
                url = (r.get("url") or "").strip()
                if not title or not url:
                    continue
                domain = urlparse(url).netloc or "Web"
                collected.append(
                    NewsItem(
                        title=title,
                        url=url,
                        source=domain,
                        published_at=r.get("published_date") or "",
                        category="web_search",
                        snippet=clean_html(r.get("content") or "")[:320],
                        origin="tavily",
                    )
                )
        except Exception as exc:
            logger.warning("Tavily search failed for [%s]: %s", query[:40], exc)
    logger.info("Tavily search total: %d items", len(collected))
    return collected


def collect_bocha(queries: list[str], api_key: str) -> list[NewsItem]:
    if not api_key or not queries:
        return []
    collected: list[NewsItem] = []
    headers = {"Authorization": f"Bearer {api_key}"}
    for query in queries:
        try:
            data = http_post_json(
                "https://api.bochaai.com/v1/web-search",
                {"query": query, "freshness": "oneDay", "count": 8, "summary": True},
                headers=headers,
                timeout=20,
            )
            pages = (data.get("data") or {}).get("webPages", {}).get("value", [])
            for p in pages:
                title = (p.get("name") or "").strip()
                url = (p.get("url") or "").strip()
                if not title or not url:
                    continue
                collected.append(
                    NewsItem(
                        title=title,
                        url=url,
                        source=p.get("siteName") or urlparse(url).netloc or "Web",
                        published_at=p.get("dateLastCrawled") or "",
                        category="web_search",
                        snippet=clean_html(p.get("summary") or p.get("snippet") or "")[:320],
                        origin="bocha",
                    )
                )
        except Exception as exc:
            logger.warning("Bocha search failed for [%s]: %s", query[:40], exc)
    logger.info("Bocha search total: %d items", len(collected))
    return collected


def load_recent_history(
    reports_dir: Path,
    current_date: str,
    days: int = 3,
) -> tuple[set[str], list[str]]:
    seen_urls: set[str] = set()
    recent_headlines: list[str] = []

    if not reports_dir.exists():
        return seen_urls, recent_headlines

    report_files = sorted(
        [
            p
            for p in reports_dir.glob("*.md")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem) and p.stem < current_date
        ],
        reverse=True,
    )[:days]

    for path in report_files:
        try:
            content = path.read_text(encoding="utf-8")
        except Exception:
            continue
        for url in re.findall(r"https?://[^\s)\]>]+", content):
            seen_urls.add(normalize_url(url))
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith(("- **", "* **", "### ")):
                headline = re.sub(r"^[-*#\s]+", "", stripped)
                headline = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", headline)
                headline = headline.replace("**", "").strip()
                if headline and len(headline) >= 8:
                    recent_headlines.append(f"[{path.stem}] {headline[:120]}")

    return seen_urls, recent_headlines[:40]


def deduplicate_and_balance(
    items: list[NewsItem],
    *,
    seen_urls: set[str] | None = None,
    max_items: int = 90,
) -> list[NewsItem]:
    seen_url_set = set(seen_urls or set())
    seen_title_set: set[str] = set()
    by_category: dict[str, list[NewsItem]] = defaultdict(list)

    sorted_items = sorted(items, key=lambda x: x.published_at or "", reverse=True)

    for item in sorted_items:
        norm_url = normalize_url(item.url)
        norm_title = normalize_title(item.title)
        if not norm_url or not norm_title:
            continue
        if norm_url in seen_url_set or norm_title in seen_title_set:
            continue
        seen_url_set.add(norm_url)
        seen_title_set.add(norm_title)
        by_category[item.category].append(item)

    balanced: list[NewsItem] = []
    categories = list(by_category.keys())
    idx = 0
    while len(balanced) < max_items and categories:
        progressed = False
        for cat in list(categories):
            bucket = by_category[cat]
            if idx < len(bucket):
                balanced.append(bucket[idx])
                progressed = True
                if len(balanced) >= max_items:
                    break
            else:
                categories.remove(cat)
        if not progressed:
            break
        idx += 1

    return balanced


def collect_all_news(
    config: dict[str, Any],
    *,
    now_utc: datetime,
    lookback_hours: int,
    seen_urls: set[str] | None = None,
) -> list[NewsItem]:
    cutoff_utc = now_utc - timedelta(hours=lookback_hours)

    raw_items: list[NewsItem] = []
    raw_items.extend(
        collect_google_news(config.get("google_news_queries", []), cutoff_utc)
    )
    raw_items.extend(
        collect_rss_feeds(
            config.get("rss_feeds", []),
            config.get("relevance_keywords", []),
            cutoff_utc,
        )
    )
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    raw_items.extend(
        collect_github_releases(
            config.get("github_repos", []),
            cutoff_utc,
            github_token=gh_token,
        )
    )
    raw_items.extend(
        collect_github_org_activity(
            config.get("github_orgs", []),
            cutoff_utc,
            github_token=gh_token,
        )
    )
    raw_items.extend(
        collect_github_search_issues(
            config.get("github_search_queries", []),
            cutoff_utc,
            github_token=gh_token,
        )
    )

    tavily_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if tavily_key:
        raw_items.extend(
            collect_tavily(config.get("web_search_queries", []), tavily_key)
        )

    bocha_key = os.environ.get("BOCHA_API_KEY", "").strip()
    if bocha_key:
        raw_items.extend(
            collect_bocha(config.get("web_search_queries", []), bocha_key)
        )

    max_items = int(config.get("max_items_for_llm", 90))
    final_items = deduplicate_and_balance(
        raw_items,
        seen_urls=seen_urls,
        max_items=max_items,
    )
    logger.info(
        "Collected %d raw items -> %d deduplicated items for summarization",
        len(raw_items),
        len(final_items),
    )
    return final_items
