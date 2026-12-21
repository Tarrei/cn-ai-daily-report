from __future__ import annotations

import logging
import os
from collections import defaultdict
from typing import Any

from src.collector import NewsItem
from src.http_client import HttpRequestError, http_post_json

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是资深 AI 芯片、算力基础设施与大模型行业情报分析师。
你的任务是为用户整理一份高信息密度、客观严谨、结构清晰的《国产芯片与大模型当日情报日报》，用于直接推送到飞书群机器人并存档为 Markdown。

写作与事实核查原则：
1. 全面覆盖国产芯片与国产大模型领域的当日及过去 24 小时增量动态，涵盖：技术发布/开源适配、外部消息与政策供应链、市场反馈与商业化落地、上市进程与资本动态。
2. 严格区分信息可信度：对官方公告/财报/权威媒体报道正常陈述；对市场传闻、未官宣爆料、社区讨论请明确标注「市场传闻」或「社区反馈」。
3. 严禁编造事实、参数、融资金额或不存在的链接。每条重点资讯尽量附带来源名称与可点击 Markdown 链接 `[来源](URL)`；如果使用实时联网检索获得的信息没有可靠原文 URL，仅注明来源媒体名称即可，不要杜撰链接。
4. 主动去重与合并：同一事件的多篇报道请合并为一条精炼条目，不要重复罗列；对照提供的“近几日已报道要点”，若无实质新进展不要重复炒冷饭。
5. 如果某个板块当日确实没有值得关注的新增公开信息，请如实写“当日暂无重大新增公开动态”，绝不凑数。
6. 输出纯 Markdown（不要用 ```markdown 代码块包裹全文），语言精炼专业，适合在飞书卡片中快速阅读。"""


def build_user_prompt(
    report_date: str,
    items: list[NewsItem],
    recent_headlines: list[str],
    *,
    gemini_live_search: bool = False,
) -> str:
    lines: list[str] = [
        f"请生成 **{report_date}**（北京时间）的《国产芯片与大模型当日情报日报》。",
        "",
        "请严格按照以下 Markdown 模板输出（标题层级与分区保持一致）：",
        "",
        f"# 国产芯片与大模型当日情报日报（{report_date}）",
        "",
        "## 今日核心速览",
        "- 用 3～5 条要点提炼今日最值得关注的重磅进展，每条控制在 1～2 句话并给出简明判断。",
        "",
        "## 一、国产芯片与算力生态",
        "- 覆盖华为昇腾（Ascend/CANN/MindIE）、昆仑芯、寒武纪、海光、沐曦（MetaX）、摩尔线程（Moore Threads）、壁仞、燧原、天数智芯、平头哥等的技术发布、算力集群、推理/训练框架开源适配（vLLM/SGLang/PyTorch 等）以及制造封装/存储供应链。",
        "",
        "## 二、国产大模型动态",
        "- 覆盖 DeepSeek、通义千问（Qwen）、豆包/火山引擎（Seed）、智谱（GLM）、月之暗面（Kimi）、MiniMax、阶跃星辰、混元、文心、讯飞星火、书生（InternLM）等的新模型发布、开源更新、论文评测、API 价格及多模态能力。",
        "",
        "## 三、市场反馈与商业化落地",
        "- 覆盖开发者与社区实测评价（性能、生态兼容性、迁移成本、性价比）、云厂商接入、政企/互联网招标采购订单、行业分析师与二级市场观点。",
        "",
        "## 四、上市进程与资本动态",
        "- 覆盖国产芯片与大模型企业的 IPO 辅导、科创板/港股递表与审核进展、新一轮融资与估值变化、财报业绩、并购与关键高管变动。",
        "",
        "## 五、外部消息与政策动向",
        "- 覆盖出口管制、产业政策、海外巨头与国际媒体动态对国产芯片和模型阵营的直接影响。",
        "",
        "## 观察与趋势小结",
        "- 用 2～3 句话总结今日信号背后的行业趋势或值得持续跟踪的看点。",
    ]

    if gemini_live_search:
        lines.extend(
            [
                "",
                "【联网检索要求】你已开启 Google Search 联网能力。除下方预抓取的候选素材外，请主动联网检索今日及过去 24 小时内（围绕 "
                f"{report_date}）国产 AI 芯片（昇腾、昆仑芯、寒武纪、海光、摩尔线程、沐曦、壁仞、燧原等）与国产大模型（DeepSeek、Qwen、豆包、智谱、Kimi、MiniMax、阶跃星辰等）在技术、外部消息、市场反馈与上市/融资进程方面的最新动态，与候选素材交叉核验、去重后汇总。",
            ]
        )

    if recent_headlines:
        lines.extend(
            [
                "",
                "【近几日已报道要点（供去重参考，无实质新进展请勿重复）】",
            ]
        )
        for h in recent_headlines[:30]:
            lines.append(f"- {h}")

    lines.extend(["", f"【预抓取候选资讯列表（共 {len(items)} 条）】"])
    if not items:
        lines.append("（预抓取阶段未获取到新条目，请基于联网检索结果如实整理；若无新消息请如实说明。）")
    else:
        for idx, item in enumerate(items, start=1):
            pub = item.published_at[:16].replace("T", " ") + " UTC" if item.published_at else "未知时间"
            snippet = f" | 摘要: {item.snippet}" if item.snippet else ""
            lines.append(
                f"{idx}. [{item.category}] {item.title} | 来源: {item.source} | 时间: {pub} | URL: {item.url}{snippet}"
            )

    return "\n".join(lines)


def resolve_provider() -> str:
    provider = os.environ.get("LLM_PROVIDER", "auto").strip().lower()
    if provider in {"gemini", "openai"}:
        return provider
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return "gemini"
    if os.environ.get("OPENAI_API_KEY", "").strip():
        return "openai"
    raise RuntimeError(
        "未检测到可用的大模型 API Key。请配置 GEMINI_API_KEY 或 OPENAI_API_KEY（或在测试时使用 --no-llm）。"
    )


def infer_openai_model(base_url: str, explicit_model: str) -> str:
    if explicit_model.strip():
        return explicit_model.strip()
    lower = base_url.lower()
    if "deepseek" in lower:
        return "deepseek-chat"
    if "dashscope" in lower:
        return "qwen-plus"
    if "bigmodel.cn" in lower:
        return "glm-4-plus"
    if "moonshot" in lower:
        return "moonshot-v1-32k"
    return "gpt-4o-mini"


def call_gemini(
    system_prompt: str,
    user_prompt: str,
    *,
    api_key: str,
    model: str = "gemini-2.5-flash",
    enable_search: bool = True,
) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": api_key}

    def _request(with_search: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.3,
                "maxOutputTokens": 8192,
            },
        }
        if with_search:
            payload["tools"] = [{"google_search": {}}]
        return http_post_json(url, payload, headers=headers, timeout=120)

    try:
        data = _request(enable_search)
    except HttpRequestError as exc:
        if enable_search and exc.status_code == 400:
            logger.warning(
                "Gemini request with google_search failed (400), retrying without search tool: %s",
                exc,
            )
            data = _request(False)
        else:
            raise

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {data}")

    parts = candidates[0].get("content", {}).get("parts", [])
    text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
    if not text:
        raise RuntimeError(f"Gemini returned empty text content: {data}")
    return _strip_markdown_fence(text)


def call_openai_compatible(
    system_prompt: str,
    user_prompt: str,
    *,
    api_key: str,
    base_url: str = "",
    model: str = "",
) -> str:
    resolved_base = (base_url or "https://api.openai.com/v1").rstrip("/")
    resolved_model = infer_openai_model(resolved_base, model)
    url = f"{resolved_base}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"}
    payload = {
        "model": resolved_model,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    logger.info("Calling OpenAI-compatible API: %s (model=%s)", resolved_base, resolved_model)
    data = http_post_json(url, payload, headers=headers, timeout=120)
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"OpenAI-compatible API returned no choices: {data}")
    content = (choices[0].get("message", {}).get("content") or "").strip()
    if not content:
        raise RuntimeError(f"OpenAI-compatible API returned empty content: {data}")
    return _strip_markdown_fence(content)


def _strip_markdown_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```markdown"):
        cleaned = cleaned[len("```markdown") :].strip()
    elif cleaned.startswith("```md"):
        cleaned = cleaned[len("```md") :].strip()
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:].strip()
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3].strip()
    return cleaned


