import type { Analysis } from "@/common/apis/news"
import { flushPromises, mount } from "@vue/test-utils"
import ElementPlus, { ElMessage } from "element-plus"
import { setActivePinia } from "pinia"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { createRouter, createWebHashHistory } from "vue-router"
import App from "@/App.vue"
import AnalysisBody from "@/common/components/AnalysisBody.vue"
import { pinia } from "@/pinia"
import { useUserStore } from "@/pinia/stores/user"
import { installPlugins } from "@/plugins"
import { router } from "@/router"
import { deferred } from "../helpers/deferred"

const api = vi.hoisted(() => ({
  requests: [] as { url: string | undefined, method: string | undefined, data: unknown, params: Record<string, unknown> }[],
  withContent: false,
  wait: undefined as ((url: string | undefined, params: Record<string, unknown>) => Promise<void>) | undefined,
  infoExpired: false,
  failure: "",
  missing: "",
  startAt: "2026-11-01T00:00:00+08:00",
  browserMode: null as string | null,
  vncConnections: [] as { url: string, protocols: string[] }[]
}))

vi.mock("@novnc/novnc", () => ({
  default: class {
    constructor(_target: Element, url: string, options: { wsProtocols: string[] }) {
      api.vncConnections.push({ url, protocols: options.wsProtocols })
    }

    disconnect() {}
    addEventListener() {}
  }
}))

vi.mock("@/router/config", async () => {
  const { createMemoryHistory } = await import("vue-router")
  return { DASHBOARD_PATH: "/dashboard", routerConfig: { history: createMemoryHistory(), dynamic: true } }
})

