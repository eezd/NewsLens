<script setup lang="ts">
import type { JobsPage } from "@@/apis/admin/jobs"
import { retryAIJobApi } from "@@/apis/admin/ai"
import { cancelJobApi, getJobsApi } from "@@/apis/admin/jobs"
import { usePageRequest } from "@@/composables/usePageRequest"
import { JOB_KINDS, JOB_STATUSES } from "@@/utils/jobs"
import { NEWS_SOURCES, shanghaiTime, sourceName } from "@@/utils/news"

const filters = reactive({ kind: "", source: "", status: "" })
const page = ref(1)
const data = ref<JobsPage>()
const request = usePageRequest()
const operation = usePageRequest()
const message = ref("")
function load() {
  data.value = undefined
  return request.run(() => getJobsApi({ ...filters, page: page.value, page_size: 20 }), value => data.value = value)
}
function cancel(id: string) {
  const job = data.value?.items.find(item => item.id === id)
  if (!job) return
  if (!job.actions.cancel || operation.loading.value) return
  void operation.run(() => cancelJobApi(job.id), () => {
    message.value = "已取消任务；不会自动重建。"
    void load()
  }, "取消失败，请刷新任务状态")
}
function retry(id: string) {
  const job = data.value?.items.find(item => item.id === id)
  if (!job) return
  if (!job.actions.retry || operation.loading.value) return
  void operation.run(() => retryAIJobApi(job.id), () => {
    message.value = "已显式建立重试任务，继续使用原快照。"
    void load()
  }, "重试失败；仅失败 AI 任务可以重试")
}
watch(filters, () => {
  if (page.value !== 1) page.value = 1
  else void load()
})
watch(page, load)
onMounted(load)
</script>

<template>
  <div class="stack">
    <div class="page-heading">
      <div><h1>任务队列</h1><p>跟踪全部持久任务、真实进度与人工等待。</p></div><el-button :loading="request.loading.value" @click="load">
        刷新队列
      </el-button>
    </div><div class="stats">
      <button v-for="status in ['queued', 'running', 'waiting_human', 'failed']" :key="status" class="panel" :class="{ active: filters.status === status }" @click="filters.status = filters.status === status ? '' : status">
        <span>{{ JOB_STATUSES[status] }}</span><b>{{ data?.counts[status] ?? '—' }}</b>
      </button>
    </div><section class="panel">
      <div class="filters">
        <el-select v-model="filters.kind" placeholder="全部类型" aria-label="任务类型" clearable>
          <el-option v-for="(label, key) in JOB_KINDS" :key="key" :value="key" :label="label" />
        </el-select><el-select v-model="filters.source" placeholder="全部来源" aria-label="任务来源" clearable>
          <el-option v-for="source in NEWS_SOURCES" :key="source" :value="source" :label="sourceName(source)" />
        </el-select>
      </div><div class="status-tabs" role="group" aria-label="任务状态筛选">
        <button :class="{ active: !filters.status }" @click="filters.status = ''">
          全部 <span>{{ data ? Object.values(data.counts).reduce((sum, n) => sum + n, 0) : '—' }}</span>
        </button><button v-for="(label, key) in JOB_STATUSES" :key="key" :class="{ active: filters.status === key }" @click="filters.status = key">
          {{ label }} <span>{{ data?.counts[key] ?? '—' }}</span>
        </button>
      </div><p v-if="request.loading.value" role="status">
        正在读取任务…
      </p><p v-if="request.error.value || operation.error.value" role="alert" class="notice error">
        {{ request.error.value || operation.error.value }}
      </p><p v-if="message" role="status" class="notice">
        {{ message }}
      </p><div class="table-scroll">
        <el-table :data="data?.items ?? []" empty-text="暂无符合条件的任务">
          <el-table-column label="任务" min-width="210">
            <template #default="scope">
              <strong>{{ JOB_KINDS[scope.row.kind] ?? scope.row.kind }}</strong><span class="job-id mono">{{ scope.row.id }}</span><small v-if="scope.row.news_id">新闻 {{ scope.row.news_id }}</small><small v-if="scope.row.report_date">日报 {{ scope.row.report_date }}</small>
            </template>
          </el-table-column><el-table-column label="来源 / 时间" min-width="160">
            <template #default="scope">
              <span>{{ scope.row.source ? sourceName(scope.row.source) : '系统任务' }}</span><small>{{ scope.row.enqueued_at ? shanghaiTime(scope.row.enqueued_at) : '—' }}</small>
            </template>
          </el-table-column><el-table-column label="状态" min-width="120">
            <template #default="scope">
              <span class="badge" :class="scope.row.status === 'succeeded' ? 'success' : scope.row.status === 'failed' ? 'error' : scope.row.status === 'waiting_human' ? 'warning' : ''">{{ JOB_STATUSES[scope.row.status] ?? scope.row.status }}</span>
            </template>
          </el-table-column><el-table-column label="进度 / 原因" min-width="230">
            <template #default="scope">
              <el-progress v-if="scope.row.display_progress.percent != null && scope.row.display_progress.total != null && scope.row.display_progress.total > 0" :percentage="scope.row.display_progress.percent" :stroke-width="4" /><span v-if="scope.row.display_progress.completed != null && scope.row.display_progress.total != null">{{ scope.row.display_progress.completed }} / {{ scope.row.display_progress.total }}</span><small>{{ scope.row.display_progress.stage || '未提供阶段进度' }}</small><small v-if="scope.row.last_error" class="error-code">{{ scope.row.last_error }}</small>
            </template>
          </el-table-column><el-table-column label="操作" min-width="150">
            <template #default="scope">
              <el-button v-if="scope.row.actions.cancel" text :disabled="operation.loading.value" @click="cancel(scope.row.id)">
                取消
              </el-button><el-button v-if="scope.row.actions.retry" text :disabled="operation.loading.value" @click="retry(scope.row.id)">
                显式重试
              </el-button><router-link v-if="scope.row.actions.open_browser" to="/admin/sources?browser=jin10">
                打开接管 →
              </router-link>
            </template>
          </el-table-column>
        </el-table>
      </div><nav v-if="data?.total" class="pagination">
        <el-button :disabled="page <= 1" @click="page--">
          上一页
        </el-button><span>第 {{ page }} 页 · 共 {{ data.total }} 项</span><el-button :disabled="page * data.page_size >= data.total" @click="page++">
          下一页
        </el-button>
      </nav>
    </section><aside class="notice">
      统计按当前类型和来源汇总，不受状态筛选与分页影响。只有真实完成量和总量齐备才显示百分比。分析和日报遇到上游网络异常或拒绝请求会自动排队重试，可随时取消。取消不自动重建，只有失败的 AI 任务可显式重试。
    </aside>
  </div>
