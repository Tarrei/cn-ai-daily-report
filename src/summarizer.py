from __future__ import annotations

import logging
import os
import re
from collections import defaultdict
from typing import Any

from src.collector import NewsItem
from src.http_client import HttpRequestError, http_get_json, http_post_json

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


DEFAULT_GEMINI_MODEL = "auto"
GEMINI_STATIC_FALLBACK_MODELS = [
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
]

EXCLUDED_GEMINI_KEYWORDS = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "audio",
    "live",
    "robotics",
    "computer-use",
    "aqa",
    "bisect",
    "learnlm",
    "gemma",
    "nano",
    "vision",
    "image",
    "deep-research",
)


def _parse_gemini_version(model_name: str) -> float:
    match = re.search(r"gemini-(\d+(?:\.\d+)?)", model_name.lower())
    if not match:
        return 0.0
    try:
        return float(match.group(1))
    except ValueError:
        return 0.0


def score_gemini_model(entry: dict[str, Any]) -> tuple[float, str]:
    """Comprehensively score an eligible Gemini model for daily report generation.

    Factors:
    1. Generation / version number (e.g. Gemini 4 > 3.5 > 3.0 > 2.5)
    2. Capability & efficiency tier (balanced frontier > heavy reasoning > fast/lite)
    3. Release stability (GA > latest alias > preview > exp/experimental)
    4. Input/output token limits from API metadata
    """
    name = (entry.get("name") or "").removeprefix("models/")
    lower = name.lower()
    version = _parse_gemini_version(lower)

    score = version * 100.0
    reasons = [f"v{version:g}"]

    # Tier preference for daily multi-source news synthesis
    if "neon" in lower:
        score += 35.0
        reasons.append("tier:neon")
    elif "carbon" in lower:
        score += 32.0
        reasons.append("tier:carbon")
    elif "hydrogen" in lower:
        score += 28.0
        reasons.append("tier:hydrogen")
    elif "pro" in lower:
        score += 26.0
        reasons.append("tier:pro")
    elif "flash-lite" in lower or "lite" in lower:
        score += 18.0
        reasons.append("tier:flash-lite")
    elif "flash" in lower:
        score += 24.0
        reasons.append("tier:flash")
    elif "argon" in lower:
        score += 15.0
        reasons.append("tier:argon")

    # Stability preference
    if "exp" in lower or "experimental" in lower:
        score -= 18.0
        reasons.append("exp")
    elif "preview" in lower:
        score -= 6.0
        reasons.append("preview")
    elif "latest" in lower:
        score += 2.0
        reasons.append("latest")
    else:
        score += 6.0
        reasons.append("ga")

    # Deprioritize pinned dated snapshots (e.g. -001, -05-20) when unpinned GA exists
    if re.search(r"-\d{2}-\d{2}$|-\d{3}$", lower):
        score -= 4.0
        reasons.append("snapshot")

    # Context & output capacity from live model metadata
    input_limit = int(entry.get("inputTokenLimit") or 0)
    output_limit = int(entry.get("outputTokenLimit") or 0)
    if input_limit >= 1_000_000:
        score += 8.0
    elif input_limit >= 128_000:
        score += 4.0
    if output_limit >= 8192:
        score += 4.0

    return score, ",".join(reasons)


def discover_and_rank_gemini_models(
    api_key: str,
) -> tuple[list[tuple[str, float, str]], dict[str, int]]:
    """Query live Gemini /v1beta/models endpoint and rank eligible models."""
    headers = {"x-goog-api-key": api_key}
    raw_models: list[dict[str, Any]] = []
    page_token = ""

    for _ in range(5):
        url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=100"
        if page_token:
            url += f"&pageToken={page_token}"
        try:
            data = http_get_json(url, headers=headers, timeout=20)
        except Exception as exc:
            logger.warning("Failed to list available Gemini models: %s", exc)
            break
        raw_models.extend(data.get("models") or [])
        page_token = (data.get("nextPageToken") or "").strip()
        if not page_token:
            break

    ranked: list[tuple[str, float, str]] = []
    output_limits: dict[str, int] = {}
    seen: set[str] = set()
    for entry in raw_models:
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = (entry.get("name") or "").removeprefix("models/").strip()
        lower = name.lower()
        if not name or "gemini" not in lower or name in seen:
            continue
        if any(skip in lower for skip in EXCLUDED_GEMINI_KEYWORDS):
            continue
        seen.add(name)
        score, reason = score_gemini_model(entry)
        ranked.append((name, score, reason))
        out_limit = int(entry.get("outputTokenLimit") or 0)
        if out_limit > 0:
            output_limits[name] = out_limit

    ranked.sort(key=lambda item: (item[1], item[0]), reverse=True)
    return ranked, output_limits


