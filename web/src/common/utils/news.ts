const dateFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit"
})
const timeFormatter = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false
})
const sourceNames: Record<string, string> = {
  wallstreetcn: "华尔街见闻",
  cls: "财联社",
  jin10: "金十头条"
}

export function shanghaiDate(value: string | Date = new Date()): string {
  return dateFormatter.format(typeof value === "string" ? new Date(value) : value)
}

export function shanghaiTime(value: string): string {
  return timeFormatter.format(new Date(value))
}

export function sourceName(source: string): string {
  return sourceNames[source] ?? source
}

export function isCalendarDate(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false
  const parsed = new Date(`${value}T00:00:00Z`)
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value
}

export const NEWS_SOURCES = ["wallstreetcn", "jin10", "cls"] as const
export const NEWS_CATEGORIES: Record<string, string> = { macro: "宏观经济", markets: "金融市场", policy: "政策监管", crypto: "加密资产", business: "商业事件", other: "其他" }
export function categoryName(category?: string | null): string {
  return category ? (NEWS_CATEGORIES[category] ?? category) : "未分类"
}
export function safeNewsUrl(value: string): string | undefined {
  try {
    const url = new URL(value)
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : undefined
  } catch {
    return undefined
  }
}
export function yesterdayShanghai(): string {
  const day = new Date(`${shanghaiDate()}T00:00:00+08:00`)
  day.setTime(day.getTime() - 86400000)
  return shanghaiDate(day)
}
