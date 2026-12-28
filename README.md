# 国产芯片与大模型每日情报日报（GitHub Actions → 飞书群机器人）

基于 GitHub Actions 的自动化行业情报系统，内置两条独立工作流：

1. **《国产芯片与大模型每日情报日报》**（`daily-cn-ai-report.yml`）：每天北京时间 **11:12** 触发（运行约 3 分钟，**11:15 左右送达**），归档至 `reports/YYYY-MM-DD.md`。
2. **《昆仑芯每周情报周报》**（`weekly-kunlunxin-report.yml`）：**每周一**北京时间 **16:56** 触发（运行约 3 分钟，**17:00 左右送达**），全维度汇总过去 7 天昆仑芯在硬件集群、软件栈与开源 PR/Issue、商业招投标、资本与市场声量等方面的全部动态，归档至 `reports/kunlunxin-weekly/YYYY-MM-DD.md`。

## 核心特性

- **多源资讯聚合**：自动抓取 Google News 中英文专题 RSS、科技媒体 RSS、GitHub 开源项目 Release（支持可选接入 Tavily / 博查搜索 API 增强）。
- **双大模型后端自动适配**：
  - **Gemini API**（推荐）：默认开启原生 `google_search` 联网检索，将实时搜索与预抓取素材交叉核验、汇总。
  - **OpenAI 兼容接口**：支持 DeepSeek、通义千问（DashScope）、豆包（火山方舟）、智谱、OpenAI 等任意 OpenAI 兼容服务。
- **跨天自动去重**：自动读取 `reports/` 下最近 3 天归档日报中的链接与要点，避免连续多日重复推送同一旧闻。
- **飞书卡片推送**：支持飞书自定义机器人 **Card JSON 2.0** 交互式卡片、**签名校验（HMAC-SHA256）**、**自定义关键词**、超长内容自动分片推送，并附带 GitHub 完整归档链接。

---

## 快速上手（3 步部署）

### 第 1 步：推送代码到你的 GitHub 仓库

在 GitHub 新建一个仓库（私有或公开均可），将本项目推送上去：

```bash
git init
git add .
git commit -m "feat: init daily CN AI chips & models report action"
git branch -M main
git remote add origin git@github.com:<你的用户名>/<你的仓库名>.git
git push -u origin main
```

### 第 2 步：在飞书群创建自定义机器人

1. 打开目标飞书群 → **设置** → **群机器人** → **添加机器人** → **自定义机器人**。
2. 复制生成的 **Webhook 地址**（`https://open.feishu.cn/open-apis/bot/v2/hook/...`）。
3. 建议开启**签名校验**，并保存对应的 **Secret**（如果使用自定义关键词，记下关键词即可）。

### 第 3 步：在 GitHub 仓库配置 Secrets / Variables

进入仓库 **Settings → Secrets and variables → Actions**：

#### 必填 Secrets（`Repository secrets`）

| 名称 | 说明 |
| --- | --- |
| `FEISHU_WEBHOOK_URL` | 飞书群自定义机器人 Webhook 地址 |
| `GEMINI_API_KEY` **或** `OPENAI_API_KEY` | 大模型 API Key（二选一即可；两者都填时默认优先使用 Gemini） |

#### 可选 Secrets

| 名称 | 说明 |
| --- | --- |
| `FEISHU_WEBHOOK_SECRET` | 飞书机器人 1 的签名校验密钥（如未开启签名校验可留空） |
| `FEISHU_WEBHOOK_URL_2` | 第二个飞书群机器人的 Webhook 地址（还支持 `_3`；或者直接在 `FEISHU_WEBHOOK_URL` 中用英文逗号 `,` / 换行分隔多个无签名的 Webhook） |
| `FEISHU_WEBHOOK_SECRET_2` | 第二个飞书机器人的签名校验密钥（可选，与 `_2` 独立配对） |
| `TAVILY_API_KEY` | 可选：Tavily 新闻搜索 API Key，用于进一步丰富搜索源 |
| `BOCHA_API_KEY` | 可选：博查（Bocha）中文联网搜索 API Key |

#### 可选 Variables（`Repository variables`）

