from __future__ import annotations

import base64
import hashlib
import hmac
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from src.collector import (
    NewsItem,
    collect_github_search_issues,
    deduplicate_and_balance,
    load_recent_history,
    normalize_url,
    parse_rss_or_atom,
)
from src.feishu import (
    FeishuTarget,
    build_card_payload,
    generate_feishu_sign,
    resolve_feishu_targets,
    send_report_to_feishu,
    send_report_to_feishu_targets,
    split_markdown_for_cards,
)
from src.http_client import HttpRequestError
from src.main import build_github_report_url, is_within_allowed_hours, main as run_cli
from src.summarizer import (
    build_kunlunxin_weekly_prompt,
    build_raw_digest,
    call_gemini,
    infer_openai_model,
    resolve_provider,
    select_gemini_candidates,
)

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>寒武纪发布新一代推理芯片进展 - 科创板日报</title>
      <link>https://example.com/news/1?utm_source=rss&amp;id=42</link>
      <pubDate>Mon, 21 Dec 2026 08:00:00 GMT</pubDate>
      <description>&lt;p&gt;国产算力芯片最新进展报道。&lt;/p&gt;</description>
      <source>科创板日报</source>
    </item>
    <item>
      <title>三天前的旧闻</title>
      <link>https://example.com/news/old</link>
      <pubDate>Thu, 17 Dec 2026 08:00:00 GMT</pubDate>
      <description>过期内容</description>
    </item>
  </channel>
</rss>
"""

SAMPLE_ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Feed</title>
  <entry>
    <title>DeepSeek 开源新版本推理优化</title>
    <link href="https://example.com/atom/1" />
    <updated>2026-12-21T07:30:00Z</updated>
    <summary>显著降低长上下文推理显存占用。</summary>
  </entry>
</feed>
"""


