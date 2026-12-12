<script setup lang="ts">
import type { SourceState, Status } from "./apis"
import { usePageRequest } from "@@/composables/usePageRequest"
import { shanghaiTime, sourceName } from "@@/utils/news"
import { isAxiosError, isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"
import { getSourcesApi, getStatusApi, patchSourceApi } from "./apis"
import CrawlingPanel from "./components/CrawlingPanel.vue"
import RateLimitSettings from "./components/RateLimitSettings.vue"
import SourceWeightSettings from "./components/SourceWeightSettings.vue"

const user = useUserStore()
const sources = ref<SourceState[]>([])
const status = ref<Status>()
const request = usePageRequest()
const rateSource = ref("")
const weightSource = ref<SourceState>()
const selected = ref<SourceState>()
const startAt = ref("")
const enabled = ref(false)
const saving = ref(false)
const message = ref("")
const saveError = ref("")
let disposed = false
function load() {
  return request.run(async () => {
    const [state, items] = await Promise.all([getStatusApi(), getSourcesApi()])
    return { data: { state: state.data, items: items.data } }
  }, (data) => {
    status.value = data.state
    sources.value = data.items
  }, "运行状态读取失败，请检查 API、数据库和 Redis")
}
function weightSaved(weight: number) {
  if (!weightSource.value) return
  const source = weightSource.value.source
  sources.value = sources.value.map(item => item.source === source ? { ...item, weight } : item)
  weightSource.value = undefined
  message.value = "来源权重已保存；仅影响 AI 生成，不影响采集。"
}
function edit(item: SourceState) {
  selected.value = item
  startAt.value = new Date(new Date(item.backfill_start_at).getTime() + 8 * 3600000).toISOString().slice(0, 19)
  enabled.value = item.enabled
  saveError.value = ""
}
async function save() {
  if (saving.value || !selected.value || !startAt.value) return
  saveError.value = ""
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(startAt.value)) {
    saveError.value = "请选择有效的北京时间起点。"
    return
  }
  saving.value = true
  const session = user.getSessionVersion()
  try {
    const response = await patchSourceApi(selected.value.source, { enabled: enabled.value, backfill_start_at: `${startAt.value.length === 16 ? `${startAt.value}:00` : startAt.value}+08:00` })
    if (disposed || session !== user.getSessionVersion()) return
    sources.value = sources.value.map(item => item.source === response.data.source ? response.data : item)
    selected.value = undefined
    message.value = "来源设置已保存；启用来源将每 60 秒检查实时新文章，历史回补仍须手动启动，不删除历史数据。"
  } catch (cause) {
    if (!disposed && session === user.getSessionVersion() && !isCancel(cause)) saveError.value = isAxiosError(cause) && cause.response?.status === 409 ? "存在该来源或日报的未结束任务，请先结束或取消相关任务，再保存。" : "保存失败，请检查来源设置。未模拟成功。"
  } finally {
    if (!disposed && session === user.getSessionVersion()) saving.value = false
  }
}
onMounted(load)
onBeforeUnmount(() => {
  disposed = true
})
</script>