| 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | 可选 `auto` / `gemini` / `openai` |
| `GEMINI_MODEL` | `auto` | 默认 `auto`：每次运行自动查询当前 API Key 可用的全部 Gemini 模型，按代际、能力档位、稳定性与上下文窗口综合评分优选；也可手动指定具体模型名 |
| `GEMINI_ENABLE_SEARCH` | `true` | 是否启用 Gemini 原生 Google Search 联网检索 |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容接口地址（如 DeepSeek：`https://api.deepseek.com/v1`；通义千问：`https://dashscope.aliyuncs.com/compatible-mode/v1`） |
| `OPENAI_MODEL` | 自动推断 | 指定模型名（如 `deepseek-chat`、`qwen-plus`、`gpt-4o-mini`） |
| `FEISHU_KEYWORD` | 空 | 如果飞书机器人使用关键词安全校验，填入该关键词 |

### 手动试跑验证

配置完成后，进入 GitHub 仓库的 **Actions → Daily Domestic AI Chips & Models Report → Run workflow**：
- 可勾选 / 填写 `dry_run: true` 先在 GitHub Step Summary 和 Artifacts 中预览报告内容；
- 确认无误后将 `dry_run` 保持 `false` 运行一次，即可在飞书群收到当日卡片！

---

## 准点 11:15 触发方案（彻底绕开 GitHub `schedule` 队列延迟）

GitHub 自带的 `on: schedule` 定时队列在高负载时可能延迟数小时（工作流已内置 `--allowed-hours 10-15` 时段守卫，杜绝延迟到深夜/凌晨 0 点误推）。推荐使用外部免费云定时在 **北京时间 11:12** 调用零延迟的 `workflow_dispatch` 接口（运行约 3 分钟，**11:15 左右准时送达飞书**）：

### 1. 生成最小权限 GitHub Fine-Grained PAT（30 秒）
1. 打开 https://github.com/settings/personal-access-tokens/new
2. **Repository access** 选择 **Only select repositories** → 勾选 `Tarrei/cn-ai-daily-report`
3. **Permissions → Repository permissions** 将 **Actions** 设为 **Read and write**（其余保持默认），点击生成并复制 Token。

### 2. 配置免费外部云定时（三选一）

- **方式 A：cron-job.org（纯网页配置，最省事）**
  1. 登录 https://console.cron-job.org → **Create Cronjob**
  2. **URL**：`https://api.github.com/repos/Tarrei/cn-ai-daily-report/actions/workflows/daily-cn-ai-report.yml/dispatches`
  3. **Execution schedule**：时区选 `Asia/Shanghai`，每天 **`11:12`**
  4. 切到 **Advanced** 页签：
     - **Request method**：`POST`
     - **Headers** 添加 4 项：
       - `Authorization`: `Bearer <你的 Fine-Grained PAT>`
       - `Accept`: `application/vnd.github+json`
       - `X-GitHub-Api-Version`: `2022-11-28`
       - `Content-Type`: `application/json`
     - **Request body**：`{"ref":"main","inputs":{"skip_if_exists":"true"}}`
  5. 点击 **TEST RUN** 返回 `204 No Content` 即代表配置成功，保存即可。

- **方式 B：Cloudflare Workers Cron（仓库已附带现成代码）**
  - 代码位于 `triggers/cloudflare-worker/`（已配好 `12 3 * * *` 与 `25 3 * * *` 双幂等触发），配置 Worker Secret `GITHUB_PAT` 部署即可。

- **方式 C：Google Apps Script / 常开服务器 crontab**
  - 现成脚本见 `triggers/google-apps-script.js` 与 `triggers/dispatch.sh`。

---

## 本地调试

项目基于 **Python 3.9+ 纯标准库实现（零第三方依赖）**，无需安装任何 pip 包即可直接运行：

```bash
# 仅验证抓取与格式（无需任何 API Key，也不推送飞书）
python3 -m src.main --dry-run --no-llm

# 使用真实 LLM 生成并本地预览（不推送飞书）
export GEMINI_API_KEY="your-key"
python3 -m src.main --dry-run

# 运行单元测试
python3 -m unittest discover -s tests -v
```

## 自定义监控范围

编辑 `config/topics.json` 即可随时增删：
- 关注的国产芯片厂商 / 型号与大模型检索词（`google_news_queries`）
- 补充行业 RSS 源（`rss_feeds`）
- 关注的 GitHub 开源仓库 Release（`github_repos`）