class CollectorTests(unittest.TestCase):
    def test_parse_rss_filters_by_cutoff_and_extracts_source(self) -> None:
        cutoff = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        items = parse_rss_or_atom(
            SAMPLE_RSS,
            default_source="Google News",
            category="chip_tech",
            origin="test",
            cutoff_utc=cutoff,
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].source, "科创板日报")
        self.assertEqual(items[0].snippet, "国产算力芯片最新进展报道。")

    def test_parse_atom(self) -> None:
        cutoff = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        items = parse_rss_or_atom(
            SAMPLE_ATOM,
            default_source="AtomTest",
            category="model_tech",
            origin="test",
            cutoff_utc=cutoff,
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://example.com/atom/1")

    def test_normalize_url_and_deduplicate_balance(self) -> None:
        self.assertEqual(
            normalize_url("https://example.com/a/?utm_source=x&id=1#sec"),
            "https://example.com/a?id=1",
        )
        items = [
            NewsItem("摩尔线程IPO获受理 - 媒体A", "https://example.com/1?utm_source=a", "媒体A", "2026-12-21T08:00:00+00:00", "chip_capital"),
            NewsItem("摩尔线程IPO获受理 - 媒体B", "https://example.com/2", "媒体B", "2026-12-21T07:00:00+00:00", "chip_capital"),
            NewsItem("Qwen 发布新模型", "https://example.com/3", "媒体C", "2026-12-21T06:00:00+00:00", "model_tech"),
            NewsItem("历史已发新闻", "https://example.com/seen?utm_medium=feed", "媒体D", "2026-12-21T09:00:00+00:00", "chip_tech"),
        ]
        res = deduplicate_and_balance(
            items,
            seen_urls={normalize_url("https://example.com/seen")},
            max_items=10,
        )
        self.assertEqual(len(res), 2)
        titles = {i.title for i in res}
        self.assertIn("Qwen 发布新模型", titles)

    def test_load_recent_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            (reports_dir / "2026-12-20.md").write_text(
                "# 日报\n- **沐曦完成新一轮辅导进展** [财联社](https://example.com/mx?utm_source=x)\n",
                encoding="utf-8",
            )
            (reports_dir / "2026-12-21.md").write_text(
                "# 当天文件不应被排除\n- **今日新闻** [来源](https://example.com/today)\n",
                encoding="utf-8",
            )
            seen_urls, headlines = load_recent_history(reports_dir, "2026-12-21", days=3)
            self.assertIn("https://example.com/mx", seen_urls)
            self.assertNotIn("https://example.com/today", seen_urls)
            self.assertEqual(len(headlines), 1)
            self.assertIn("沐曦完成新一轮辅导进展", headlines[0])


class SummarizerTests(unittest.TestCase):
    def test_provider_resolution_and_model_inference(self) -> None:
        with patch.dict(os.environ, {"LLM_PROVIDER": "auto", "GEMINI_API_KEY": "g-key", "OPENAI_API_KEY": "o-key"}, clear=True):
            self.assertEqual(resolve_provider(), "gemini")
        with patch.dict(os.environ, {"LLM_PROVIDER": "auto", "OPENAI_API_KEY": "o-key"}, clear=True):
            self.assertEqual(resolve_provider(), "openai")
        with patch.dict(os.environ, {"LLM_PROVIDER": "openai", "GEMINI_API_KEY": "g-key", "OPENAI_API_KEY": "o-key"}, clear=True):
            self.assertEqual(resolve_provider(), "openai")

        self.assertEqual(infer_openai_model("https://api.deepseek.com/v1", ""), "deepseek-chat")
        self.assertEqual(infer_openai_model("https://dashscope.aliyuncs.com/compatible-mode/v1", ""), "qwen-plus")
        self.assertEqual(infer_openai_model("https://api.openai.com/v1", "custom-model"), "custom-model")

    def test_dynamic_gemini_model_discovery_and_ranking(self) -> None:
        mock_models = {
            "models": [
                {
                    "name": "models/text-embedding-004",
                    "supportedGenerationMethods": ["embedContent"],
                },
                {
                    "name": "models/gemini-3.5-flash-lite",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 8192,
                },
                {
                    "name": "models/gemini-4-neon",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 65536,
                },
                {
                    "name": "models/gemini-4-neon-exp",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 65536,
                },
                {
                    "name": "models/gemini-4-hydrogen",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 65536,
                },
                {
                    "name": "models/gemini-4-image-preview",
                    "supportedGenerationMethods": ["generateContent"],
                },
            ]
        }
        with patch("src.summarizer.http_get_json", return_value=mock_models):
            ranked = select_gemini_candidates("k", preferred_model="auto")
            self.assertEqual(ranked[0], "gemini-4-neon")
            self.assertEqual(ranked[1], "gemini-4-hydrogen")
            self.assertNotIn("text-embedding-004", ranked)
            self.assertNotIn("gemini-4-image-preview", ranked)

    def test_gemini_fallback_when_search_tool_returns_400(self) -> None:
        mock_models = {
            "models": [
                {
                    "name": "models/gemini-4-neon",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 65536,
                }
            ]
        }
        good_data = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "internal thinking...", "thought": True},
                            {"text": "```markdown\n# 报告\n内容\n```"},
                        ]
                    }
                }
            ]
        }
        with (
            patch("src.summarizer.http_get_json", return_value=mock_models),
            patch(
                "src.summarizer.http_post_json",
                side_effect=[HttpRequestError(400, "google_search unsupported"), good_data],
            ) as mock_post,
        ):
            out, used_model = call_gemini("sys", "usr", api_key="k", model="auto", enable_search=True)
            self.assertEqual(out, "# 报告\n内容")
            self.assertEqual(used_model, "gemini-4-neon")
            self.assertEqual(mock_post.call_count, 2)
            self.assertIn("tools", mock_post.call_args_list[0].args[1])
            self.assertNotIn("tools", mock_post.call_args_list[1].args[1])

    def test_gemini_fallback_when_top_model_returns_429_or_404(self) -> None:
        mock_models = {
            "models": [
                {
                    "name": "models/gemini-4-neon",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 65536,
                },
                {
                    "name": "models/gemini-4-hydrogen",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1000000,
                    "outputTokenLimit": 65536,
                },
            ]
        }
        good_data = {
            "candidates": [{"content": {"parts": [{"text": "# 报告\n成功"}]}}]
        }
        with (
            patch("src.summarizer.http_get_json", return_value=mock_models),
            patch(
                "src.summarizer.http_post_json",
                side_effect=[HttpRequestError(429, "quota exceeded"), good_data],
            ),
        ):
            out, used_model = call_gemini("sys", "usr", api_key="k", model="auto", enable_search=True)
            self.assertEqual(out, "# 报告\n成功")
            self.assertEqual(used_model, "gemini-4-hydrogen")

        # Also verify TimeoutError triggers automatic fallback to next ranked model
        with (
            patch("src.summarizer.http_get_json", return_value=mock_models),
            patch(
                "src.summarizer.http_post_json",
                side_effect=[TimeoutError("The read operation timed out"), good_data],
            ),
        ):
            out, used_model = call_gemini("sys", "usr", api_key="k", model="auto", enable_search=True)
            self.assertEqual(out, "# 报告\n成功")
            self.assertEqual(used_model, "gemini-4-hydrogen")

    def test_build_raw_digest(self) -> None:
        items = [NewsItem("标题A", "https://example.com/a", "来源A", "", "chip_tech")]
        md = build_raw_digest("2026-12-21", items)
        self.assertIn("2026-12-21", md)
        self.assertIn("标题A", md)