<template>
  <div class="stack">
    <div class="page-heading">
      <div><h1>系统状态与来源管理</h1><p>观察运行状态，管理采集来源与人工接管。</p></div><el-button :loading="request.loading.value" @click="load">
        <span class="icon" aria-hidden="true">refresh</span>刷新状态
      </el-button>
    </div>
    <p v-if="request.error.value" role="alert" class="notice error">
      {{ request.error.value }}
    </p><p v-if="request.loading.value && !status" role="status">
      正在读取管理状态…
    </p>
    <template v-if="status">
      <div class="status-grid">
        <section class="panel">
          <div class="status-title">
            <span class="icon" aria-hidden="true">dns</span><h3>基础服务</h3>
          </div><dl>
            <div>
              <dt>PostgreSQL</dt><dd :class="{ good: status.database }">
                {{ status.database ? '已连接' : '不可用' }}
              </dd>
            </div><div>
              <dt>Redis</dt><dd :class="{ good: status.redis }">
                {{ status.redis ? '已连接' : '不可用' }}
              </dd>
            </div><div><dt>检查时间</dt><dd>{{ shanghaiTime(status.checked_at) }}</dd></div>
          </dl>
        </section><section class="panel">
          <div class="status-title">
            <span class="icon" aria-hidden="true">neurology</span><h3>AI 引擎</h3>
          </div><p>{{ status.ai.master_key_ready ? '加密主密钥就绪' : '主密钥未就绪' }} · {{ status.ai.available ? '能力可用' : '能力不可用' }}</p><dl><div><dt>实时分析</dt><dd>{{ status.ai.realtime.enabled ? '已启用' : status.ai.realtime.verified ? '已测试 / 未启用' : status.ai.realtime.configured ? '待测试' : '未配置' }}</dd></div><div><dt>每日归纳</dt><dd>{{ status.ai.daily.enabled ? '已启用' : status.ai.daily.verified ? '已测试 / 未启用' : status.ai.daily.configured ? '待测试' : '未配置' }}</dd></div></dl>
        </section><section class="panel">
          <div class="status-title">
            <span class="icon" aria-hidden="true">memory</span><h3>Worker</h3><span class="badge" :class="status.worker.online ? 'success' : 'error'">{{ status.worker.online ? '在线' : '离线' }}</span>
          </div><p class="muted">
            独立进程，持久队列执行。
          </p><p class="mono heartbeat">
            {{ status.worker.last_heartbeat_at ? shanghaiTime(status.worker.last_heartbeat_at) : '尚无心跳' }}
          </p><router-link to="/admin/jobs">
            查看任务队列 →
          </router-link>
        </section>
      </div>
    </template>
    <section>
      <div class="section-heading">
        <h2>新闻来源</h2><span class="muted">按来源独立配置 · 启用后自动实时采集</span>
      </div><p v-if="message" role="status" class="notice">
        {{ message }}
      </p><div class="source-grid">
        <article v-for="item in sources" :key="item.source" class="panel source-card">
          <header><span class="source-monogram">{{ sourceName(item.source).slice(0, 1) }}</span><div><h3>{{ sourceName(item.source) }}</h3><span class="mono source-key">{{ item.source }}</span></div><span class="badge" :class="item.enabled ? 'success' : ''">{{ item.enabled ? '已启用' : '已停用' }}</span></header><div class="source-state">
            <span class="badge" :class="item.adapter_ready ? 'success' : 'warning'">{{ item.adapter_ready ? '适配器就绪' : '适配器未就绪' }}</span><span>登录：{{ item.login_state }}</span>
          </div><p class="source-description">
            {{ item.status_message || '暂无额外状态信息' }}
          </p><details v-if="item.incremental_checkpoint?.coverage_gaps?.length" class="notice warning">
            <summary>曾发现实时覆盖缺口（{{ item.incremental_checkpoint.coverage_gaps.length }} 段）</summary>
            <p v-for="(gap, index) in item.incremental_checkpoint.coverage_gaps" :key="index">
              {{ shanghaiTime(gap[0]) }} — {{ shanghaiTime(gap[1]) }}
            </p>
            <p>官网可见窗口未衔接；记录不会自动当作已补齐，日报仍按实际覆盖证明判定。</p>
          </details><div class="counts">
            <div><b>{{ item.counts.articles }}</b><span>原文</span></div><div><b>{{ item.counts.ready }}</b><span>完整正文</span></div><div><b>{{ item.counts.pending }}</b><span>待补</span></div><div><b>{{ item.counts.restricted }}</b><span>受限</span></div>
          </div><dl><div><dt>AI 来源权重</dt><dd>{{ item.weight }} / 10</dd></div><div><dt>回补起点</dt><dd>{{ shanghaiTime(item.backfill_start_at) }}</dd></div><div><dt>最近成功</dt><dd>{{ item.last_success_at ? shanghaiTime(item.last_success_at) : '尚无成功记录' }}</dd></div></dl><el-button @click="edit(item)">
            设置 {{ sourceName(item.source) }}
          </el-button><el-button @click="rateSource = item.source">
            请求限流 · {{ sourceName(item.source) }}
          </el-button><el-button @click="weightSource = item">
            来源权重 · {{ sourceName(item.source) }}
          </el-button>
        </article>
      </div><p v-if="!request.loading.value && !sources.length" class="empty-state panel">
        暂无来源配置
      </p>
    </section>
    <CrawlingPanel :enabled-sources="sources.filter(item => item.enabled).map(item => item.source)" />
    <aside class="notice warning">
      启用来源后，worker 每 60 秒检查实时增量；首轮仅最新窗口，历史回补始终手动触发。停用不删除历史数据且可在采集中保存；修改回补起点仍须相关任务结束。AI 来源权重可独立保存。
    </aside>
  </div>
  <SourceWeightSettings v-if="weightSource" :key="weightSource.source" :source="weightSource.source" :initial-weight="weightSource.weight" @close="weightSource = undefined" @saved="weightSaved" />
  <RateLimitSettings v-if="rateSource" :key="rateSource" :source="rateSource" @close="rateSource = ''" />
  <el-dialog :model-value="!!selected" :title="`来源设置 · ${selected ? sourceName(selected.source) : ''}`" width="520px" :close-on-click-modal="!saving" @update:model-value="value => { if (!value && !saving) selected = undefined }">
    <el-form :disabled="saving" label-position="top" @submit.prevent="save">
      <el-form-item label="启用来源">
        <el-switch v-model="enabled" />
      </el-form-item><el-form-item label="回补起点（北京时间 UTC+8）">
        <el-input v-model="startAt" type="datetime-local" aria-label="回补起点" step="1" />
      </el-form-item><p class="muted">
        仅修改该来源。启用后自动检查实时新文章；向后调整起点不删除数据，也不自动启动历史回补。
      </p><p v-if="saveError" role="alert" class="notice error">
        {{ saveError }}
      </p><el-button type="primary" native-type="submit" :loading="saving" :disabled="!startAt">
        保存来源设置
      </el-button>
    </el-form>
  </el-dialog>
