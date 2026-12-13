<script setup lang="ts">
import type { AIConfig, AIEffort, AIProtocol, AIPurpose, AIState } from "@@/apis/admin/ai"
import {
  enableAIApi,
  getAIModelsApi,
  getAISettingsApi,
  getAnalysisConcurrencyApi,
  saveAISettingsApi,
  saveAnalysisConcurrencyApi,
  testAISettingsApi
} from "@@/apis/admin/ai"
import { usePageRequest } from "@@/composables/usePageRequest"
import { isAxiosError, isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"
import AnalysisQueue from "./components/AnalysisQueue.vue"

interface FormState {
  saved: string
  config: AIConfig
  key: string
  models: { id: string }[]
  busy: boolean
  message: string
  error: string
}
function blank(): FormState {
  return {
    saved: "",
    config: { protocol: "openai_chat", base_url: "", model_id: "", reasoning_effort: "off" },
    key: "",
    models: [],
    busy: false,
    message: "",
    error: ""
  }
}
const forms = reactive<Record<AIPurpose, FormState>>({ realtime: blank(), daily: blank() })
const states = reactive<Record<AIPurpose, AIState>>({
  realtime: { configured: false, enabled: false, verified: false },
  daily: { configured: false, enabled: false, verified: false }
})
const user = useUserStore()
const request = usePageRequest()
const concurrencyRequest = usePageRequest()
const maxConcurrency = ref<number | undefined>(1)
const savedConcurrency = ref<number>()
const concurrencySaved = ref(false)
let disposed = false
const dirty = (purpose: AIPurpose) => !!forms[purpose].key || (!!forms[purpose].saved && JSON.stringify(forms[purpose].config) !== forms[purpose].saved)
const protocols: { label: string, value: AIProtocol }[] = [
  { label: "OpenAI Responses", value: "openai_responses" },
  { label: "OpenAI Chat Completions", value: "openai_chat" },
  { label: "Anthropic Messages", value: "anthropic_messages" }
]
const efforts: { label: string, value: AIEffort }[] = [
  { label: "关闭", value: "off" },
  { label: "Low", value: "low" },
  { label: "Medium", value: "medium" },
  { label: "High", value: "high" },
  { label: "XHigh", value: "xhigh" },
  { label: "Max", value: "max" }
]

function setMessage(purpose: AIPurpose, value: AIState) {
  states[purpose] = value
}
async function load() {
  concurrencySaved.value = false
  await Promise.all([loadModelsConfig(), concurrencyRequest.run(getAnalysisConcurrencyApi, (data) => {
    maxConcurrency.value = savedConcurrency.value = data.max_concurrency
  }, "并发设置读取失败，请重试")])
}
async function saveConcurrency() {
  const value = maxConcurrency.value
  if (concurrencyRequest.loading.value || typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > 32) return
  concurrencySaved.value = false
  await concurrencyRequest.run(() => saveAnalysisConcurrencyApi(value), (data) => {
    maxConcurrency.value = savedConcurrency.value = data.max_concurrency
    concurrencySaved.value = true
  }, "并发设置保存失败，请重试")
}
async function loadModelsConfig() {
  await request.run(getAISettingsApi, (data) => {
    for (const purpose of ["realtime", "daily"] as const) {
      const state = data[purpose]
      states[purpose] = state
      if (state.config) forms[purpose].config = { ...state.config }
      forms[purpose].saved = JSON.stringify(forms[purpose].config)
    }
  }, "AI 配置读取失败，请检查管理会话和服务状态")
}
async function run(purpose: AIPurpose, action: () => Promise<{ data: AIState }>, success: string, saved?: string) {
  const form = forms[purpose]
  if (form.busy) return
  const session = user.getSessionVersion()
  form.busy = true
  form.error = ""
  form.message = ""
  try {
    const result = await action()
    if (disposed || session !== user.getSessionVersion()) return
    setMessage(purpose, result.data)
    if (saved) form.saved = saved
    form.key = ""
    form.message = success
  } catch (cause) {
    if (disposed || session !== user.getSessionVersion() || isCancel(cause)) return
    const data: unknown = isAxiosError(cause) ? cause.response?.data : undefined
    form.error = typeof data === "object" && data !== null && "message" in data && typeof data.message === "string" ? data.message : "操作失败，请检查协议、地址、模型与思考强度；不会回显 Key。"
  } finally {
    if (!disposed && session === user.getSessionVersion()) form.busy = false
  }
}
async function save(purpose: AIPurpose) {
  const form = forms[purpose]
  const config = { ...form.config }
  const key = form.key
  await run(purpose, () => saveAISettingsApi(purpose, config, key), "配置已加密保存。请加载模型并测试配置后启用。", JSON.stringify(config))
}
async function loadModels(purpose: AIPurpose) {
  const form = forms[purpose]
  if (form.busy) return
  const session = user.getSessionVersion()
  form.busy = true
  form.error = ""
  form.message = ""
  try {
    const response = await getAIModelsApi(purpose)
    if (disposed || session !== user.getSessionVersion()) return
    form.models = response.data
    form.message = `已读取 ${form.models.length} 个模型；模型列表不包含能力保证。`
  } catch (cause) {
    if (disposed || session !== user.getSessionVersion() || isCancel(cause)) return
    form.error = "模型列表读取失败，请确认已保存协议、URL 和 Key。"
  } finally {
    if (!disposed && session === user.getSessionVersion()) form.busy = false
  }
}
async function verify(purpose: AIPurpose) {
  if (dirty(purpose)) return
  await run(purpose, () => testAISettingsApi(purpose), "连接、模型输出及当前思考配置测试通过。")
}
async function toggle(purpose: AIPurpose, enabled: boolean) {
  if (enabled && dirty(purpose)) return
  await run(purpose, () => enableAIApi(purpose, enabled), enabled ? "已启用；仅新任务自动使用此配置。" : "已停用；已排队任务继续使用固定快照。")
}
onMounted(load)
onBeforeUnmount(() => {
  disposed = true
  forms.realtime.key = ""
  forms.daily.key = ""
})
watch(() => user.getSessionVersion(), () => {
  forms.realtime.key = ""
  forms.daily.key = ""
})
</script>

<template>
  <div class="stack">
    <div class="page-heading">
      <div><h1>AI 引擎配置</h1><p>两条独立链路，精确控制模型与推理策略。</p></div><el-button :loading="request.loading.value || concurrencyRequest.loading.value" :disabled="forms.realtime.busy || forms.daily.busy || concurrencyRequest.loading.value || (savedConcurrency !== undefined && maxConcurrency !== savedConcurrency) || dirty('realtime') || dirty('daily')" @click="load">
        刷新配置
      </el-button>
    </div><p v-if="request.error.value" role="alert" class="notice error">
      {{ request.error.value }}
    </p><div class="pipelines">
      <el-card v-for="purpose in (['realtime', 'daily'] as const)" :key="purpose" shadow="never">
        <template #header>
          <div class="pipeline-title">
            <span class="icon" aria-hidden="true">{{ purpose === 'realtime' ? 'bolt' : 'auto_awesome' }}</span><div><h2>{{ purpose === "realtime" ? "实时逐条分析" : "每日完整日报" }}</h2><span>{{ purpose === 'realtime' ? 'REALTIME ANALYSIS' : 'DAILY SYNTHESIS' }}</span></div><span class="badge" :class="states[purpose].enabled ? 'success' : ''">{{ states[purpose].enabled ? '已启用' : '未启用' }}</span>
          </div>
        </template>
        <el-form v-if="purpose === 'realtime'" label-position="top" @submit.prevent="saveConcurrency">
          <el-form-item label="最大并发数">
            <el-input-number v-model="maxConcurrency" aria-label="实时分析最大并发数" :min="1" :max="32" :step="1" step-strictly :disabled="savedConcurrency === undefined || concurrencyRequest.loading.value" />
            <small>默认 1，最多 32 个逐条分析任务；多个 worker 共享此上限。调低后等待在途任务完成，不中断分析。保存并发不影响 Key、模型测试或启停状态。</small>
          </el-form-item>
          <el-button :loading="concurrencyRequest.loading.value" :disabled="savedConcurrency === undefined || maxConcurrency === undefined || maxConcurrency === savedConcurrency" @click="saveConcurrency">
            保存并发设置
          </el-button>
          <p v-if="concurrencyRequest.error.value" role="alert">
            {{ concurrencyRequest.error.value }}
          </p>
          <p v-if="concurrencySaved && maxConcurrency === savedConcurrency" role="status">
            并发设置已保存，worker 将动态应用。
          </p>
        </el-form>
        <el-form :disabled="forms[purpose].busy" label-position="top" @submit.prevent="save(purpose)">
          <el-form-item label="接口规范">
            <el-select v-model="forms[purpose].config.protocol" aria-label="接口规范">
              <el-option v-for="protocol in protocols" :key="protocol.value" :label="protocol.label" :value="protocol.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="Base URL">
            <el-input v-model.trim="forms[purpose].config.base_url" placeholder="https://api.example.com/v1" />
          </el-form-item>
          <el-form-item label="上游 Key">
            <el-input v-model="forms[purpose].key" type="password" show-password autocomplete="new-password" :placeholder="states[purpose].has_key ? '留空保持现有 Key；新 Key 保存后覆盖' : '首次保存必须填写'" />
          </el-form-item>
          <div class="controls">
            <el-button :loading="forms[purpose].busy" @click="save(purpose)">
              加密保存
            </el-button>
            <el-button :loading="forms[purpose].busy" :disabled="!states[purpose].configured" @click="loadModels(purpose)">
              读取模型列表
            </el-button>
          </div>
          <el-form-item label="模型（由上游列表选择）">
            <el-select v-model="forms[purpose].config.model_id" filterable :disabled="!forms[purpose].models.length">
              <el-option v-for="model in forms[purpose].models" :key="model.id" :label="model.id" :value="model.id" />
            </el-select>
            <small>模型必须从上游列表中选择；列表不声明思考强度支持情况，仍须运行配置测试。</small>
          </el-form-item>
          <el-form-item label="思考强度">
            <el-select v-model="forms[purpose].config.reasoning_effort">
              <el-option v-for="effort in efforts" :key="effort.value" :label="effort.label" :value="effort.value" />
            </el-select>
          </el-form-item>
          <el-button type="primary" :loading="forms[purpose].busy" @click="save(purpose)">
            保存模型设置
          </el-button>
          <el-button :loading="forms[purpose].busy" :disabled="!states[purpose].configured || dirty(purpose)" @click="verify(purpose)">
            连接与强度测试
          </el-button>
          <el-button :loading="forms[purpose].busy" :disabled="!states[purpose].enabled && (!states[purpose].verified || dirty(purpose))" @click="toggle(purpose, !states[purpose].enabled)">
            {{ states[purpose].enabled ? "停用" : "测试后启用" }}
          </el-button>
        </el-form>
        <p v-if="dirty(purpose)" class="notice warning">
          有未保存变更。保存并重新测试后才可启用。
        </p>
        <p>状态：{{ states[purpose].enabled ? "已启用" : "未启用" }}；{{ states[purpose].verified ? `已测试 ${states[purpose].verified_at ?? ""}` : "尚未通过测试" }}</p>
        <p v-if="forms[purpose].message" role="status">
          {{ forms[purpose].message }}
        </p>
        <p v-if="forms[purpose].error" role="alert">
          {{ forms[purpose].error }}
        </p>
        <div class="skill-link">
          <span>当前 SKILL：{{ states[purpose].skill ? `revision ${states[purpose].skill.revision}` : '待加载' }}</span><router-link :to="{ path: '/admin/skills', query: { purpose } }">
            管理 SKILL →
          </router-link>
        </div>
      </el-card>
    </div><AnalysisQueue /><aside class="notice">
      <h3>安全与验证</h3><p>Key 仅加密保存，不回显、不持久化到浏览器。模型必须从上游列表选择；模型列表不能证明思考强度兼容性。配置测试通过后方可启用。</p><p>Qwen 3.5 2B 量化仅支持 OpenAI Chat 与关闭思考。服务端通过真实请求验证零推理 token，不依据模型名称推断。</p><p>SKILL 可在线编辑，版本只影响未来任务，不更改已排队的固定快照，也不代表重新通过模型测试。</p>
    </aside>
  </div>
</template>

<style scoped lang="scss">
.stack > .page-heading {
  margin-bottom: 8px;
}
.pipelines {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 24px;
  min-width: 0;
}
.el-card {
  min-width: 0;
}
.pipeline-title {
  display: flex;
  align-items: center;
  gap: 12px;
}
.pipeline-title > .icon {
  background: #edf3f5;
  padding: 10px;
  border-radius: 8px;
  box-sizing: content-box;
  color: var(--ink);
}
.pipeline-title h2 {
  font-size: var(--font-size-section);
  margin: 0;
}
.pipeline-title > div > span {
  font-size: var(--font-size-small);
  letter-spacing: 1px;
  color: var(--muted);
}
.pipeline-title > .badge {
  margin-left: auto;
  font-size: var(--font-size-small);
}
.controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 20px;
}
.el-form-item small {
  font-size: var(--font-size-small);
  color: var(--muted);
  line-height: 1.7;
  margin-top: 6px;
}
.el-select {
  width: 100%;
}
.el-form > .el-button {
  margin: 0 8px 8px 0;
}
.el-card p {
  font-size: var(--font-size-small);
  line-height: 1.8;
}
.skill-link {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 24px;
  border-top: 1px solid var(--line);
  padding-top: 16px;
  font-size: var(--font-size-small);
}
.skill-link a {
  color: var(--ink);
}
.notice {
  font-size: var(--font-size-small);
}
.notice p:last-child {
  margin-bottom: 0;
}
@media (max-width: 1100px) {
  .pipelines {
    grid-template-columns: 1fr;
  }
}
</style>