def select_gemini_candidates(
    api_key: str,
    preferred_model: str = "auto",
) -> list[str]:
    """Always query available Gemini models first, then build ranked candidate list."""
    candidates, _ = _select_gemini_candidates_with_limits(api_key, preferred_model)
    return candidates


def _select_gemini_candidates_with_limits(
    api_key: str,
    preferred_model: str = "auto",
) -> tuple[list[str], dict[str, int]]:
    ranked, output_limits = discover_and_rank_gemini_models(api_key)
    if ranked:
        preview = ", ".join(f"{name}({score:.1f}:{reason})" for name, score, reason in ranked[:8])
        logger.info("Discovered %d eligible Gemini models; top ranked: %s", len(ranked), preview)
    else:
        logger.warning("Dynamic Gemini model discovery returned 0 models; falling back to static list.")

    candidates: list[str] = []
    pref = (preferred_model or "").strip()
    available_names = [name for name, _, _ in ranked]

    # If user explicitly pinned a model (not 'auto'), prioritize it first if available (or if discovery failed)
    if pref and pref.lower() != "auto":
        if not available_names or pref in available_names:
            candidates.append(pref)
        else:
            logger.warning(
                "Configured GEMINI_MODEL=%s was not found in available models; using dynamically ranked models instead.",
                pref,
            )

    for name in available_names:
        if name not in candidates:
            candidates.append(name)

    for fallback in GEMINI_STATIC_FALLBACK_MODELS:
        if fallback not in candidates:
            candidates.append(fallback)

    logger.info("Selected Gemini model priority order: %s", candidates[:6])
    return candidates, output_limits


def call_gemini(
    system_prompt: str,
    user_prompt: str,
    *,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    enable_search: bool = True,
) -> tuple[str, str]:
    headers = {"x-goog-api-key": api_key}
    models_to_try, output_limits = _select_gemini_candidates_with_limits(
        api_key, preferred_model=model
    )

    def _request_model(target_model: str, with_search: bool) -> dict[str, Any]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
        # Reasoning models share maxOutputTokens between thinking and final text; give generous headroom
        model_out_limit = output_limits.get(target_model, 32768)
        max_output_tokens = min(max(model_out_limit, 16384), 65536)
        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.3,
                "maxOutputTokens": max_output_tokens,
            },
        }
        if with_search:
            payload["tools"] = [{"google_search": {}}]
        return http_post_json(url, payload, headers=headers, timeout=180)

    def _try_model(target_model: str) -> dict[str, Any]:
        try:
            return _request_model(target_model, enable_search)
        except HttpRequestError as exc:
            if enable_search and exc.status_code == 400:
                logger.warning(
                    "Gemini model %s with google_search failed (400), retrying without search tool: %s",
                    target_model,
                    exc,
                )
                return _request_model(target_model, False)
            raise

    data: dict[str, Any] | None = None
    used_model = ""
    last_err: Exception | None = None

    for candidate in models_to_try[:8]:
        logger.info("Attempting Gemini generation with model=%s (search=%s)", candidate, enable_search)
        try:
            data = _try_model(candidate)
            used_model = candidate
            break
        except HttpRequestError as exc:
            # Automatically fall back to next ranked model on unavailable/unentitled/rate-limited models
            if exc.status_code in {403, 404, 429}:
                last_err = exc
                logger.warning(
                    "Gemini model %s failed with HTTP %d, switching to next ranked model: %s",
                    candidate,
                    exc.status_code,
                    exc,
                )
                continue
            raise

    if data is None:
        if last_err is not None:
            raise last_err
        raise RuntimeError("No available Gemini model succeeded.")

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {data}")

    finish_reason = candidates[0].get("finishReason", "")
    usage = data.get("usageMetadata") or {}
    logger.info(
        "Gemini response completed: model=%s, finishReason=%s, usage=%s",
        used_model,
        finish_reason,
        usage,
    )
    if finish_reason == "MAX_TOKENS":
        logger.warning("Gemini output hit MAX_TOKENS limit on model=%s", used_model)

    parts = candidates[0].get("content", {}).get("parts", [])
    text = "\n".join(
        p.get("text", "")
        for p in parts
        if p.get("text") and not p.get("thought")
    ).strip()
    if not text:
        raise RuntimeError(f"Gemini returned empty text content: {data}")
    return _strip_markdown_fence(text), used_model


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
        model = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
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
        report, used_model = call_gemini(
            SYSTEM_PROMPT,
            user_prompt,
            api_key=api_key,
            model=model,
            enable_search=enable_search,
        )
        return report, f"gemini:{used_model}"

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