def build_raw_digest(report_date: str, items: list[NewsItem]) -> str:
    """Fallback digest generator for --no-llm dry-runs."""
    grouped: dict[str, list[NewsItem]] = defaultdict(list)
    for item in items:
        grouped[item.category].append(item)

    section_titles = {
        "chip_tech": "国产芯片技术与新品",
        "chip_capital": "国产芯片上市与资本",
        "chip_market": "国产算力市场与供应链",
        "model_tech": "国产大模型发布与技术",
        "model_market": "国产大模型资本与市场反馈",
        "global_chip": "海外视角：国产芯片",
        "global_model": "海外视角：国产大模型",
        "oss_release": "开源仓库最新 Release",
        "media_rss": "行业媒体动态",
        "community_feedback": "社区讨论与反馈",
        "web_search": "全网检索补充",
    }

    lines = [
        f"# 国产芯片与大模型当日情报日报（{report_date}）",
        "",
        f"> 注：当前为 `--no-llm` 原始聚合模式，共收录去重后资讯 **{len(items)}** 条。",
        "",
    ]

    if not items:
        lines.append("当日未抓取到新的公开资讯。")
        return "\n".join(lines)

    for cat, cat_items in grouped.items():
        lines.append(f"## {section_titles.get(cat, cat)}")
        for item in cat_items[:12]:
            lines.append(f"- **{item.title}**（{item.source}） [原文]({item.url})")
        lines.append("")

    return "\n".join(lines).strip()


def summarize_report(
    report_date: str,
    items: list[NewsItem],
    recent_headlines: list[str],
    *,
    no_llm: bool = False,
) -> tuple[str, str]:
    if no_llm:
        return build_raw_digest(report_date, items), "raw-digest"

    provider = resolve_provider()
    if provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("LLM_PROVIDER=gemini 但未设置 GEMINI_API_KEY。")
        model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        enable_search = os.environ.get("GEMINI_ENABLE_SEARCH", "true").strip().lower() not in {
            "0",
            "false",
            "no",
        }
        user_prompt = build_user_prompt(
            report_date,
            items,
            recent_headlines,
            gemini_live_search=enable_search,
        )
        logger.info("Generating report via Gemini (model=%s, search=%s)", model, enable_search)
        report = call_gemini(
            SYSTEM_PROMPT,
            user_prompt,
            api_key=api_key,
            model=model,
            enable_search=enable_search,
        )
        return report, f"gemini:{model}"

    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("LLM_PROVIDER=openai 但未设置 OPENAI_API_KEY。")
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip()
    model = os.environ.get("OPENAI_MODEL", "").strip()
    user_prompt = build_user_prompt(
        report_date,
        items,
        recent_headlines,
        gemini_live_search=False,
    )
    report = call_openai_compatible(
        SYSTEM_PROMPT,
        user_prompt,
        api_key=api_key,
        base_url=base_url,
        model=model,
    )
    resolved_model = infer_openai_model(base_url or "https://api.openai.com/v1", model)
    return report, f"openai:{resolved_model}"
