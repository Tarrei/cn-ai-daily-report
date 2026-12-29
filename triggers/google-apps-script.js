/**
 * Google Apps Script（同时准点调度两条 GitHub Actions 工作流）：
 * 1. 每天早上 10:15 左右送达：国产芯片与大模型每日情报日报（daily-cn-ai-report.yml，10:12~10:30 窗口触发）
 * 2. 每周一下午 17:00 左右送达：昆仑芯每周情报周报（weekly-kunlunxin-report.yml，周一 16:56~17:15 窗口触发）
 *
 * 触发器设置：时间驱动 -> 分钟定时器 -> 每 5 分钟，运行函数：triggerDailyReport
 */
function dispatchGithubWorkflow_(token, workflowFile) {
  const url =
    "https://api.github.com/repos/Tarrei/cn-ai-daily-report/actions/workflows/" +
    workflowFile +
    "/dispatches";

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
    throw new Error(
      "GitHub dispatch 失败 [" + workflowFile + "] (" + code + "): " + resp.getContentText()
    );
  }
}

function triggerDailyReport() {
  const now = new Date();
  const dateStr = Utilities.formatDate(now, "Asia/Shanghai", "yyyy-MM-dd");
  const hm = Utilities.formatDate(now, "Asia/Shanghai", "HH:mm");
  // ISO 星期：1 = 周一 ... 7 = 周日
  const isoDay = Utilities.formatDate(now, "Asia/Shanghai", "u");

  const inDailyWindow = hm >= "10:12" && hm <= "10:30";
  const inWeeklyKlxWindow = isoDay === "1" && hm >= "16:56" && hm <= "17:15";

  if (!inDailyWindow && !inWeeklyKlxWindow) {
    return;
  }

  const props = PropertiesService.getScriptProperties();
  const token = props.getProperty("GITHUB_PAT");
  if (!token) {
    throw new Error("请先在项目设置 -> 脚本属性中配置 GITHUB_PAT");
  }

  // 1. 每日 10:15 全行业日报
  if (inDailyWindow && props.getProperty("LAST_DISPATCH_DATE") !== dateStr) {
    dispatchGithubWorkflow_(token, "daily-cn-ai-report.yml");
    props.setProperty("LAST_DISPATCH_DATE", dateStr);
    Logger.log("已触发 daily-cn-ai-report.yml on " + dateStr + " " + hm);
  }

  // 2. 每周一 17:00 昆仑芯情报周报
  if (inWeeklyKlxWindow && props.getProperty("LAST_KLX_WEEKLY_DISPATCH_DATE") !== dateStr) {
    dispatchGithubWorkflow_(token, "weekly-kunlunxin-report.yml");
    props.setProperty("LAST_KLX_WEEKLY_DISPATCH_DATE", dateStr);
    Logger.log("已触发 weekly-kunlunxin-report.yml on " + dateStr + " " + hm);
  }
}
