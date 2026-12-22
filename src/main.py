from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from src.collector import collect_all_news, load_recent_history
from src.feishu import send_report_to_feishu, split_markdown_for_cards
from src.summarizer import summarize_report


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Daily Domestic AI Chips & Models Intelligence Report -> Feishu Bot"
    )
    parser.add_argument(
        "--config",
        default="config/topics.json",
        help="Path to topics JSON config (default: config/topics.json)",
    )
    parser.add_argument(
        "--reports-dir",
        default="reports",
        help="Directory to archive daily Markdown reports (default: reports)",
    )
    parser.add_argument(
        "--date",
        default="",
        help="Report date in YYYY-MM-DD (default: today in configured timezone)",
    )
    parser.add_argument(
        "--lookback-hours",
        type=int,
        default=0,
        help="Lookback window in hours (default: from config, typically 30)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and save report locally without pushing to Feishu",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Skip LLM summarization and generate a raw categorized digest (for testing)",
    )
    parser.add_argument(
        "--skip-if-exists",
        action="store_true",
        help="Skip generation and Feishu push if today's archived report already exists",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    return parser.parse_args(argv)


def build_github_report_url(report_date: str) -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    ref = os.environ.get("GITHUB_REF_NAME", "main").strip() or "main"
    if not repo:
        return ""
    return f"https://github.com/{repo}/blob/{ref}/reports/{report_date}.md"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.verbose)
    logger = logging.getLogger("main")

    config_path = Path(args.config)
    with config_path.open("r", encoding="utf-8") as f:
        config = json.load(f) or {}

    tz_name = config.get("timezone", "Asia/Shanghai")
    tz = ZoneInfo(tz_name)
    now_utc = datetime.now(timezone.utc)
    report_date = args.date.strip() or now_utc.astimezone(tz).strftime("%Y-%m-%d")
    lookback_hours = args.lookback_hours or int(config.get("default_lookback_hours", 30))

    reports_dir = Path(args.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    output_path = reports_dir / f"{report_date}.md"

    if args.skip_if_exists and output_path.exists() and output_path.stat().st_size > 500:
        logger.info(
            "Report %s already exists (%d bytes); skipping duplicate scheduled run.",
            output_path,
            output_path.stat().st_size,
        )
        return 0

    logger.info(
        "Starting report run: date=%s, timezone=%s, lookback_hours=%d",
        report_date,
        tz_name,
        lookback_hours,
    )

    seen_urls, recent_headlines = load_recent_history(reports_dir, report_date, days=3)
    logger.info(
        "Loaded history deduplication state: %d seen URLs, %d recent headlines",
        len(seen_urls),
        len(recent_headlines),
    )

    items = collect_all_news(
        config,
        now_utc=now_utc,
        lookback_hours=lookback_hours,
        seen_urls=seen_urls,
    )

    markdown_report, model_tag = summarize_report(
        report_date,
        items,
        recent_headlines,
        no_llm=args.no_llm,
    )

    output_path.write_text(markdown_report + "\n", encoding="utf-8")
    logger.info("Saved archived report to %s (%d bytes)", output_path, output_path.stat().st_size)

    if args.dry_run:
        chunks = split_markdown_for_cards(markdown_report)
        logger.info(
            "Dry-run mode: skipped Feishu push (would send %d interactive card(s)).",
            len(chunks),
        )
        return 0

    webhook_url = os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
    webhook_secret = os.environ.get("FEISHU_WEBHOOK_SECRET", "").strip()
    feishu_keyword = os.environ.get("FEISHU_KEYWORD", "").strip()
    report_url = build_github_report_url(report_date)

    send_report_to_feishu(
        webhook_url=webhook_url,
        report_date=report_date,
        markdown_report=markdown_report,
        model_tag=model_tag,
        report_url=report_url,
        secret=webhook_secret,
        keyword=feishu_keyword,
    )
    logger.info("Daily report delivered to Feishu successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
