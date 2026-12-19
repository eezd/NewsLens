import { flushPromises, mount } from "@vue/test-utils"
import ElementPlus, { ElMessage, ElMessageBox, ElSelect } from "element-plus"
import { setActivePinia } from "pinia"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import App from "@/App.vue"
import { pinia } from "@/pinia"
import { useUserStore } from "@/pinia/stores/user"
import { installPlugins } from "@/plugins"
import { router } from "@/router"
import { deferred } from "../helpers/deferred"

const fixture = vi.hoisted(() => ({
  requests: [] as { url: string, method: string, data: unknown, params: Record<string, unknown>, query: string }[],
  conflict: false,
  concurrency: 1,
  sourceWeight: 5,
  canGenerate: false,
  total: 1,
  browserCheck: undefined as string | undefined,
  authStatus: "missing" as "missing" | "available" | "expired" | "unavailable",
  authWait: undefined as undefined | (() => Promise<void>),
  loginSaveFailure: false,
  newsDiscarded: false,
  queueEmpty: false,
  queueFail: false,
  queueWait: undefined as undefined | (() => Promise<void>),
  wait: undefined as undefined | (() => Promise<void>)
}))
vi.mock("@/router/config", async () => {
  const { createMemoryHistory } = await import("vue-router")
  return { DASHBOARD_PATH: "/dashboard", routerConfig: { history: createMemoryHistory(), dynamic: true } }
})
const skill = { revision: 2, content: "<script>not executed</script>\n# 规则正文", hash: "a".repeat(64), created_at: "2026-11-01T00:00:00Z", created_by: "test-admin", change_note: "修改规则", rollback_from: null, deleted_at: null, origin: "custom" }
const job = { id: "job-1", kind: "analyze_news", source: "cls", news_title: "正在分析的新闻标题", news_published_at: "2026-11-01T00:00:00Z", status: "failed", priority: 20, attempts: 1, enqueued_at: "2026-11-01T00:00:00Z", completed_at: null, progress: {}, last_error: "UpstreamError", news_id: "news-1", report_date: null, actions: { cancel: false, retry: true, open_browser: false }, display_progress: { completed: 2, total: null, percent: null, stage: "等待上游" } }
const analysis = { id: "analysis-1", source: "cls", source_url: "javascript:alert(1)", published_at: "2026-11-01T00:00:00Z", generated_at: "2026-11-01T01:00:00Z", result: { title: "真实夹具标题", summary: "事实摘要", key_points: ["事实"], impact: ["影响"], uncertainties: ["不确定"], tags: [], importance: null, category: null } }
const news = { id: "news-1", title: "正文完整新闻", source: "cls", canonical_url: "https://www.cls.cn/detail/1", published_at: "2026-11-01T00:00:00Z", fetched_at: "2026-11-01T00:01:00Z", content_status: "ready", revision: 1, body_length: 210, analysis_status: "failed", analysis_id: null, summary: null, category: null, importance: null, latest_job: job }
const coverage = () => ({ complete: false, analyses: 2, articles: 5, selected: 1, filtered: 1, enabled_sources: ["cls"], scanned_sources: [], pending_details: 1, restricted_articles: 1, missing_analyses: 3, due: true, blockers: fixture.canGenerate ? [] : ["请先测试并启用日报 AI 配置"], can_generate: fixture.canGenerate })
const config = { protocol: "openai_chat", base_url: "https://example.invalid/v1", model_id: "qwen3.5-2b", reasoning_effort: "off" }
const aiState = { configured: true, enabled: false, verified: true, has_key: true, config, skill: { revision: 2, hash: "a".repeat(64) } }
vi.mock("axios", async (importOriginal) => {
  const actual = await importOriginal<typeof import("axios")>()
  actual.default.defaults.adapter = async (c) => {
    fixture.requests.push({ url: c.url ?? "", method: c.method ?? "get", data: c.data, params: c.params ?? {}, query: actual.default.getUri(c) })
    let data: unknown
    const url = c.url ?? ""
    if (url === "users/me") {
      data = { username: "admin", roles: ["admin"], permissions: [] }
    } else if (url === "admin/status") {
      data = { database: true, redis: true, checked_at: "2026-12-10T00:00:00Z", ai: { available: true, master_key_ready: true, realtime: aiState, daily: aiState }, worker: { online: true, last_heartbeat_at: null } }
    } else if (url === "admin/sources") {
      data = ["wallstreetcn", "cls", "jin10"].map(source => ({ source, weight: fixture.sourceWeight, incremental_checkpoint: { coverage_gaps: source === "cls" ? [["2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z"]] : [] }, enabled: true, adapter_ready: true, backfill_start_at: "2026-11-01T00:00:00+08:00", login_state: "authenticated", last_success_at: null, status_message: "", counts: { articles: 3, ready: 3, pending: 0, restricted: 0 } }))
    } else if (/^admin\/sources\/\w+\/weight$/.test(url)) {
      await fixture.wait?.()
      if (fixture.conflict) throw new actual.AxiosError("权重保存失败", "ERR_BAD_RESPONSE", c, undefined, { data: { code: 503, data: null, message: "数据库不可用" }, status: 503, statusText: "Unavailable", headers: {}, config: c })
      fixture.sourceWeight = JSON.parse(c.data).weight
      data = { weight: fixture.sourceWeight }
    } else if (/^admin\/sources\/\w+\/rate-limit$/.test(url)) {
      await fixture.wait?.()
      if (fixture.conflict && c.method === "put") throw new actual.AxiosError("保存失败", "ERR_BAD_RESPONSE", c, undefined, { data: { code: 503, data: null, message: "数据库不可用" }, status: 503, statusText: "Unavailable", headers: {}, config: c })
      data = c.method === "put" ? JSON.parse(c.data) : { requests_per_minute: 30, min_interval_ms: 1000 }
    } else if (url === "admin/sources/jin10/auth") {
      const status = fixture.authStatus
      await fixture.authWait?.()
      data = { status, saved_at: null, verified_at: null, last_error: status === "unavailable" ? "JIN10_AUTH_KEY_UNAVAILABLE" : null }
    } else if (url === "admin/browser/jin10") {
      data = fixture.browserCheck === undefined ? null : { session_id: "browser-fixture", mode: "waiting_human", login_check: fixture.browserCheck }
    } else if (url === "admin/news") {
      const total = fixture.total
      await fixture.wait?.()
      data = { items: [{ ...news, content_status: fixture.newsDiscarded ? "discarded" : "ready", analysis_status: fixture.newsDiscarded ? "discarded" : "failed" }, { ...news, id: "news-2", title: "正文受限新闻", content_status: "restricted", analysis_status: "missing_content" }], total, page: c.params.page, page_size: 20 }
    } else if (url === "admin/news/news-1") {
      data = { ...news, content_status: fixture.newsDiscarded ? "discarded" : "ready", analysis_status: fixture.newsDiscarded ? "discarded" : "failed", discard_reason: fixture.newsDiscarded ? "已核实原文下架" : null, body_text: "<img src=x onerror=alert(1)>", analysis: { ...analysis, model_id: "test-model", reasoning_effort: "off", skill_hash: "s", config_hash: "c" } }
    } else if (url === "admin/news/news-1/discard") {
      await fixture.wait?.()
      if (fixture.conflict) throw new actual.AxiosError("操作失败", "ERR_BAD_RESPONSE", c, undefined, { data: { code: 503, data: null, message: "数据库不可用" }, status: 503, statusText: "Unavailable", headers: {}, config: c })
      fixture.newsDiscarded = true
      data = null
    } else if (url === "admin/ai/analyses/progress") {
      data = { start_at: c.params.start_at, end_at: c.params.end_at ?? new Date().toISOString(), counts: { total: 50, ready: 45, analysed: 20, queued: 21, running: 3, unsubmitted: 0, failed: 1, cancelled: 0, succeeded: 0, missing_content: 4, excluded: 1 } }
    } else if (url === "admin/ai/analyses/backfill") {
      await fixture.wait?.()
      if (fixture.conflict) throw new actual.AxiosError("提交失败", "ERR_BAD_RESPONSE", c, undefined, { data: { code: 409, data: null, message: "请先启用实时分析" }, status: 409, statusText: "Conflict", headers: {}, config: c })
      data = { start_at: JSON.parse(c.data).start_at, end_at: new Date().toISOString(), submitted: 21 }
    } else if (url === "admin/ai/analyses") {
      data = { job_ids: ["new-job"] }
    } else if (url === "admin/jobs" && c.params?.kind === "analyze_news" && ["running", "queued"].includes(c.params?.status)) {
      const empty = fixture.queueEmpty
      const status = c.params.status
      await fixture.queueWait?.()
      if (fixture.queueFail) throw new actual.AxiosError("队列读取失败", "ERR_BAD_RESPONSE", c, undefined, { data: { code: 503, data: null, message: "服务不可用" }, status: 503, statusText: "Unavailable", headers: {}, config: c })
      data = { items: empty ? [] : [{ ...job, id: `${status}-${c.params.page}`, status }], total: empty ? 0 : status === "running" ? 3 : 24, page: c.params.page, page_size: c.params.page_size, counts: { queued: empty ? 0 : 24, running: empty ? 0 : 3 } }
    } else if (url === "admin/jobs") {
      data = { items: [fixture.loginSaveFailure ? { ...job, kind: "browser_login", last_error: "任务执行失败: JIN10_TOKEN_MISSING" } : job], total: 41, page: c.params?.page ?? 1, page_size: 20, counts: { queued: 24, running: 3, waiting_human: 2, succeeded: 10, failed: 2, cancelled: 0 } }
    } else if (url === "admin/ai/jobs/job-1/retry") {
      data = { job_id: "retry-job" }
    } else if (url === "admin/reports") {
      data = { items: [{ report_date: "2026-11-01", state: "incomplete", coverage: coverage(), blockers: coverage().blockers, can_generate: fixture.canGenerate, latest_job: null, published_report: null }], total: 1, page: 1, page_size: 15 }
    } else if (/admin\/ai\/reports\/.+\/coverage/.test(url)) {
      data = coverage()
    } else if (/admin\/ai\/reports\/.+/.test(url)) {
      data = { job_id: "report-job" }
    } else if (url === "admin/ai/realtime/concurrency") {
      const value = c.method === "put" ? JSON.parse(c.data).max_concurrency : fixture.concurrency
      await fixture.wait?.()
      if (fixture.conflict) throw new actual.AxiosError("并发保存失败", "ERR_BAD_RESPONSE", c, undefined, { data: { code: 503, data: null, message: "数据库不可用" }, status: 503, statusText: "Unavailable", headers: {}, config: c })
      if (c.method === "put") fixture.concurrency = value
      data = { max_concurrency: value }
    } else if (url === "admin/ai/settings") {
      data = { realtime: aiState, daily: aiState }
    } else if (url.endsWith("/models")) {
      data = [{ id: "qwen3.5-2b" }]
    } else if (url.startsWith("admin/ai/settings/")) {
      data = aiState
    } else if (url.startsWith("admin/skills/")) {
      if (c.method === "post") {
        if (fixture.conflict) throw new actual.AxiosError("版本冲突", "ERR_BAD_REQUEST", c, undefined, { data: { code: 409, data: null, message: "版本冲突" }, status: 409, statusText: "Conflict", headers: {}, config: c })
        const body: { content?: string, change_note: string } = JSON.parse(c.data)
        data = { ...skill, revision: 3, content: body.content ?? skill.content, change_note: body.change_note }
      } else if (c.method === "delete") {
        data = null
      } else if (url.endsWith("/diff")) {
        data = { from_revision: 0, to_revision: 2, diff: "--- v0\n+++ v2\n+<script>pure text</script>" }
      } else if (url.endsWith("/versions")) {
        data = { items: [{ ...skill, is_current: true }, { ...skill, revision: 1, is_current: false }, { ...skill, revision: 0, origin: "builtin", is_current: false }], total: 12, page: c.params.page, page_size: 10 }
      } else {
        data = skill
      }
    } else if (url === "public/calendar") {
      data = { timezone: "Asia/Shanghai", month: c.params.month, days: [] }
    } else if (url === "public/analyses") {
      data = { items: [analysis], total: 21, page: c.params.page, page_size: 20 }
    } else if (url === "public/analyses/analysis-1") {
      data = analysis
    } else if (url.startsWith("public/reports/")) {
      data = { id: "report-1", report_date: url.split("/").at(-1), revision: 1, published_at: "2026-11-02T00:00:00Z", result: { title: "日报夹具", overview: "完整概览", sections: [], risks: [] } }
    } else if (url === "auth/logout") {
      data = null
    } else {
      throw new Error(`未匹配测试请求 ${c.method} ${url}`)
    }
    return { data: { code: 0, data, message: "成功" }, status: 200, statusText: "OK", headers: {}, config: c }
  }
  return actual
})
let wrapper: ReturnType<typeof mount> | undefined
async function render(path: string, authenticated = true) {
  if (authenticated) useUserStore().setToken("isolated-test-token")
  await router.replace(path)
  wrapper = mount(App, { global: { plugins: [pinia, router, ElementPlus, installPlugins] } })
  await flushPromises()
  return wrapper
}
async function click(text: string) {
  const button = wrapper?.findAll("button").find(item => item.text() === text && item.attributes("disabled") === undefined)
  expect(button, `存在可点击按钮：${text}`).toBeDefined()
  await button?.trigger("click")
  await flushPromises()
}
beforeEach(async () => {
  setActivePinia(pinia)
  useUserStore().resetToken()
  fixture.requests.length = 0
  fixture.conflict = false
  fixture.concurrency = 1
  fixture.sourceWeight = 5
  fixture.newsDiscarded = false
  fixture.canGenerate = false
  fixture.total = 41
  fixture.browserCheck = undefined
  fixture.authStatus = "missing"
  fixture.authWait = undefined
  fixture.loginSaveFailure = false
  fixture.queueEmpty = false
  fixture.queueFail = false
  fixture.queueWait = undefined
  fixture.wait = undefined
  await router.replace("/login")
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  ElMessage.closeAll()
  ElMessageBox.close()
  vi.restoreAllMocks()
})

