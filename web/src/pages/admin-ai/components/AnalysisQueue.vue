<script setup lang="ts">
import type { JobsPage } from "@@/apis/admin/jobs"
import type { AnalysisProgress } from "../apis/analysis"
import { getJobsApi } from "@@/apis/admin/jobs"
import { usePageRequest } from "@@/composables/usePageRequest"
import { JOB_STATUSES } from "@@/utils/jobs"
import { shanghaiTime, sourceName } from "@@/utils/news"
import { useUserStore } from "@/pinia/stores/user"
import { backfillAnalysesApi, getAnalysisProgressApi } from "../apis/analysis"

const status = ref<"running" | "queued">("running")
const page = ref(1)
const data = ref<JobsPage>()
const progress = ref<AnalysisProgress>()
const startAt = ref(new Date(Date.now() - 48 * 3600_000 + 8 * 3600_000).toISOString().slice(0, 19))
const rangeEnd = ref<string>()
const message = ref("")
const request = usePageRequest()
const backfillRequest = usePageRequest()
const user = useUserStore()
const session = user.getSessionVersion()
let timer: ReturnType<typeof setInterval> | undefined
function startTime() {
  const value = new Date(`${startAt.value}+08:00`)
  return Number.isNaN(value.getTime()) || value.getTime() > Date.now() ? undefined : value.toISOString()
}
function load() {
  data.value = undefined
  progress.value = undefined
  const start = startTime()
  return request.run(async () => {
    const [jobs, stats] = await Promise.all([
      getJobsApi({ kind: "analyze_news", status: status.value, page: page.value, page_size: 10 }),
      start ? getAnalysisProgressApi({ start_at: start, end_at: rangeEnd.value }) : Promise.resolve(undefined)
    ])
    return { data: { jobs: jobs.data, progress: stats?.data } }
  }, (value) => {
    data.value = value.jobs
    progress.value = value.progress
  }, "分析队列读取失败，请刷新重试")
}
function changeRange() {
  rangeEnd.value = undefined
  message.value = ""
  void load()
}
async function backfill() {
  const start = startTime()
  message.value = ""
  if (!start) {
    message.value = "请选择不晚于当前时刻的北京时间"
    return
  }
  await backfillRequest.run(() => backfillAnalysesApi(start), (value) => {
    rangeEnd.value = value.end_at
    message.value = `已提交 ${value.submitted} 篇缺失分析；结束时间固定为 ${shanghaiTime(value.end_at)}。`
    void load()
  }, "回补提交失败，请确认实时 AI 已测试并启用后重试")
}
watch(status, () => {
  if (page.value !== 1) page.value = 1
  else void load()
})
watch(page, load)
onMounted(() => {
  void load()
  timer = setInterval(() => {
    if (!document.hidden && !request.loading.value && !backfillRequest.loading.value && user.getSessionVersion() === session) void load()
  }, 5000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <section class="panel analysis-queue" aria-label="当前分析队列">
    <div class="queue-heading">
      <div><h2>当前分析队列</h2><p>显示全量逐条分析队列，每5秒刷新；模型未返回时只显示真实阶段，不估算进度。刷新不影响未保存的模型配置。</p></div>
      <el-button :loading="request.loading.value" @click="load">
        刷新分析队列
      </el-button>
    </div>
    <div class="backfill-form">
      <h3>回补新闻分析</h3>
      <p>实时 AI 启用后自动补齐最近48小时的分析。也可按新闻发布时间选择更早起点，手动补齐至点击时刻；仅对已有全文的缺失分析入队，不重新采集、不重复已完成项。上游网络异常或拒绝请求时，任务依次等待 15 秒、1 分钟、2 分钟、6 分钟，之后每 15 分钟重试一次。可在完整任务页取消。</p>
      <label for="analysis-backfill-start">回补起点（北京时间）</label>
      <div class="range-input">
        <el-input id="analysis-backfill-start" v-model="startAt" type="datetime-local" aria-label="分析回补起点" step="1" :disabled="backfillRequest.loading.value" @change="changeRange" />
        <el-button :loading="backfillRequest.loading.value" @click="backfill">
          开始回补分析
        </el-button>
      </div>
      <p v-if="message" role="status">
        {{ message }}
      </p>
      <p v-if="backfillRequest.error.value" role="alert" class="notice error">
        {{ backfillRequest.error.value }}
      </p>
      <div v-if="progress" class="range-progress" aria-label="所选范围分析进度">
        <p>{{ shanghaiTime(progress.start_at) }} — {{ shanghaiTime(progress.end_at) }} · 按新闻篇数统计，与下方全量任务数不同</p>
        <strong>已分析 {{ progress.counts.analysed }} / {{ progress.counts.ready }} 篇可分析新闻</strong>
        <p>排队 {{ progress.counts.queued }} · 执行 {{ progress.counts.running }} · 未入队 {{ progress.counts.unsubmitted }} · 失败 {{ progress.counts.failed }} · 取消 {{ progress.counts.cancelled }} · 任务成功但当前分析失效 {{ progress.counts.succeeded }}</p>
        <small>范围内共 {{ progress.counts.total }} 篇；待全文 {{ progress.counts.missing_content }} 篇；废稿或明确付费等排除 {{ progress.counts.excluded }} 篇。已分析包括低分仅后台保留的结果。</small>
      </div>
    </div>
    <div class="queue-tabs" role="group" aria-label="分析队列状态">
      <button v-for="key in (['running', 'queued'] as const)" :key="key" :aria-pressed="status === key" @click="status = key">
        {{ JOB_STATUSES[key] }} <span>{{ data?.counts[key] ?? '—' }}</span>
      </button>
      <router-link to="/admin/jobs">
        查看全部任务 →
      </router-link>
    </div>
    <p v-if="request.loading.value" role="status">
      正在读取分析队列…
    </p>
    <p v-if="request.error.value" role="alert" class="notice error">
      {{ request.error.value }}
    </p>
    <div v-if="data" class="table-scroll">
      <el-table :data="data.items" :empty-text="status === 'running' ? '当前没有执行中的分析任务' : '当前没有排队中的分析任务'">
        <el-table-column label="当前新闻 / 任务" min-width="290">
          <template #default="scope">
            <span>{{ scope.row.news_title || '新闻标题不可用' }}</span><small v-if="scope.row.news_published_at">发布时间 {{ shanghaiTime(scope.row.news_published_at) }}</small>
            <small class="mono identifier">任务 {{ scope.row.id }}</small><small v-if="scope.row.news_id">新闻 {{ scope.row.news_id }}</small>
          </template>
        </el-table-column><el-table-column label="来源 / 入队时间" min-width="180">
          <template #default="scope">
            <span>{{ scope.row.source ? sourceName(scope.row.source) : '—' }}</span><small>{{ scope.row.enqueued_at ? shanghaiTime(scope.row.enqueued_at) : '—' }}</small>
          </template>
        </el-table-column><el-table-column label="状态 / 阶段" min-width="180">
          <template #default="scope">
            <span class="badge">{{ JOB_STATUSES[scope.row.status] ?? scope.row.status }}</span><small>{{ scope.row.display_progress.stage || '未提供阶段进度' }}</small>
          </template>
        </el-table-column>
      </el-table>
      <nav v-if="data.total" class="pagination" aria-label="分析队列分页">
        <el-button :disabled="page <= 1" @click="page--">
          上一页
        </el-button><span>第 {{ page }} 页 · 共 {{ data.total }} 项</span><el-button :disabled="page * data.page_size >= data.total" @click="page++">
          下一页
        </el-button>
      </nav>
    </div>
  </section>
</template>

<style scoped lang="scss">
.queue-heading,
.queue-tabs,
.range-input {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.queue-heading {
  justify-content: space-between;
}
h2 {
  margin: 0;
  font-size: var(--font-size-section);
}
h3 {
  font-size: var(--font-size-body);
}
p,
small {
  color: var(--muted);
}
.queue-tabs {
  margin: 16px 0;
}
.queue-tabs button {
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px 12px;
  background: none;
  font-size: var(--font-size-body);
  color: var(--ink);
  cursor: pointer;
}
.queue-tabs button[aria-pressed="true"] {
  background: #edf3f5;
  border-color: var(--ink);
  font-weight: 700;
}
.identifier,
small {
  display: block;
  overflow-wrap: anywhere;
  font-size: var(--font-size-small);
}
small {
  margin-top: 6px;
}
.table-scroll {
  overflow-x: auto;
}
.backfill-form {
  margin-top: 20px;
  padding: 16px 0;
  border-top: 1px solid var(--line);
  border-bottom: 1px solid var(--line);
}
.range-input {
  margin-top: 8px;
}
.range-input .el-input {
  max-width: 320px;
}
.range-progress {
  margin-top: 16px;
}
</style>