class FeishuTests(unittest.TestCase):
    def test_feishu_hmac_signature(self) -> None:
        secret = "my-secret"
        ts = "1700000000"
        expected = base64.b64encode(
            hmac.new(f"{ts}\n{secret}".encode("utf-8"), digestmod=hashlib.sha256).digest()
        ).decode("utf-8")
        self.assertEqual(generate_feishu_sign(secret, ts), expected)

    def test_card_chunking_and_payload(self) -> None:
        long_report = (
            "# 国产芯片与大模型当日情报日报（2026-12-21）\n\n"
            + "## 一、国产芯片\n" + ("- 测试条目内容\n" * 60)
            + "\n## 二、国产大模型\n" + ("- 模型更新条目\n" * 60)
        )
        chunks = split_markdown_for_cards(long_report, max_bytes=1200)
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertLessEqual(len(c.encode("utf-8")), 1200)

        payload = build_card_payload(
            title="测试标题",
            subtitle="副标题",
            markdown_body=chunks[0],
            report_url="https://github.com/org/repo/blob/main/reports/2026-12-21.md",
            secret="sec",
            timestamp="1700000000",
        )
        self.assertEqual(payload["msg_type"], "interactive")
        self.assertEqual(payload["card"]["schema"], "2.0")
        self.assertEqual(payload["timestamp"], "1700000000")
        self.assertTrue(payload["sign"])

    def test_send_report_to_feishu_checks_business_code(self) -> None:
        with patch(
            "src.feishu.http_post_json",
            return_value={"code": 0, "msg": "success"},
        ) as mock_post:
            res = send_report_to_feishu(
                webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test",
                report_date="2026-12-21",
                markdown_report="# 标题\n\n## 今日核心速览\n- 要点 1",
                keyword="日报",
            )
            self.assertEqual(len(res), 1)
            sent_json = mock_post.call_args.args[1]
            self.assertIn("日报", sent_json["card"]["header"]["title"]["content"])

        with patch(
            "src.feishu.http_post_json",
            return_value={"code": 19021, "msg": "sign match fail"},
        ):
            with self.assertRaises(RuntimeError):
                send_report_to_feishu(
                    webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test",
                    report_date="2026-12-21",
                    markdown_report="# 标题\n内容",
                )

    def test_multi_webhook_resolution_and_fault_isolation(self) -> None:
        env = {
            "FEISHU_WEBHOOK_URL": "https://open.feishu.cn/open-apis/bot/v2/hook/bot1",
            "FEISHU_WEBHOOK_SECRET": "sec1",
            "FEISHU_WEBHOOK_URL_2": "https://open.feishu.cn/open-apis/bot/v2/hook/bot2",
            "FEISHU_WEBHOOK_SECRET_2": "sec2",
            "FEISHU_WEBHOOK_URLS": "https://open.feishu.cn/open-apis/bot/v2/hook/bot1, https://open.feishu.cn/open-apis/bot/v2/hook/bot3",
        }
        targets = resolve_feishu_targets(env)
        self.assertEqual(len(targets), 3)
        self.assertEqual(targets[0].secret, "sec1")
        self.assertEqual(targets[1].secret, "sec2")
        self.assertEqual(targets[2].webhook_url, "https://open.feishu.cn/open-apis/bot/v2/hook/bot3")

        # Fault isolation: target 1 fails, target 2 still gets called, then combined error is raised
        with patch(
            "src.feishu.http_post_json",
            side_effect=[{"code": 19021, "msg": "bad sign"}, {"code": 0, "msg": "ok"}],
        ) as mock_post:
            with self.assertRaises(RuntimeError) as ctx:
                send_report_to_feishu_targets(
                    targets=targets[:2],
                    report_date="2026-12-23",
                    markdown_report="# 标题\n正文",
                )
            self.assertEqual(mock_post.call_count, 2)
            self.assertIn("成功 1/2", str(ctx.exception))