</template>

<style scoped lang="scss">
.stack > .page-heading {
  margin-bottom: 8px;
}
.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 24px;
}
.stats button {
  text-align: left;
}
.stats button.active {
  border-color: #003441;
  background: #edf3f5;
}
.stats span {
  font-size: var(--font-size-small);
  color: var(--muted);
}
.stats b {
  display: block;
  font:
    28px "Spline Sans Mono",
    monospace;
  color: var(--ink);
  margin-top: 12px;
}
.status-tabs {
  display: flex;
  gap: 16px;
  overflow-x: auto;
  margin: 24px 0 0;
  border-bottom: 1px solid var(--line);
  white-space: nowrap;
}
.status-tabs button {
  border: 0;
  border-bottom: 2px solid transparent;
  background: none;
  padding: 12px 0;
  color: var(--muted);
  font-size: var(--font-size-body);
}
.status-tabs button.active {
  border-color: #003441;
  color: var(--ink);
  font-weight: 700;
}
.status-tabs span {
  font:
    var(--font-size-small) "Spline Sans Mono",
    monospace;
  background: #edeef0;
  padding: 2px 5px;
  margin-left: 4px;
  border-radius: 4px;
}
.job-id {
  display: block;
  font-size: var(--font-size-small);
  color: var(--muted);
  margin-top: 4px;
}
small {
  display: block;
  color: var(--muted);
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
}
.el-table :deep(.el-progress__text) {
  // Element Plus 根据进度条宽度写入内联字号，需保持辅助文字的可读下限。
  font-size: var(--font-size-small) !important;
}
.error-code {
  color: #ba1a1a;
  margin-top: 4px;
}
.el-table a {
  font-size: var(--font-size-small);
  color: var(--ink);
}
.el-table .el-button {
  padding: 5px;
  font-size: var(--font-size-small);
}
.notice {
  font-size: var(--font-size-small);
}
@media (max-width: 1050px) {
  .stats {
    gap: 12px;
  }
  .stats .panel {
    padding: 16px;
  }
}
@media (max-width: 767px) {
  .stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .stats b {
    font-size: 24px;
  }
}
</style>
