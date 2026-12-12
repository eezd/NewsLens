<script lang="ts" setup>
import type RFB from "@novnc/novnc"
import type { BrowserState, CrawlJob, Jin10AuthState, Source } from "../apis/crawling"
import { isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"
import { browserCommandApi, browserTicketApi, cancelJobApi, getBrowserApi, getJin10AuthApi, getJobsApi, startBrowserApi, startCrawlApi } from "../apis/crawling"

const props = defineProps<{ enabledSources: string[] }>()
const user = useUserStore()
const route = useRoute()
const jobs = ref<CrawlJob[]>([])
const auth = ref<Jin10AuthState>()
const authLabels = { missing: "未保存", available: "凭据可用（会员权益未验证）", expired: "已过期，请显式登录保存", unavailable: "不可用，请检查 AI_MASTER_KEY 或密文" }
const browser = ref<BrowserState | null>(null)
const loginCheckMessages = {
  checking: "正在向官网校验登录，最多等待30秒",
  authenticated: "官网已确认登录；手动会话仍需点击验证按钮确认结束",
  not_authenticated: "官网明确返回未登录；请在同页完成登录后再次验证",
  sdk_unavailable: "当前页面缺少登录 SDK，无法校验；请在同一浏览器回到金十官网首页后再次验证",
  request_failed: "官网登录校验请求被拒绝或失败，不能据此认定未登录；请稍后再次验证",
  timeout: "官网登录校验超过30秒，登录状态未知；请稍后再次验证",
  page_unavailable: "当前页面无法执行登录校验，登录状态未知；请检查同一浏览器页面后再次验证"
} satisfies Record<NonNullable<BrowserState["login_check"]>, string>
const loginCheckMessage = computed(() => {
  const state = browser.value?.login_check
  return state ? loginCheckMessages[state] : "尚未校验；页面已登录不等于系统已完成验证"
})
const selectedSource = ref<Source>("wallstreetcn")
const busy = ref(false)
const error = ref("")
const visible = ref(false)
const screen = ref<HTMLDivElement>()
const connectionStatus = ref("未连接")
let rfb: RFB | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let connectionVersion = 0
let refreshVersion = 0

function disconnect() {
  connectionVersion += 1
  rfb?.disconnect()
  rfb = undefined
  connectionStatus.value = "已断开；断线不会自动恢复采集"
}

async function refresh() {
  clearTimeout(timer)
  const session = user.getSessionVersion()
  const current = ++refreshVersion
  const active = () => !disposed && session === user.getSessionVersion() && current === refreshVersion
  try {
    const [taskData, browserData, authData] = await Promise.all([getJobsApi(), getBrowserApi(), getJin10AuthApi()])
    if (!active()) return
    jobs.value = taskData.data.items
    auth.value = authData.data
    if (browser.value?.session_id !== browserData.data?.session_id) disconnect()
    browser.value = browserData.data
  } catch (cause) {
    if (active() && !isCancel(cause)) error.value = "采集状态获取失败，请检查 API、数据库与 Redis"
  } finally {
    if (active()) timer = setTimeout(refresh, 3000)
  }
}

async function perform(action: () => Promise<unknown>) {
  if (busy.value) return
  const session = user.getSessionVersion()
  busy.value = true
  error.value = ""
  try {
    await action()
    if (!disposed && session === user.getSessionVersion()) await refresh()
  } catch (cause) {
    if (disposed || session !== user.getSessionVersion() || isCancel(cause)) return
    error.value = "操作失败，未模拟成功；请根据接口提示重试"
  } finally {
    if (!disposed && session === user.getSessionVersion()) busy.value = false
  }
}

async function connect(mode: "view" | "control") {
  if (!screen.value || !browser.value) return
  disconnect()
  const version = connectionVersion
  const auth = user.getSessionVersion()
  const session = browser.value.session_id
  const [{ default: Client }, result] = await Promise.all([
    import("@novnc/novnc"),
    browserTicketApi(session, mode)
  ])
  if (disposed || auth !== user.getSessionVersion() || !visible.value || version !== connectionVersion || session !== browser.value?.session_id) return
  const url = new URL("/api/v1/admin/browser/jin10/ws", window.location.href)
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:"
  const client = new Client(screen.value, url.href, { wsProtocols: ["newslens-vnc", result.data.ticket] })
  rfb = client
  client.scaleViewport = true
  client.resizeSession = false
  client.viewOnly = mode !== "control"
  client.addEventListener("connect", () => {
    if (version !== connectionVersion || disposed) return
    connectionStatus.value = mode === "control" ? "可交互：仅当前暂停的同一浏览器" : "只读画面"
  })
  client.addEventListener("disconnect", () => {
    if (version !== connectionVersion || disposed) return
    connectionStatus.value = "已断开；请显式重新连接，不会自动恢复采集"
  })
  connectionStatus.value = "连接中"
}

async function command(action: "takeover" | "resume" | "release") {
  if (!browser.value) return
  if (action !== "takeover") disconnect()
  await browserCommandApi(browser.value.session_id, action)
}

watch(visible, (value) => {
  if (!value) disconnect()
})
onMounted(() => {
  void refresh()
  if (route.query.browser === "jin10") visible.value = true
})
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(timer)
  disconnect()
})
</script>