class MainCliTests(unittest.TestCase):
    def test_skip_if_exists_prevents_duplicate_scheduled_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            cfg_path = reports_dir / "topics.json"
            cfg_path.write_text('{"timezone": "Asia/Shanghai"}', encoding="utf-8")
            existing = reports_dir / "2026-12-22.md"
            existing.write_text("# 已生成报告\n" + ("测试正文内容\n" * 60), encoding="utf-8")

            with (
                patch("src.main.collect_all_news") as mock_collect,
                patch("src.main.send_report_to_feishu_targets") as mock_feishu,
            ):
                rc = run_cli(
                    [
                        "--config",
                        str(cfg_path),
                        "--reports-dir",
                        str(reports_dir),
                        "--date",
                        "2026-12-22",
                        "--skip-if-exists",
                    ]
                )
                self.assertEqual(rc, 0)
                mock_collect.assert_not_called()
                mock_feishu.assert_not_called()

    def test_allowed_hours_blocks_midnight_delayed_schedule(self) -> None:
        self.assertTrue(is_within_allowed_hours(16, "16-21"))
        self.assertTrue(is_within_allowed_hours(21, "16-21"))
        self.assertFalse(is_within_allowed_hours(0, "16-21"))
        self.assertFalse(is_within_allowed_hours(15, "16-21"))
        self.assertFalse(is_within_allowed_hours(22, "16-21"))

        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            cfg_path = reports_dir / "topics.json"
            cfg_path.write_text('{"timezone": "Asia/Shanghai"}', encoding="utf-8")

            # Simulate GitHub delaying schedule until 00:05 Asia/Shanghai (16:05 UTC)
            fake_now_utc = datetime(2026, 12, 23, 16, 5, 0, tzinfo=timezone.utc)
            with (
                patch("src.main.datetime") as mock_dt,
                patch("src.main.collect_all_news") as mock_collect,
            ):
                mock_dt.now.return_value = fake_now_utc
                rc = run_cli(
                    [
                        "--config",
                        str(cfg_path),
                        "--reports-dir",
                        str(reports_dir),
                        "--allowed-hours",
                        "16-21",
                    ]
                )
                self.assertEqual(rc, 0)
                mock_collect.assert_not_called()
                self.assertFalse((reports_dir / "2026-12-24.md").exists())

    def test_kunlunxin_weekly_profile_and_nested_report_url(self) -> None:
        with patch.dict(
            os.environ,
            {"GITHUB_REPOSITORY": "Tarrei/cn-ai-daily-report", "GITHUB_REF_NAME": "main"},
            clear=False,
        ):
            url = build_github_report_url(Path("reports/kunlunxin-weekly/2026-12-28.md"))
            self.assertEqual(
                url,
                "https://github.com/Tarrei/cn-ai-daily-report/blob/main/reports/kunlunxin-weekly/2026-12-28.md",
            )

        prompt = build_kunlunxin_weekly_prompt(
            "2026-12-28",
            174,
            [NewsItem("昆仑芯 P800 新进展", "https://example.com/klx", "财联社", "", "klx_core")],
            [],
            gemini_live_search=True,
        )
        self.assertIn("2026-12-21 ～ 2026-12-28", prompt)
        self.assertIn("昆仑芯每周情报周报", prompt)

        fake_gh_search = {
            "items": [
                {
                    "title": "[XPU] Add Kunlunxin P800 support",
                    "html_url": "https://github.com/vllm-project/vllm/pull/99999",
                    "updated_at": "2026-12-27T10:00:00Z",
                    "state": "open",
                    "pull_request": {},
                    "repository_url": "https://api.github.com/repos/vllm-project/vllm",
                    "body": "Kunlunxin backend adaptation",
                }
            ]
        }
        with patch("src.collector.http_get_json", return_value=fake_gh_search):
            found = collect_github_search_issues(
                [{"label": "klx", "query": "kunlunxin", "limit": 5}],
                datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(len(found), 1)
            self.assertIn("vllm-project/vllm", found[0].title)


if __name__ == "__main__":
    unittest.main()
