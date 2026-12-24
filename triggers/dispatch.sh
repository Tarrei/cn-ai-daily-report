#!/usr/bin/env bash
# 本地验证或常开服务器 crontab 准点触发脚本
# 用法：GITHUB_PAT="github_pat_xxx" ./triggers/dispatch.sh [skip_if_exists:true|false]
set -euo pipefail

if [ -z "${GITHUB_PAT:-}" ]; then
  echo "Error: 请先设置环境变量 GITHUB_PAT（仅需仓库 Actions: Read and write 权限）" >&2
  exit 1
fi

SKIP_IF_EXISTS="${1:-true}"

HTTP_CODE=$(curl -sS -o /tmp/gh_dispatch_resp.txt -w "%{http_code}" -X POST \
  "https://api.github.com/repos/Tarrei/cn-ai-daily-report/actions/workflows/daily-cn-ai-report.yml/dispatches" \
  -H "Authorization: Bearer ${GITHUB_PAT}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  -H "Content-Type: application/json" \
  -d "{\"ref\":\"main\",\"inputs\":{\"skip_if_exists\":\"${SKIP_IF_EXISTS}\"}}")

if [ "$HTTP_CODE" = "204" ]; then
  echo "成功触发 GitHub Actions workflow_dispatch (HTTP 204)！"
  rm -f /tmp/gh_dispatch_resp.txt
else
  echo "触发失败 (HTTP ${HTTP_CODE}):" >&2
  cat /tmp/gh_dispatch_resp.txt >&2
  exit 1
fi