vi.mock("axios", async (importOriginal) => {
  const actual = await importOriginal<typeof import("axios")>()
  actual.default.defaults.adapter = async (config) => {
    api.requests.push({ url: config.url, method: config.method, data: config.data, params: config.params })
    // 响应内容在等待前固定，验证旧导航响应不能覆盖新日期。
    const withContent = api.withContent
    await api.wait?.(config.url, config.params)
    if (api.failure === config.url) throw new Error("服务暂不可用")
    if (api.missing === config.url) {
      throw new actual.AxiosError("尚未发布", "ERR_BAD_REQUEST", config, undefined, {
        data: { code: 404, data: null, message: "尚未发布" },
        status: 404,
        statusText: "Not Found",
        headers: {},
        config
      })
    }
    if (config.url === "users/me" && api.infoExpired) {
      throw new actual.AxiosError("会话过期", "ERR_BAD_REQUEST", config, undefined, {
        data: { code: 401, data: null, message: "会话过期" },
        status: 401,
        statusText: "Unauthorized",
        headers: {},
        config
      })
    }
    let data: unknown
    switch (config.url) {
      case "users/me":
        data = { username: "admin", roles: ["admin"], permissions: [] }
        break
      case "public/calendar":
        data = {
          timezone: "Asia/Shanghai",
          month: config.params.month,
          days: Array.from({ length: new Date(Date.UTC(Number(config.params.month.slice(0, 4)), Number(config.params.month.slice(5, 7)), 0)).getUTCDate() }, (_, index) => ({
            date: `${config.params.month}-${String(index + 1).padStart(2, "0")}`,
            analysis_count: withContent && index === 0 ? 21 : 0,
            report_status: withContent && index === 0 ? "published" : "waiting"
          }))
        }
        break
      case "public/analyses":
        data = {
          items: withContent
            ? [{
                id: "fixture-id",
                source: "cls",
                source_url: "https://www.cls.cn/detail/1",
                published_at: `${config.params.date}T00:00:00Z`,
                generated_at: `${config.params.date}T01:00:00Z`,
                result: { title: `${config.params.date} 第${config.params.page}页分析`, summary: "<img src=x onerror=alert(1)>", key_points: [], impact: [], uncertainties: [], tags: ["市场"] }
              }]
            : [],
          total: withContent ? 21 : 0,
          page: config.params.page,
          page_size: 20
        }
        break
      case "public/analyses/fixture-id":
        data = {
          id: "fixture-id",
          source: "cls",
          source_url: "https://www.cls.cn/detail/1",
          published_at: "2026-11-01T00:00:00Z",
          generated_at: "2026-11-01T01:00:00Z",
          result: { title: "测试分析", summary: "<script>window.injected=true</script>", key_points: ["核心事实"], impact: [], uncertainties: ["尚待确认"], tags: [] }
        }
        break
      case "public/reports/2026-11-01":
        data = {
          id: "report-id",
          report_date: "2026-11-01",
          revision: 1,
          published_at: "2026-11-02T00:00:00Z",
          result: { title: "测试日报", overview: "当日归纳", sections: [{ heading: "市场", items: [{ text: "归并事件", analysis_ids: ["fixture-id"] }] }], risks: ["存在不确定性"] }
        }
        break
      case "admin/status":
        data = { database: true, redis: true, worker_heartbeat: null, checked_at: "2026-11-01T00:00:00Z", worker: { online: false, last_heartbeat_at: null }, ai: { available: true, master_key_ready: false, realtime: { configured: false, verified: false, enabled: false }, daily: { configured: false, verified: false, enabled: false } }, phase: 4, capabilities: { collectors: true, ai: true, rss: true, browser: true }, skills: { "news-analysis": "hash" } }
        break
      case "admin/ai/settings":
        data = {
          realtime: { configured: false, enabled: false, verified: false, has_key: false },
          daily: { configured: false, enabled: false, verified: false, has_key: false }
        }
        break
      case "admin/ai/analyses/progress":
        data = { start_at: config.params.start_at, end_at: new Date().toISOString(), counts: { total: 0, ready: 0, analysed: 0, queued: 0, running: 0, unsubmitted: 0, failed: 0, cancelled: 0, succeeded: 0, missing_content: 0, excluded: 0 } }
        break
      case "admin/ai/news":
        data = []
        break
      case "admin/ai/jobs":
        data = []
        break
      case "admin/sources":
        data = ["wallstreetcn", "cls", "jin10"].map(source => ({ source, enabled: true, adapter_ready: false, backfill_start_at: api.startAt, login_state: source === "jin10" ? "not_configured" : "not_required", last_success_at: null, status_message: "待执行采集验证", counts: { articles: 0, ready: 0, pending: 0, restricted: 0 } }))
        break
      case "admin/jobs":
        data = { items: [], total: 0, page: 1, page_size: 20, counts: { queued: 0, running: 0, waiting_human: 0, succeeded: 0, failed: 0, cancelled: 0 } }
        break
      case "admin/sources/jin10/auth":
        data = { status: "missing", saved_at: null, verified_at: null, last_error: null }
        break
      case "admin/browser/jin10":
        data = api.browserMode ? { session_id: "a".repeat(32), mode: api.browserMode } : null
        break
      case "admin/browser/jin10/ticket":
        data = { ticket: "one-use-test-ticket" }
        break
      case "admin/sources/wallstreetcn":
        {
          const payload: { backfill_start_at: string, enabled: boolean } = JSON.parse(config.data)
          api.startAt = payload.backfill_start_at
          data = { source: "wallstreetcn", enabled: payload.enabled, adapter_ready: false, backfill_start_at: api.startAt, login_state: "not_required", last_success_at: null, status_message: "待执行采集验证", counts: { articles: 0, ready: 0, pending: 0, restricted: 0 } }
        }
        break
      case "admin/settings/backfill":
        if (config.method === "put") {
          const payload: { start_at: string } = JSON.parse(config.data)
          api.startAt = payload.start_at
        }
        data = { start_at: api.startAt }
        break
      default:
        data = config.url?.startsWith("admin/ai/reports/") && config.url.endsWith("/coverage")
          ? { complete: false, analyses: 0, enabled_sources: [], scanned_sources: [], pending_details: 0, restricted_articles: 0, missing_analyses: 0 }
          : {}
    }
    return { data: { code: 0, data, message: "成功" }, status: 200, statusText: "OK", headers: {}, config }
  }
  return actual
})

let wrapper: ReturnType<typeof mount> | undefined

beforeEach(async () => {
  setActivePinia(pinia)
  useUserStore().resetToken()
  api.requests.length = 0
  api.infoExpired = false
  api.withContent = false
  api.wait = undefined
  api.failure = ""
  api.missing = ""
  api.startAt = "2026-11-01T00:00:00+08:00"
  api.browserMode = null
  api.vncConnections.length = 0
  await router.replace("/login")
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  ElMessage.closeAll()
  vi.restoreAllMocks()
})