</template>

<style scoped lang="scss">
.stack > .page-heading {
  margin-bottom: 8px;
}
.status-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px;
}
.status-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 20px;
  color: var(--ink);
}
.status-title h3 {
  margin: 0;
  flex: 1;
}
.status-grid p {
  font-size: var(--font-size-small);
}
.status-grid a {
  font-size: var(--font-size-small);
  color: var(--ink);
}
dl {
  margin: 16px 0 0;
  font-size: var(--font-size-small);
}
dl > div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin: 8px 0;
}
dt {
  color: var(--muted);
}
dd {
  margin: 0;
  text-align: right;
  font-family: "Spline Sans Mono", monospace;
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
}
.good {
  color: #0d7a5f;
}
.heartbeat {
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
}
.section-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 12px 0 20px;
  gap: 8px;
}
.section-heading h2 {
  margin: 0;
}
.section-heading span {
  font-size: var(--font-size-small);
}
.source-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 24px;
}
.source-card header {
  display: flex;
  gap: 12px;
  align-items: center;
}
.source-card header > .badge {
  margin-left: auto;
}
.source-monogram {
  width: 40px;
  height: 40px;
  border: 1px solid var(--line);
  border-radius: 8px;
  display: grid;
  place-items: center;
  color: var(--ink);
  font-weight: 700;
  font-size: 20px;
}
.source-key {
  font-size: var(--font-size-small);
  color: var(--muted);
}
.source-card h3 {
  margin: 0;
}
.source-state {
  display: flex;
  gap: 12px;
  align-items: center;
  margin: 20px 0 12px;
  font-size: var(--font-size-small);
}
.source-description {
  min-height: 40px;
  font-size: var(--font-size-body);
  color: var(--muted);
}
.counts {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 8px;
  border-block: 1px solid #e1e5e7;
  padding: 16px 0;
}
.counts b,
.counts span {
  display: block;
}
.counts b {
  font:
    20px "Spline Sans Mono",
    monospace;
  color: var(--ink);
}
.counts span {
  font-size: var(--font-size-small);
  color: var(--muted);
  margin-top: 4px;
}
.source-card > .el-button {
  margin-top: 12px;
  width: 100%;
}
.notice {
  font-size: var(--font-size-small);
}
@media (max-width: 1050px) {
  .status-grid {
    gap: 12px;
    grid-template-columns: 1fr;
  }
  .status-grid .panel {
    padding: 20px;
  }
  .source-grid {
    gap: 16px;
  }
}
@media (max-width: 767px) {
  .source-grid {
    grid-template-columns: 1fr;
  }
  .section-heading {
    align-items: flex-start;
  }
  .section-heading span {
    font-size: var(--font-size-small);
  }
}
</style>