<template>
  <section class="collection-panel panel">
    <h2>采集任务</h2>
    <p>任务由独立 worker 执行；不会生成 AI 分析。历史和全文受限时明确报错，不宣称覆盖完成。</p>
    <p>金十 HTTP 采集不启动浏览器；扫码等待不阻塞公开新闻采集。受限正文只有在保存新凭据后才可手动重试，每次最多20条。</p>
    <p role="status">
      HTTP 采集凭据：{{ auth ? authLabels[auth.status] : '正在读取' }}<template v-if="auth?.last_error">
        · {{ auth.last_error }}
      </template>
    </p>
    <p>启用的来源每 60 秒自动检查实时新文章；首次仅采最新窗口建立基线，不追溯历史。历史回补须手动启动；财联社当前可见窗口外的历史无法保证获取，窗口耗尽将明确报缺口，不反复请求空页。</p>
    <div class="actions">
      <el-select v-model="selectedSource" aria-label="采集来源" class="source-select">
        <el-option label="华尔街见闻" value="wallstreetcn" />
        <el-option label="财联社" value="cls" />
        <el-option label="金十头条" value="jin10" />
      </el-select>
      <el-button :disabled="busy || !props.enabledSources.includes(selectedSource)" @click="perform(() => startCrawlApi(selectedSource, 'incremental'))">
        立即检查实时增量
      </el-button>
      <el-button :disabled="busy || !props.enabledSources.includes(selectedSource)" @click="perform(() => startCrawlApi(selectedSource, 'backfill'))">
        启动历史回补
      </el-button>
      <el-button :disabled="busy || !props.enabledSources.includes(selectedSource)" @click="perform(() => startCrawlApi(selectedSource, 'details'))">
        重试待补全文（最多20条）
      </el-button>
      <el-button :disabled="busy || !props.enabledSources.includes('jin10')" @click="perform(startBrowserApi)">
        创建金十登录任务
      </el-button>
      <el-button @click="visible = true">
        打开金十浏览器
      </el-button>
    </div>
    <p v-if="error" role="alert">
      {{ error }}
    </p>
    <el-table :data="jobs" empty-text="暂无采集任务">
      <el-table-column prop="source" label="来源" />
      <el-table-column prop="kind" label="类型" />
      <el-table-column prop="status" label="状态" />
      <el-table-column prop="last_error" label="错误 / 待处理原因" />
      <el-table-column label="操作">
        <template #default="scope">
          <el-button v-if="['queued', 'running', 'waiting_human'].includes(scope.row.status)" :disabled="busy" @click="perform(() => cancelJobApi(scope.row.id))">
            取消
          </el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-dialog v-model="visible" title="金十同会话浏览器" width="1000px" :close-on-click-modal="false" destroy-on-close>
      <p>先创建登录任务，再连接只读画面。未登录时系统打开金十官网真实 APP 扫码框；已登录时仍保留同一浏览器，等待你明确确认。需要操作时先请求暂停并接管，再连接交互画面。二维码来自官网，本系统不生成或替换。</p>
      <p>手动登录会话最多等待 15 分钟。点击“撤销输入并验证恢复”后，系统先撤销输入，再验证登录；验证成功即结束本次登录任务并关闭会话。关闭弹窗或断线不会结束任务，也不会自动恢复采集。</p>
      <p>官网登录会话：{{ browser?.mode ?? '尚无有效会话' }}；{{ connectionStatus }}</p>
      <p role="status">
        登录校验：{{ loginCheckMessage }}
      </p>
      <p>验证后会将采集 Token 加密保存；只有 SDK 成功且凭据保存成功才完成任务。保存失败会显示任务错误，不覆盖旧有效凭据。已登录 Profile 可直接验证导出，无须退出或重新扫码；HTTP 凭据可用不代表会员全文权益已验证。</p>
      <p>校验异常不会认定你未登录，也不会自动刷新或跳转页面；同页排查后可再次点击验证。只有官网明确返回认证成功才会结束等待。</p>
      <div class="actions">
        <el-button :disabled="busy || !browser" @click="perform(() => connect('view'))">
          连接只读画面
        </el-button>
        <el-button :disabled="busy || !browser || !['running', 'waiting_human'].includes(browser.mode)" @click="perform(() => command('takeover'))">
          请求暂停并接管
        </el-button>
        <el-button :disabled="busy || browser?.mode !== 'paused'" @click="perform(() => connect('control'))">
          连接交互画面
        </el-button>
        <el-button :disabled="busy || !browser || !['paused', 'waiting_human'].includes(browser.mode)" @click="perform(() => command('resume'))">
          撤销输入并验证恢复
        </el-button>
      </div>
      <div ref="screen" class="vnc-screen" />
    </el-dialog>
  </section>
</template>

<style scoped>
.collection-panel {
  margin-top: 24px;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 12px 0;
}
.source-select {
  width: 180px;
}
.vnc-screen {
  height: 65vh;
  background: #111;
}
</style>
