/**
 * Google Apps Script（免注册第三方平台，精确锁定每天早上 11:15 左右送达）
 *
 * 使用步骤：
 * 1. 打开 https://script.google.com 粘贴本文件代码并保存；
 * 2. 左侧「项目设置 (Project Settings)」->「脚本属性 (Script Properties)」确保已配置：
 *    属性：GITHUB_PAT   值：<你的 Fine-Grained GitHub Token>
 * 3. 左侧「触发器 (Triggers)」-> 配置触发器：
 *    - 运行函数：triggerDailyReport
 *    - 事件来源：时间驱动 -> 分钟定时器 -> 每 5 分钟
 *    （脚本会在每天北京时间 11:12~11:30 窗口内首次命中的时刻触发一次 GitHub Action，跑约 3 分钟后 11:15 左右送达飞书；其余时段 2 毫秒直接返回，当天触发成功后记录 LAST_DISPATCH_DATE 绝不重复调用）
 */
function triggerDailyReport() {
  const now = new Date();
  const dateStr = Utilities.formatDate(now, "Asia/Shanghai", "yyyy-MM-dd");
  const hm = Utilities.formatDate(now, "Asia/Shanghai", "HH:mm");

  // 仅在北京时间 11:12 ~ 11:30 窗口内触发（运行约 3 分钟，11:15 左右送达飞书）
  if (hm < "11:12" || hm > "11:30") {
    return;
  }

  const props = PropertiesService.getScriptProperties();
  if (props.getProperty("LAST_DISPATCH_DATE") === dateStr) {
    return;
  }

  const token = props.getProperty("GITHUB_PAT");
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
  props.setProperty("LAST_DISPATCH_DATE", dateStr);
  Logger.log("已成功触发 daily-cn-ai-report.yml (HTTP 204) on " + dateStr + " " + hm);
}
