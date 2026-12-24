/**
 * Google Apps Script（免注册第三方平台，直接用 Google 账号即可 24 小时云端准点触发）
 *
 * 使用步骤：
 * 1. 打开 https://script.google.com 新建项目，粘贴本文件代码并保存；
 * 2. 左侧「项目设置 (Project Settings)」->「脚本属性 (Script Properties)」添加：
 *    属性：GITHUB_PAT   值：<你的 Fine-Grained GitHub Token>
 * 3. 左侧「触发器 (Triggers)」->「添加触发器」：
 *    - 运行函数：triggerDailyReport
 *    - 事件来源：时间驱动 -> 日定时器 -> 下午 4 点至 5 点（或用 ScriptApp.newTrigger 精确指定 16:56）
 */
function triggerDailyReport() {
  const token = PropertiesService.getScriptProperties().getProperty("GITHUB_PAT");
  if (!token) {
    throw new Error("请先在项目设置 -> 脚本属性中配置 GITHUB_PAT");
  }

  const url =
    "https://api.github.com/repos/Tarrei/cn-ai-daily-report/actions/workflows/daily-cn-ai-report.yml/dispatches";

  const resp = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    payload: JSON.stringify({
      ref: "main",
      inputs: {
        skip_if_exists: "true",
      },
    }),
    muteHttpExceptions: true,
  });

  const code = resp.getResponseCode();
  if (code !== 204) {
    throw new Error("GitHub dispatch 失败 (" + code + "): " + resp.getContentText());
  }
  Logger.log("已成功触发 daily-cn-ai-report.yml (HTTP 204)");
}
