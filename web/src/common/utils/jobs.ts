export const JOB_STATUSES: Record<string, string> = { queued: "排队中", running: "执行中", waiting_human: "等待人工", succeeded: "已完成", failed: "失败", cancelled: "已取消" }
export const JOB_KINDS: Record<string, string> = { crawl_incremental: "增量采集", crawl_backfill: "历史回补", crawl_details: "补全正文", crawl_sample: "样本采集", browser_login: "浏览器登录", analyze_news: "逐条分析", build_daily_report: "日报生成" }