describe("stitch 页面真实契约与安全边界", () => {
  it("rSS 匿名开放且只指向两个真实同源 Feed", async () => {
    const view = await render("/rss", false)
    expect(view.findAll("a[href='/api/v1/rss/analyses.xml']")).toHaveLength(1)
    expect(view.findAll("a[href='/api/v1/rss/daily.xml']")).toHaveLength(1)
    expect(fixture.requests).toHaveLength(0)
  })
  it("公开来源选项仅保留三来源，旧来源链接不再发送已移除筛选", async () => {
    const view = await render("/?date=2026-11-01&source=coindesk", false)
    const buttons = view.findAll(".sources button")
    expect(buttons).toHaveLength(4)
    for (const label of ["全部来源", "华尔街见闻", "财联社", "金十头条"]) {
      expect(buttons.some(button => button.text().includes(label))).toBe(true)
    }
    expect(view.text()).not.toContain("CoinDesk")
    const request = fixture.requests.find(row => row.url === "public/analyses")!
    expect(new URL(request.query, "http://test").searchParams.has("source")).toBe(false)
  })
  it("来源筛选保留日期、重置页码并发出真实 source 参数", async () => {
    await render("/?date=2026-11-01&page=2", false)
    await click("财联社")
    expect(router.currentRoute.value.query).toEqual({ date: "2026-11-01", source: "cls" })
    expect(fixture.requests.filter(item => item.url === "public/analyses").at(-1)?.params).toMatchObject({ date: "2026-11-01", page: 1, source: "cls" })
  })
  it("分析弹窗共用完整纯文本正文，旧数据不虚构评分并拒绝脚本链接", async () => {
    const view = await render("/?date=2026-11-01", false)
    await click("阅读分析 →")
    expect(view.text()).toContain("未评定")
    expect(view.text()).toContain("未分类")
    expect(view.text()).toContain("不确定")
    expect(view.find("a[href^='javascript:']").exists()).toBe(false)
    expect(view.find("a[href='/analysis/analysis-1']").exists()).toBe(true)
  })
  it("日报入口默认北京时间昨天，无管理员身份请求", async () => {
    await render("/daily", false)
    const yesterday = new Date(Date.now() + 8 * 3600000 - 86400000).toISOString().slice(0, 10)
    expect(fixture.requests.map(row => row.url)).toEqual([`public/reports/${yesterday}`])
  })
  it("管理六路由共用外壳，SKILL 深链保留用途", async () => {
    const view = await render("/admin/skills?purpose=daily")
    for (const name of ["sources", "ai", "news", "reports", "jobs", "skills"]) expect(view.find(`a[href='/admin/${name}']`).exists()).toBe(true)
    expect(fixture.requests.some(row => row.url === "admin/skills/daily")).toBe(true)
  })
  it.each([
    ["missing", "未保存"],
    ["available", "凭据可用（会员权益未验证）"],
    ["expired", "已过期，请显式登录保存"],
    ["unavailable", "不可用，请检查 AI_MASTER_KEY 或密文"]
  ] as const)("金十 HTTP 凭据 %s 不暴露秘密且不自动采集", async (status, text) => {
    fixture.authStatus = status
    const view = await render("/admin/sources")
    expect(view.text()).toContain(text)
    expect(view.text()).toContain("HTTP 采集不启动浏览器")
    expect(view.text()).toContain("每次最多20条")
    expect(fixture.requests.some(row => row.method === "post")).toBe(false)
    expect(view.find("input[type='password']").exists()).toBe(false)
    if (status === "unavailable") expect(view.text()).toContain("JIN10_AUTH_KEY_UNAVAILABLE")
  })
  it("sDK 成功但 Token 保存失败仍显示真实任务失败", async () => {
    fixture.browserCheck = "authenticated"
    fixture.loginSaveFailure = true
    const view = await render("/admin/sources")
    await click("打开金十浏览器")
    expect(view.text()).toContain("JIN10_TOKEN_MISSING")
    expect(view.text()).toContain("只有 SDK 成功且凭据保存成功才完成任务")
    expect(view.text()).toContain("不覆盖旧有效凭据")
    expect(fixture.requests.some(row => row.method === "post")).toBe(false)
  })
  it("金十凭据旧请求在卸载和新会话后不覆盖新状态", async () => {
    const pending = deferred<void>()
    fixture.authStatus = "expired"
    fixture.authWait = () => pending.promise
    await render("/admin/sources")
    wrapper?.unmount()
    wrapper = undefined
    useUserStore().resetToken()
    fixture.authWait = undefined
    fixture.authStatus = "available"
    const view = await render("/admin/sources")
    pending.resolve()
    await flushPromises()
    expect(view.text()).toContain("凭据可用（会员权益未验证）")
    expect(view.text()).not.toContain("已过期，请显式登录保存")
  })
  it("金十手动会话提示已登录仍等待确认，打开弹窗不自动创建任务", async () => {
    const view = await render("/admin/sources")
    await click("打开金十浏览器")
    const dialog = view.get(".el-dialog")
    expect(dialog.text()).toContain("已登录时仍保留同一浏览器")
    expect(dialog.text()).toContain("手动登录会话最多等待 15 分钟")
    expect(dialog.text()).toContain("验证成功即结束本次登录任务并关闭会话")
    expect(dialog.text()).toContain("关闭弹窗或断线不会结束任务")
    expect(dialog.findAll("button").find(button => button.text() === "连接只读画面")?.attributes("disabled")).toBeDefined()
    expect(fixture.requests.some(row => row.method === "post")).toBe(false)
  })
  it.each([
    ["checking", "正在向官网校验登录"],
    ["authenticated", "官网已确认登录"],
    ["not_authenticated", "官网明确返回未登录"],
    ["sdk_unavailable", "当前页面缺少登录 SDK，无法校验"],
    ["request_failed", "不能据此认定未登录"],
    ["timeout", "登录校验超过30秒，登录状态未知"],
    ["page_unavailable", "当前页面无法执行登录校验，登录状态未知"]
  ])("金十登录校验状态 %s 明确展示且不自动重试或启动任务", async (state, message) => {
    fixture.browserCheck = state
    const view = await render("/admin/sources")
    await click("打开金十浏览器")
    const dialog = view.get(".el-dialog")
    expect(dialog.get("[role='status']").text()).toContain(message)
    expect(dialog.text()).toContain("校验异常不会认定你未登录")
    expect(fixture.requests.some(row => row.method === "post")).toBe(false)
  })
  it("来源说明区分实时基线与手动回补，并展示真实缺口记录", async () => {
    const view = await render("/admin/sources")
    expect(view.text()).toContain("每 60 秒检查实时增量")
    expect(view.text()).toContain("历史回补始终手动触发")
    expect(view.text()).toContain("曾发现实时覆盖缺口（1 段）")
    expect(view.text()).toContain("缺口仅用于采集诊断，不阻止日报生成")
    expect(view.text()).not.toContain("设置不会自动启动采集")
  })
  it.each([1, 10])("来源权重默认5、保存%i且不改变采集或模型", async (weight) => {
    const view = await render("/admin/sources")
    expect(view.text()).toContain("5 / 10")
    await click("来源权重 · 财联社")
    const input = view.get<HTMLInputElement>("input[aria-label='AI 来源权重']")
    expect(input.element.value).toBe("5")
    expect(input.attributes("min")).toBe("1")
    expect(input.attributes("max")).toBe("10")
    expect(view.get(".el-dialog").text()).toContain("不改变采集启停")
    await input.setValue(String(weight))
    await input.trigger("blur")
    await view.get(".el-dialog form").trigger("submit")
    await flushPromises()
    const writes = fixture.requests.filter(row => ["put", "post", "patch"].includes(row.method))
    expect(writes).toHaveLength(1)
    expect(writes[0]?.url).toBe("admin/sources/cls/weight")
    expect(JSON.parse(String(writes[0]?.data))).toEqual({ weight })
    expect(view.text()).toContain("来源权重已保存；仅影响 AI 生成")
    expect(view.text()).toContain(`${weight} / 10`)
  })
  it.each(["session", "unmount"])("来源权重失败不假成功、清空不可保存、%s后响应不写回", async (exit) => {
    const view = await render("/admin/sources")
    await click("来源权重 · 财联社")
    fixture.conflict = true
    await view.get(".el-dialog form").trigger("submit")
    await flushPromises()
    expect(view.text()).toContain("权重保存失败，未确认生效")
    expect(view.text()).not.toContain("来源权重已保存")
    const input = view.get("input[aria-label='AI 来源权重']")
    await input.setValue("")
    await input.trigger("blur")
    expect(view.findAll(".el-dialog button").find(button => button.text() === "保存来源权重")?.attributes("disabled")).toBeDefined()
    await input.setValue("8")
    await input.trigger("blur")
    fixture.conflict = false
    const gate = deferred<void>()
    fixture.wait = () => gate.promise
    await view.get(".el-dialog form").trigger("submit")
    if (exit === "session") useUserStore().resetToken()
    else await router.replace("/dashboard")
    gate.resolve()
    await flushPromises()
    expect(view.text()).not.toContain("来源权重已保存")
  })
  it.each([120, 6001, 600000])("来源限流保存每分钟 %i 次，不改来源断点或自动创建任务", async (count) => {
    const view = await render("/admin/sources")
    await click("请求限流 · 金十头条")
    const dialog = view.find(".el-dialog")
    const inputs = dialog.findAll("input")
    expect(inputs.map(input => input.element.value)).toEqual(["30", "1000"])
    expect(inputs[0]!.attributes("max")).toBe("600000")
    expect(view.text()).toContain("连续 60 秒窗口，1–600000")
    expect(dialog.text()).toContain("此设置仅用于 HTTP 采集请求、跳转和安全重试")
    expect(dialog.text()).toContain("浏览器原生加载页面及资源，不受此处限流")
    expect(dialog.text()).not.toContain("HTML、JS、CSS、接口、跳转和安全重试共用")
    await inputs[0]!.setValue(String(count))
    await inputs[0]!.trigger("blur")
    await inputs[1]!.setValue("0")
    await inputs[1]!.trigger("blur")
    await dialog.get("form").trigger("submit")
    await flushPromises()
    const saves = fixture.requests.filter(row => row.method === "put")
    expect(saves).toHaveLength(1)
    expect(saves[0]?.url).toBe("admin/sources/jin10/rate-limit")
    expect(JSON.parse(String(saves[0]?.data))).toEqual({ requests_per_minute: count, min_interval_ms: 0 })
    expect(view.text()).toContain("请求限流已保存，仅影响该来源")
    expect(fixture.requests.some(row => row.method === "patch" || row.url.endsWith("/crawl"))).toBe(false)
  })
  it("来源限流保存失败不显示成功，清空输入不可保存", async () => {
    const view = await render("/admin/sources")
    await click("请求限流 · 财联社")
    fixture.conflict = true
    await view.get(".el-dialog form").trigger("submit")
    await flushPromises()
    expect(view.text()).toContain("保存失败，未确认生效")
    expect(view.text()).not.toContain("请求限流已保存")
    await view.get(".el-dialog input").setValue("")
    await view.get(".el-dialog input").trigger("blur")
    expect(view.findAll(".el-dialog button").find(button => button.text() === "保存请求限流")?.attributes("disabled")).toBeDefined()
  })
  it("aI 未保存修改禁止测试/启用，Key 仅短暂输入并加密提交不持久化", async () => {
    const view = await render("/admin/ai")
    const first = view.findAll("form").find(form => form.find("input[type='password']").exists())!
    await first.get("input[type='password']").setValue("secret-test-key")
    expect(first.findAll("button").find(b => b.text().includes("连接与强度测试"))?.attributes("disabled")).toBeDefined()
    await click("加密保存")
    const save = fixture.requests.find(row => row.method === "put")
    expect(JSON.parse(String(save?.data))).toMatchObject({ api_key: "secret-test-key", reasoning_effort: "off", model_id: "qwen3.5-2b" })
    expect(first.get<HTMLInputElement>("input[type='password']").element.value).toBe("")
    expect(JSON.stringify(localStorage)).not.toContain("secret-test-key")
    expect(JSON.stringify(sessionStorage)).not.toContain("secret-test-key")
  })
  it("实时分析并发独立保存、限制1–32且不修改模型或启停", async () => {
    const view = await render("/admin/ai")
    const input = view.get<HTMLInputElement>("input[aria-label='实时分析最大并发数']")
    expect(input.element.value).toBe("1")
    expect(view.findAll("input[aria-label='实时分析最大并发数']")).toHaveLength(1)
    expect(input.attributes("min")).toBe("1")
    expect(input.attributes("max")).toBe("32")
    await input.setValue("4")
    await input.trigger("blur")
    await click("保存并发设置")
    const writes = fixture.requests.filter(row => row.method === "put" || row.method === "post")
    expect(writes).toHaveLength(1)
    expect(writes[0]?.url).toBe("admin/ai/realtime/concurrency")
    expect(JSON.parse(String(writes[0]?.data))).toEqual({ max_concurrency: 4 })
    expect(view.text()).toContain("并发设置已保存")
    expect(fixture.concurrency).toBe(4)
  })
  it("并发设置保存失败不显示成功，旧会话保存响应不能写回", async () => {
    const view = await render("/admin/ai")
    const input = view.get("input[aria-label='实时分析最大并发数']")
    await input.setValue("3")
    await input.trigger("blur")
    fixture.conflict = true
    await click("保存并发设置")
    expect(view.text()).toContain("并发设置保存失败")
    expect(view.text()).not.toContain("并发设置已保存")
    fixture.conflict = false
    const gate = deferred<void>()
    fixture.wait = () => gate.promise
    await click("保存并发设置")
    useUserStore().resetToken()
    gate.resolve()
    await flushPromises()
    expect(view.text()).not.toContain("并发设置已保存")
  })
  it("新闻分页和关键词传给服务端，缺正文不可选，筛选后清空选择", async () => {
    const view = await render("/admin/news")
    expect(view.get<HTMLInputElement>("[aria-label='选择 正文受限新闻'] input").element.disabled).toBe(true)
    await view.get("[aria-label='选择 正文完整新闻'] input").setValue(true)
    await click("下一页")
    expect(view.text()).toContain("当前页已选 0")
    expect(fixture.requests.filter(row => row.url === "admin/news").at(-1)?.params.page).toBe(2)
    await view.get("input[aria-label='搜索新闻']").setValue("宏观")
    await view.get("form").trigger("submit")
    await flushPromises()
    expect(fixture.requests.filter(row => row.url === "admin/news").at(-1)?.params).toMatchObject({ q: "宏观", page: 1 })
  })
  it("原文详情纯文本且展示分析配置追溯", async () => {
    const view = await render("/admin/news")
    await click("正文完整新闻")
    expect(view.text()).toContain("<img src=x onerror=alert(1)>")
    expect(view.find(".el-dialog img").exists()).toBe(false)
    expect(view.text()).toContain("test-model")
    expect(view.text()).not.toContain("raw_payload")
  })
  it("废稿必须填写原因，确认后不可分析且原因仍可查看", async () => {
    const view = await render("/admin/news")
    await click("正文完整新闻")
    expect(view.text()).toContain("HTTP 500、超时不代表废稿")
    expect(view.findAll("button").find(b => b.text() === "确认标记废稿")?.attributes("disabled")).toBeDefined()
    await view.get("input[aria-label='废稿原因']").setValue("  已核实原文下架  ")
    await view.get(".el-dialog form").trigger("submit")
    await flushPromises()
    const post = fixture.requests.find(row => row.url.endsWith("/discard"))!
    expect(post.method).toBe("post")
    expect(JSON.parse(String(post.data))).toEqual({ reason: "已核实原文下架" })
    expect(view.text()).toContain("已确认废稿")
    expect(view.get<HTMLInputElement>("[aria-label='选择 正文完整新闻'] input").element.disabled).toBe(true)
    await click("正文完整新闻")
    expect(view.text()).toContain("废稿原因：已核实原文下架")
    expect(view.find("input[aria-label='废稿原因']").exists()).toBe(false)
  })
  it.each(["failure", "session", "unmount"])("废稿%s不显示虚假成功或写回旧页面", async (exit) => {
    const view = await render("/admin/news")
    await click("正文完整新闻")
    await view.get("input[aria-label='废稿原因']").setValue("管理员已确认")
    if (exit === "failure") {
      fixture.conflict = true
      await view.get(".el-dialog form").trigger("submit")
      await flushPromises()
      expect(fixture.requests.filter(row => row.url.endsWith("/discard"))).toHaveLength(1)
      expect(view.text()).toContain("废稿操作失败")
    } else {
      const gate = deferred<void>()
      fixture.wait = () => gate.promise
      await view.get(".el-dialog form").trigger("submit")
      await flushPromises()
      expect(fixture.requests.filter(row => row.url.endsWith("/discard"))).toHaveLength(1)
      if (exit === "session") {
        useUserStore().resetToken()
      } else {
        view.unmount()
        wrapper = undefined
      }
      const count = fixture.requests.filter(row => row.url === "admin/news").length
      gate.resolve()
      await flushPromises()
      expect(fixture.requests.filter(row => row.url === "admin/news")).toHaveLength(count)
    }
    expect(view.text()).not.toContain("已确认废稿")
  })
  it("新闻旧分页响应不能覆盖最新检索", async () => {
    const view = await render("/admin/news")
    const gate = deferred<void>()
    fixture.wait = () => gate.promise
    fixture.total = 99
    await click("下一页")
    fixture.wait = undefined
    fixture.total = 3
    await view.get("form").trigger("submit")
    await flushPromises()
    gate.resolve()
    await flushPromises()
    expect(view.text()).toContain("共 3 条原文")
    expect(view.text()).not.toContain("共 99 条原文")
  })
  it.each([
    ["/admin/reports", "admin/reports", 15],
    ["/admin/news", "admin/news", 20],
    ["/admin/jobs", "admin/jobs", 20]
  ])("%s 首次打开只发送分页参数，不发送空日期或空枚举", async (path, endpoint, pageSize) => {
    await render(String(path))
    const calls = fixture.requests.filter(row => row.url === endpoint)
    expect(calls).toHaveLength(1)
    const query = new URL(calls[0]!.query, "http://test").searchParams
    expect(Object.fromEntries(query)).toEqual({ page: "1", page_size: String(pageSize) })
  })
  it("日报日期筛选支持单侧日期、完整范围和清空，不发送空日期", async () => {
    const view = await render("/admin/reports")
    const query = () => Object.fromEntries(new URL(fixture.requests.filter(row => row.url === "admin/reports").at(-1)!.query, "http://test").searchParams)
    await view.get("input[aria-label='日报记录开始日期']").setValue("2026-11-01")
    await flushPromises()
    expect(query()).toEqual({ date_from: "2026-11-01", page: "1", page_size: "15" })
    await view.get("input[aria-label='日报记录结束日期']").setValue("2026-11-30")
    await flushPromises()
    expect(query()).toEqual({ date_from: "2026-11-01", date_to: "2026-11-30", page: "1", page_size: "15" })
    await view.get("input[aria-label='日报记录开始日期']").setValue("")
    await flushPromises()
    expect(query()).toEqual({ date_to: "2026-11-30", page: "1", page_size: "15" })
    await view.get("input[aria-label='日报记录结束日期']").setValue("")
    await flushPromises()
    expect(query()).toEqual({ page: "1", page_size: "15" })
  })
  it("新闻有效枚举和日期正常发送，清空筛选后恢复无筛选请求", async () => {
    const view = await render("/admin/news")
    const query = () => Object.fromEntries(new URL(fixture.requests.filter(row => row.url === "admin/news").at(-1)!.query, "http://test").searchParams)
    const selects = view.findAllComponents(ElSelect)
    for (const [index, value] of [[0, "cls"], [1, "failed"], [2, "unclassified"]] as const) {
      selects[index]!.vm.$emit("update:modelValue", value)
      await flushPromises()
    }
    await view.get("input[aria-label='新闻开始日期']").setValue("2026-11-01")
    await flushPromises()
    expect(query()).toEqual({ source: "cls", analysis_status: "failed", category: "unclassified", date_from: "2026-11-01", page: "1", page_size: "20" })
    for (const select of selects) {
      select.vm.$emit("update:modelValue", "")
      await flushPromises()
    }
    await view.get("input[aria-label='新闻开始日期']").setValue("")
    await flushPromises()
    expect(query()).toEqual({ page: "1", page_size: "20" })
  })
  it("队列选择和清空类型、来源、状态时只发送有效筛选", async () => {
    const view = await render("/admin/jobs")
    const query = () => Object.fromEntries(new URL(fixture.requests.filter(row => row.url === "admin/jobs").at(-1)!.query, "http://test").searchParams)
    const selects = view.findAllComponents(ElSelect)
    selects[0]!.vm.$emit("update:modelValue", "analyze_news")
    selects[1]!.vm.$emit("update:modelValue", "cls")
    await flushPromises()
    await view.get(".status-tabs button:last-child").trigger("click")
    await flushPromises()
    expect(query()).toEqual({ kind: "analyze_news", source: "cls", status: "cancelled", page: "1", page_size: "20" })
    for (const select of selects) {
      select.vm.$emit("update:modelValue", "")
      await flushPromises()
    }
    await view.get(".status-tabs button:first-child").trigger("click")
    await flushPromises()
    expect(query()).toEqual({ page: "1", page_size: "20" })
  })
  it("日报允许跳过缺正文和缺分析的新闻，配置未启用时禁发任务", async () => {
    const view = await render("/admin/reports")
    await click("查看入选情况")
    expect(view.text()).toContain("原文 5 · 已分析 2")
    expect(view.text()).toContain("已跳过 3 篇")
    expect(view.text()).toContain("引用校验通过后自动发布")
    expect(view.text()).not.toContain("覆盖未齐")
    expect(view.text()).toContain("入选 1 · 过滤 1")
    expect(view.text()).toContain("请先测试并启用日报 AI 配置")
    expect(view.findAll("button").find(b => b.text() === "生成所选日报")?.attributes("disabled")).toBeDefined()
    fixture.canGenerate = true
    await click("查看入选情况")
    await click("生成所选日报")
    expect(fixture.requests.some(row => row.method === "post" && row.url.startsWith("admin/ai/reports/"))).toBe(true)
  })
  it("ai 页显示当前逐条分析队列，分页和刷新独立于配置表单", async () => {
    const view = await render("/admin/ai")
    const queue = () => view.get(".analysis-queue")
    expect(queue().text()).toContain("执行中 3")
    expect(queue().text()).toContain("排队中 24")
    expect(queue().text()).toContain("running-1")
    expect(queue().text()).toContain("财联社")
    expect(queue().text()).toContain("等待上游")
    expect(queue().find(".el-progress").exists()).toBe(false)
    expect(queue().get("a").attributes("href")).toBe("/admin/jobs")
    await view.get("input[type='password']").setValue("unsaved-local-key")
    await queue().get("button[aria-pressed='false']").trigger("click")
    await flushPromises()
    await click("下一页")
    expect(fixture.requests.filter(row => row.url === "admin/jobs").at(-1)?.params).toMatchObject({ kind: "analyze_news", status: "queued", page: 2, page_size: 10 })
    expect(queue().text()).toContain("queued-2")
    await click("刷新分析队列")
    expect(view.get<HTMLInputElement>("input[type='password']").element.value).toBe("unsaved-local-key")
    expect(fixture.requests.filter(row => row.url === "admin/ai/settings")).toHaveLength(1)
    expect(fixture.requests.every(row => row.method === "get")).toBe(true)
    expect(queue().text()).toContain("正在分析的新闻标题")
    expect(queue().text()).toContain("发布时间")
    expect(queue().text()).toContain("已分析 20 / 45")
    expect(queue().findAll("button").some(button => /重试/.test(button.text()))).toBe(false)
    await queue().get("button[aria-pressed='false']").trigger("click")
    await flushPromises()
    expect(fixture.requests.filter(row => row.url === "admin/jobs").at(-1)?.params.page).toBe(1)
  })
  it("分析队列每5秒刷新，隐藏页面或换会话后暂停并在离页清理", async () => {
    const interval = vi.spyOn(globalThis, "setInterval")
    const clear = vi.spyOn(globalThis, "clearInterval")
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false)
    const view = await render("/admin/ai")
    const index = interval.mock.calls.findIndex(call => call[1] === 5000)
    expect(index).toBeGreaterThanOrEqual(0)
    const poll = interval.mock.calls[index]![0]
    if (typeof poll !== "function") throw new Error("缺少队列刷新回调")
    const count = () => fixture.requests.filter(row => row.url === "admin/jobs").length
    const before = count()
    poll()
    await flushPromises()
    expect(count()).toBe(before + 1)
    hidden.mockReturnValue(true)
    poll()
    await flushPromises()
    expect(count()).toBe(before + 1)
    hidden.mockReturnValue(false)
    useUserStore().resetToken()
    poll()
    await flushPromises()
    expect(count()).toBe(before + 1)
    view.unmount()
    expect(clear).toHaveBeenCalledWith(interval.mock.results[index]!.value)
  })
  it("分析回补默认48小时并固定提交范围，不读取配置或覆盖Key", async () => {
    const view = await render("/admin/ai")
    const input = view.get<HTMLInputElement>("input[aria-label='分析回补起点']")
    const start = new Date(`${input.element.value}+08:00`).getTime()
    expect(Math.abs(Date.now() - start - 48 * 3600_000)).toBeLessThan(10_000)
    const secret = view.findAll("input[type='password']")[0]!
    await secret.setValue("backfill-unsaved-key")
    await click("开始回补分析")
    const sent = fixture.requests.find(row => row.url === "admin/ai/analyses/backfill")!
    expect(JSON.parse(String(sent.data))).toEqual({ start_at: new Date(start).toISOString() })
    expect(view.get(".analysis-queue").text()).toContain("已提交 21 篇")
    const stats = fixture.requests.filter(row => row.url === "admin/ai/analyses/progress").at(-1)!
    expect(stats.params.end_at).toBeTruthy()
    expect((secret.element as HTMLInputElement).value).toBe("backfill-unsaved-key")
    expect(fixture.requests.filter(row => row.url === "admin/ai/settings")).toHaveLength(1)
    expect(fixture.requests.some(row => row.method === "put")).toBe(false)
  })
  it("分析回补拒绝未来时间，服务端失败后不伪造入队成功", async () => {
    const view = await render("/admin/ai")
    const input = view.get("input[aria-label='分析回补起点']")
    await input.setValue("2099-01-01T08:00:00")
    await click("开始回补分析")
    expect(view.text()).toContain("请选择不晚于当前时刻")
    expect(fixture.requests.some(row => row.url === "admin/ai/analyses/backfill")).toBe(false)
    await input.setValue("2026-11-01T08:00:00")
    fixture.conflict = true
    await click("开始回补分析")
    expect(view.text()).toContain("回补提交失败")
    expect(view.text()).not.toContain("已提交 21 篇")
  })
  it.each(["session", "unmount"])("分析回补%s后拒绝旧提交结果写回", async (exit) => {
    const view = await render("/admin/ai")
    const gate = deferred<void>()
    fixture.wait = () => gate.promise
    await click("开始回补分析")
    const before = fixture.requests.filter(row => row.url === "admin/ai/analyses/progress").length
    if (exit === "session") useUserStore().resetToken()
    else view.unmount()
    gate.resolve()
    await flushPromises()
    expect(fixture.requests.filter(row => row.url === "admin/ai/analyses/progress")).toHaveLength(before)
    if (exit === "session") expect(view.text()).not.toContain("已提交 21 篇")
  })
  it("分析队列明确区分空队列与读取失败，可独立刷新恢复", async () => {
    fixture.queueEmpty = true
    const view = await render("/admin/ai")
    expect(view.get(".analysis-queue").text()).toContain("当前没有执行中的分析任务")
    fixture.queueFail = true
    await click("刷新分析队列")
    expect(view.get(".analysis-queue").text()).toContain("分析队列读取失败")
    expect(view.get(".analysis-queue").text()).not.toContain("当前没有执行中的分析任务")
    fixture.queueFail = false
    fixture.queueEmpty = false
    await click("刷新分析队列")
    expect(view.get(".analysis-queue").text()).toContain("running-1")
  })
  it("分析队列旧状态请求不能覆盖新筛选", async () => {
    const view = await render("/admin/ai")
    const gate = deferred<void>()
    fixture.queueWait = () => gate.promise
    await click("刷新分析队列")
    expect(view.get(".analysis-queue").text()).toContain("正在读取分析队列")
    fixture.queueWait = undefined
    await view.get(".analysis-queue button[aria-pressed='false']").trigger("click")
    await flushPromises()
    gate.resolve()
    await flushPromises()
    expect(view.get(".analysis-queue").text()).toContain("queued-1")
    expect(view.get(".analysis-queue").text()).not.toContain("running-1")
  })
  it.each(["session", "unmount"])("分析队列%s后拒绝旧响应写回", async (exit) => {
    const view = await render("/admin/ai")
    const gate = deferred<void>()
    fixture.queueWait = () => gate.promise
    await click("刷新分析队列")
    if (exit === "session") {
      useUserStore().setToken("new-isolated-token")
    } else {
      view.unmount()
      wrapper = undefined
    }
    gate.resolve()
    await flushPromises()
    expect(view.text()).not.toContain("running-1")
  })
  it("队列显示后端全量 counts，不用当前页造统计或无总量百分比", async () => {
    const view = await render("/admin/jobs")
    expect(view.text()).toContain("24")
    expect(view.find(".el-progress").exists()).toBe(false)
    expect(view.text()).toContain("等待上游")
    await click("显式重试")
    expect(fixture.requests.some(row => row.url === "admin/ai/jobs/job-1/retry")).toBe(true)
    expect(view.findAll("button").some(b => b.text() === "取消")).toBe(false)
  })
  it("sKILL 正文不执行 HTML，保存带 expected_revision 和说明", async () => {
    const view = await render("/admin/skills")
    expect(view.text()).toContain("<script>not executed</script>")
    expect(view.find(".skill-content script").exists()).toBe(false)
    await click("编辑 SKILL")
    await view.get("textarea").setValue("# 新规则")
    await view.get("input[aria-label='提交说明']").setValue("修复规则")
    await click("保存并生效")
    const saved = fixture.requests.find(row => row.method === "post")
    expect(JSON.parse(String(saved?.data))).toEqual({ content: "# 新规则", change_note: "修复规则", expected_revision: 2 })
    expect(view.text()).toContain("当前 revision 3")
  })
  it("sKILL 409 保留本地文本，读取最新仅用于对比", async () => {
    const view = await render("/admin/skills")
    await click("编辑 SKILL")
    await view.get("textarea").setValue("我的未提交正文")
    await view.get("input[aria-label='提交说明']").setValue("并发测试")
    fixture.conflict = true
    await click("保存并生效")
    expect(view.text()).toContain("本地未提交正文已保留")
    await click("读取最新版本供对比（保留本地编辑）")
    expect(view.get<HTMLTextAreaElement>("textarea").element.value).toBe("我的未提交正文")
  })
  it("sKILL 版本差异按纯文本显示，回滚创建新版本", async () => {
    const view = await render("/admin/skills")
    await view.get("input[aria-label='对比起始版本']").setValue(0)
    await click("查看差异")
    expect(view.text()).toContain("+<script>pure text</script>")
    expect(view.find("pre script").exists()).toBe(false)
    // Element Plus 的弹窗默认留在原组件，关闭后再回滚。
    await view.get(".el-dialog__headerbtn").trigger("click")
    await click("回滚")
    await view.get("input[aria-label='回滚说明']").setValue("还原到旧规则")
    await click("确认回滚并生效")
    const call = fixture.requests.find(row => row.url.endsWith("/rollback"))
    expect(JSON.parse(String(call?.data))).toEqual({ target_revision: 1, change_note: "还原到旧规则", expected_revision: 2 })
  })
  it("sKILL 当前和内置不可删除，历史删除先确认且分页服务端化", async () => {
    const view = await render("/admin/skills")
    const buttons = view.findAll("button").filter(b => b.text() === "删除")
    expect(buttons[0]?.attributes("disabled")).toBeDefined()
    expect(buttons[2]?.attributes("disabled")).toBeDefined()
    await buttons[1]?.trigger("click")
    await flushPromises()
    const confirmation = Array.from(document.querySelectorAll(".el-message-box button")).find(button => button.textContent?.trim() === "逻辑删除")
    expect(confirmation).toBeDefined()
    confirmation?.dispatchEvent(new MouseEvent("click", { bubbles: true }))
    await flushPromises()
    expect(fixture.requests.some(row => row.method === "delete" && row.url.endsWith("/versions/1"))).toBe(true)
    await click("下一页")
    expect(fixture.requests.filter(row => row.url.endsWith("/versions")).at(-1)?.params.page).toBe(2)
  })
  it("sKILL 脏编辑离开可拒绝，换用途不会静默丢失正文", async () => {
    const view = await render("/admin/skills")
    await click("编辑 SKILL")
    await view.get("textarea").setValue("保留正文")
    vi.spyOn(ElMessageBox, "confirm").mockRejectedValue("cancel")
    await router.push("/admin/skills?purpose=daily")
    expect(router.currentRoute.value.query.purpose).toBeUndefined()
    expect(view.get<HTMLTextAreaElement>("textarea").element.value).toBe("保留正文")
  })
})
