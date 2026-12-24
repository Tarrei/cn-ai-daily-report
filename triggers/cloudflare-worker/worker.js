// Cloudflare Worker：准点触发 GitHub Actions workflow_dispatch（零延迟）
// 环境变量（Worker Secret）：GITHUB_PAT（仅需 Tarrei/cn-ai-daily-report 仓库的 Actions: Read and write 权限）

const GITHUB_OWNER = "Tarrei";
const GITHUB_REPO = "cn-ai-daily-report";
const WORKFLOW_FILE = "daily-cn-ai-report.yml";
const TARGET_BRANCH = "main";

async function triggerWorkflow(env) {
  if (!env.GITHUB_PAT) {
    throw new Error("Missing GITHUB_PAT secret in Cloudflare Worker");
  }
  const url = `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/actions/workflows/${WORKFLOW_FILE}/dispatches`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${env.GITHUB_PAT}`,
      "Accept": "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
      "User-Agent": "cn-ai-daily-report-cf-cron",
    },
    body: JSON.stringify({
      ref: TARGET_BRANCH,
      inputs: {
        skip_if_exists: "true",
      },
    }),
  });

  if (resp.status !== 204) {
    const body = await resp.text();
    throw new Error(`GitHub dispatch failed (${resp.status}): ${body}`);
  }
  return "Dispatched daily-cn-ai-report.yml (HTTP 204)";
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(triggerWorkflow(env));
  },
  async fetch(request, env) {
    // 为安全起见，HTTP 访问仅返回健康状态；实际触发由 Cloudflare Cron 执行
    return new Response("cn-ai-daily-report cron worker is active.", { status: 200 });
  },
};
