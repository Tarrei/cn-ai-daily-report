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
from src.feishu import (
    resolve_feishu_targets,
    send_report_to_feishu_targets,
    split_markdown_for_cards,
)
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
        "--allowed-hours",
        default="",
        help="Optional local hour window START-END (inclusive, 0-23, e.g. '16-21') outside which the run exits 0",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    return parser.parse_args(argv)


def is_within_allowed_hours(hour: int, spec: str) -> bool:
    clean = (spec or "").strip()
    if not clean:
        return True
    parts = clean.split("-", 1)
    if len(parts) != 2:
        raise ValueError(f"Invalid --allowed-hours format '{spec}' (expected START-END, e.g. 16-21)")
    start_h, end_h = int(parts[0]), int(parts[1])
    if not (0 <= start_h <= 23 and 0 <= end_h <= 23):
        raise ValueError(f"Hours in --allowed-hours must be between 0 and 23, got '{spec}'")
    if start_h <= end_h:
        return start_h <= hour <= end_h
    return hour >= start_h or hour <= end_h


def build_github_report_url(output_path: Path) -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    ref = os.environ.get("GITHUB_REF_NAME", "main").strip() or "main"
    if not repo:
        return ""
    rel_path = output_path.as_posix().lstrip("./")
    return f"https://github.com/{repo}/blob/{ref}/{rel_path}"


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
    now_local = now_utc.astimezone(tz)

    if args.allowed_hours.strip() and not is_within_allowed_hours(now_local.hour, args.allowed_hours):
        logger.info(
            "Current time %s (%s) is outside allowed window '%s'; skipping delayed scheduled run.",
            now_local.strftime("%Y-%m-%d %H:%M:%S"),
            tz_name,
            args.allowed_hours.strip(),
        )
        return 0

    report_date = args.date.strip() or now_local.strftime("%Y-%m-%d")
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

    report_profile = (config.get("report_profile") or "daily_cn_ai").strip()
    history_count = int(
        config.get("history_dedup_count", 2 if report_profile == "kunlunxin_weekly" else 3)
    )

    logger.info(
        "Starting report run: profile=%s, date=%s, timezone=%s, lookback_hours=%d",
        report_profile,
        report_date,
        tz_name,
        lookback_hours,
    )

    seen_urls, recent_headlines = load_recent_history(reports_dir, report_date, days=history_count)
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
        report_profile=report_profile,
        lookback_hours=lookback_hours,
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

    targets = resolve_feishu_targets()
    report_url = build_github_report_url(output_path)

    send_report_to_feishu_targets(
        targets=targets,
        report_date=report_date,
        markdown_report=markdown_report,
        model_tag=model_tag,
        report_url=report_url,
        title_prefix=config.get("card_title_prefix", ""),
        subtitle_text=config.get("card_subtitle", ""),
        header_template=config.get("card_header_template", "blue"),
    )
    logger.info("Daily report delivered to %d Feishu webhook(s) successfully.", len(targets))
    return 0


if __name__ == "__main__":
    sys.exit(main())