async function render(path: string) {
  await router.replace(path)
  wrapper = mount(App, { global: { plugins: [pinia, router, ElementPlus, installPlugins] } })
  await flushPromises()
  return wrapper
}

describe("公开阅读与管理 API 页面边界", () => {
  it("匿名首页展示真实空态，不请求身份，也不跳登录", async () => {
    const view = await render("/")
    expect(router.currentRoute.value.path).toBe("/")
    expect(view.text()).toContain("本月暂无已发布分析")
    expect(view.text()).toContain("管理员登录")
    expect(api.requests.map(row => row.url)).toEqual(["public/calendar", "public/analyses"])
    expect(view.text()).toContain("当日暂无已发布分析")
    expect(view.find("a[href='/api/v1/rss/daily.xml']").exists()).toBe(true)
  })

  it("月历选日、分页、日报入口与月份切换保持可分享的阅读日期", async () => {
    api.withContent = true
    const view = await render("/?date=2026-11-01")
    expect(view.findAll(".day-cell")).toHaveLength(30)
    expect(view.get(".day-cell[aria-pressed='true']").attributes("aria-label")).toContain("2026-11-01，21 条分析，日报已发布")
    expect(view.get("a[href='/daily/2026-11-01']").text()).toContain("阅读当日日报")
    expect(view.text()).toContain("2026-11-01 第1页分析")
    expect(view.text()).toContain("<img src=x onerror=alert(1)>")
    expect(view.find(".analysis-card img").exists()).toBe(false)
    await view.findAll("button").find(button => button.text() === "下一页")?.trigger("click")
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ date: "2026-11-01", page: "2" })
    expect(view.text()).toContain("2026-11-01 第2页分析")
    expect(view.findAll("button").find(button => button.text() === "下一页")?.attributes("disabled")).toBeDefined()
    await view.get("button[aria-label^='2026-11-02，']").trigger("click")
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ date: "2026-11-02" })
    expect(view.find("a[href='/daily/2026-11-02']").exists()).toBe(false)
    await view.get("button[aria-label='下个月']").trigger("click")
    await flushPromises()
    expect(router.currentRoute.value.query.date).toBe("2026-12-01")
    expect(view.findAll(".day-cell")).toHaveLength(31)
    expect(api.requests.every(row => row.method === "get")).toBe(true)
  })

  it("标题链接跟随 hash 路由，修饰键保留新标签行为且普通点击仍打开弹窗", async () => {
    api.withContent = true
    const history = createWebHashHistory()
    const hashRouter = createRouter({ history, routes: [{ path: "/analysis/:id", component: { template: "<div />" } }] })
    const resolve = router.resolve.bind(router)
    vi.spyOn(router, "resolve").mockImplementation((...args) => {
      const result = resolve(...args)
      return result.path.startsWith("/analysis/") ? { ...result, href: hashRouter.resolve(result.fullPath).href } : result
    })
    try {
      const view = await render("/?date=2026-11-01")
      const link = view.get(".analysis-card h3 a")
      expect(link.attributes("href")).toBe(hashRouter.resolve("/analysis/fixture-id").href)
      const modified = new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true })
      link.element.dispatchEvent(modified)
      await flushPromises()
      expect(modified.defaultPrevented).toBe(false)
      expect(api.requests.some(row => row.url?.startsWith("public/analyses/"))).toBe(false)
      await link.trigger("click")
      await flushPromises()
      expect(api.requests.some(row => row.url?.startsWith("public/analyses/"))).toBe(true)
    } finally {
      history.destroy()
    }
  })

  it("快速选日后晚到的旧数据不覆盖当前选择", async () => {
    api.withContent = true
    const gate = deferred<void>()
    api.wait = async (url, params) => {
      if (url === "public/analyses" && params.date === "2026-11-01") await gate.promise
    }
    const view = await render("/?date=2026-11-01")
    await view.get("button[aria-label^='2026-11-02，']").trigger("click")
    await flushPromises()
    expect(view.text()).toContain("2026-11-02 第1页分析")
    gate.resolve()
    await flushPromises()
    expect(view.text()).not.toContain("2026-11-01 第1页分析")
  })

  it("当日列表故障单独报告并可重试，不误当空态", async () => {
    api.failure = "public/analyses"
    const view = await render("/?date=2026-11-01")
    expect(view.text()).toContain("当日分析暂不可用")
    expect(view.text()).not.toContain("当日暂无已发布分析")
    api.failure = ""
    await view.findAll("button").find(button => button.text() === "重试当日分析")?.trigger("click")
    await flushPromises()
    expect(view.text()).toContain("当日暂无已发布分析")
  })

  it("匿名管理入口保留回跳且不请求管理数据", async () => {
    await router.push("/admin")
    expect(router.currentRoute.value.path).toBe("/login")
    expect(router.currentRoute.value.query.redirect).toBe("/admin/sources")
    expect(api.requests).toHaveLength(0)
  })

  it("过期 Token 清理后仍可阅读公开首页", async () => {
    useUserStore().setToken("expired-token")
    api.infoExpired = true
    const view = await render("/")
    expect(useUserStore().token).toBe("")
    expect(router.currentRoute.value.path).toBe("/")
    expect(view.text()).toContain("本月暂无已发布分析")
    expect(api.requests.some(row => row.url === "auth/logout")).toBe(false)
  })

  it("事件集合展示关键词与各原包，模型HTML和危险链接仍不可执行", () => {
    const item: Analysis = {
      id: "one",
      source: "cls",
      source_url: "https://www.cls.cn/detail/1",
      published_at: "2026-11-01T00:00:00Z",
      generated_at: "2026-11-01T01:00:00Z",
      result: { title: "同一事件", summary: "摘要", key_points: ["事实"], impact: [], uncertainties: [], tags: [], keywords: ["央行", "利率", "调整"] }
    }
    const second: Analysis = { ...item, id: "two", source: "jin10", source_url: "javascript:alert(1)", result: { ...item.result, summary: "<img src=x onerror=alert(1)>" } }
    const view = mount(AnalysisBody, { props: { analysis: { ...item, packages: [item, second] } } })
    expect(view.text()).toContain("央行 · 利率 · 调整")
    expect(view.findAll("details")).toHaveLength(2)
    expect(view.text()).toContain("财联社")
    expect(view.text()).toContain("金十")
    expect(view.text()).toContain(second.result.summary)
    expect(view.find("img").exists()).toBe(false)
    expect(view.find("a[href^='javascript:']").exists()).toBe(false)
    view.unmount()
  })

  it("公开分析以纯文本呈现，日报保留逐条引用入口", async () => {
    const view = await render("/analysis/fixture-id")
    expect(view.text()).toContain("测试分析")
    expect(view.text()).toContain("<script>window.injected=true</script>")
    expect(view.find("article script").exists()).toBe(false)
    expect(view.get("a[target='_blank']").attributes("rel")).toBe("noopener noreferrer")
    await router.push("/daily/2026-11-01")
    await flushPromises()
    expect(view.text()).toContain("测试日报")
    expect(view.get("a[href='/analysis/fixture-id']").text()).toBe("[分析 1]")
    expect(api.requests.some(row => row.url === "users/me")).toBe(false)
  })

  it("阅读页区分未发布与网络故障，重试恢复且保留当日返回入口", async () => {
    api.failure = "public/analyses/fixture-id"
    const view = await render("/analysis/fixture-id")
    expect(view.text()).toContain("内容暂不可用")
    expect(view.text()).not.toContain("暂无已发布内容")
    api.failure = ""
    await view.findAll("button").find(button => button.text() === "重试读取")?.trigger("click")
    await flushPromises()
    expect(view.get("a[href='/?date=2026-11-01']").text()).toContain("返回当日日历")
    expect(view.text()).toContain("可能影响")
    expect(view.text()).toContain("不确定性")
    expect(view.text()).toContain("UTC+8")
    api.missing = "public/reports/2026-11-02"
    await router.push("/daily/2026-11-02")
    await flushPromises()
    expect(view.text()).toContain("暂无已发布内容")
    expect(view.findAll("button").some(button => button.text() === "重试读取")).toBe(false)
  })

  it("读取失败显示故障而非伪造空新闻，重试可恢复", async () => {
    api.failure = "public/calendar"
    const view = await render("/")
    expect(view.get("p[role='alert']").text()).toContain("数据暂不可用")
    expect(view.text()).not.toContain("本月暂无已发布分析")
    api.failure = ""
    await view.findAll("button").find(button => button.text() === "刷新")?.trigger("click")
    await flushPromises()
    expect(view.text()).toContain("本月暂无已发布分析")
  })

  it("来源独立保存北京时间起点，重复提交不直接创建历史任务", async () => {
    useUserStore().setToken("admin-token")
    const view = await render("/admin")
    expect(view.text()).toContain("待执行采集验证")
    expect(view.text()).toContain("主密钥未就绪")
    expect(view.text()).toContain("尚无心跳")
    await view.findAll("button").find(button => button.text() === "设置 华尔街见闻")?.trigger("click")
    await flushPromises()
    const input = view.get<HTMLInputElement>("input[aria-label='回补起点']")
    expect(input.attributes("type")).toBe("datetime-local")
    await input.setValue("")
    await view.get("form").trigger("submit")
    expect(api.requests.some(row => row.method === "patch")).toBe(false)
    await input.setValue("2026-11-02T00:00:00")
    await Promise.all([view.get("form").trigger("submit"), view.get("form").trigger("submit")])
    await flushPromises()
    const patches = api.requests.filter(row => row.method === "patch")
    expect(patches).toHaveLength(1)
    expect(patches[0]?.url).toBe("admin/sources/wallstreetcn")
    expect(JSON.parse(String(patches[0]?.data))).toEqual({ enabled: true, backfill_start_at: "2026-11-02T00:00:00+08:00" })
    expect(view.get("[role='status']").text()).toContain("启用来源将每 60 秒检查实时新文章，历史回补仍须手动启动")
    expect(api.requests.some(row => row.method === "post")).toBe(false)
  })

  it("可显式立即检查实时增量，金十暂停确认前不允许交互连接", async () => {
    useUserStore().setToken("admin-token")
    api.browserMode = "waiting_human"
    const view = await render("/admin")
    await view.findAll("button").find(button => button.text() === "立即检查实时增量")?.trigger("click")
    await flushPromises()
    expect(api.requests.find(row => row.url === "admin/sources/wallstreetcn/crawl")?.data).toBe(JSON.stringify({ mode: "incremental" }))
    await view.findAll("button").find(button => button.text() === "打开金十浏览器")?.trigger("click")
    await flushPromises()
    const buttons = view.findAll("button").map(button => button.element)
    const control = buttons.find(button => button.textContent?.trim() === "连接交互画面")
    expect(control?.disabled).toBe(true)
    const takeover = [...buttons].find(button => button.textContent?.trim() === "请求暂停并接管")
    takeover?.click()
    await flushPromises()
    expect(api.requests.find(row => row.url === "admin/browser/jin10/command")?.data).toBe(JSON.stringify({ session_id: "a".repeat(32), action: "takeover" }))
    expect(api.vncConnections).toHaveLength(0)
  })

  it("接管画面使用一次性子协议票据，不把登录令牌或票据写入 URL", async () => {
    useUserStore().setToken("admin-token")
    api.browserMode = "paused"
    const view = await render("/admin")
    await view.findAll("button").find(button => button.text() === "打开金十浏览器")?.trigger("click")
    await flushPromises()
    const control = view.findAll("button").map(button => button.element).find(button => button.textContent?.trim() === "连接交互画面")
    control?.click()
    await flushPromises()
    expect(api.vncConnections).toHaveLength(1)
    expect(api.vncConnections[0]?.url).toMatch(/\/api\/v1\/admin\/browser\/jin10\/ws$/)
    expect(api.vncConnections[0]?.protocols).toEqual(["newslens-vnc", "one-use-test-ticket"])
  })

  it("远端注销失败如实提示，本地身份清理不伪称远端成功", async () => {
    useUserStore().setToken("admin-token")
    const view = await render("/")
    const notify = vi.spyOn(ElMessage, "error")
    api.failure = "auth/logout"
    await view.findAll("button").find(button => button.text() === "退出登录")?.trigger("click")
    await flushPromises()
    expect(notify).toHaveBeenCalledWith("服务暂不可用")
    expect(useUserStore().token).toBe("")
    expect(router.currentRoute.value.path).toBe("/login")
    expect(api.requests.some(row => row.url === "auth/logout" && row.method === "post")).toBe(true)
  })
})
