<script setup lang="ts">
import type { Coverage } from "@@/apis/admin/ai"
import type { Page } from "@@/apis/admin/jobs"
import type { DailyReport } from "@@/apis/news"
import type { ReportItem } from "./apis"
import { buildAIReportApi, getAICoverageApi, retryAIJobApi } from "@@/apis/admin/ai"
import { getReportApi } from "@@/apis/news"
import ReportBody from "@@/components/ReportBody.vue"
import { usePageRequest } from "@@/composables/usePageRequest"
import { shanghaiTime, yesterdayShanghai } from "@@/utils/news"
import { getReportsApi } from "./apis"

const day = ref(yesterdayShanghai())
const coverage = ref<Coverage>()
const coverageRequest = usePageRequest()
const request = usePageRequest()
const operation = usePageRequest()
const previewRequest = usePageRequest()
const data = ref<Page<ReportItem>>()
const page = ref(1)
const filters = reactive({ date_from: "", date_to: "" })
const message = ref("")
const visible = ref(false)
const preview = ref<DailyReport>()
const states: Record<string, string> = { published: "已发布", not_due: "未到生成时间", incomplete: "未启用来源", disabled: "日报 AI 未启用", empty: "无可汇总内容", ready: "可生成", queued: "排队中", running: "生成中", failed: "生成失败", cancelled: "已取消" }
function reportError(error: string | null) {
  if (error?.endsWith("REPORT_INPUT_CHANGED")) return "入选新闻已变化，请按最新内容生成。"
  if (error?.endsWith("INCOMPLETE_RESPONSE")) return "上游未返回完整日报，重试可复用已完成的批次。"
  if (error?.endsWith("REPORT_SCHEMA_OR_REFERENCES_INVALID")) return "日报格式或引用校验未通过，可重试原任务。"
  return error || "生成失败，请查看任务记录"
}
function load() {
  data.value = undefined
  return request.run(() => getReportsApi({ ...filters, page: page.value, page_size: 15 }), value => data.value = value)
}
function check() {
  coverage.value = undefined
  void coverageRequest.run(() => getAICoverageApi(day.value), value => coverage.value = value, "入选情况读取失败，请检查日期和管理会话")
}
function generate(date: string, retryId?: string) {
  if (operation.loading.value) return
  message.value = ""
  void operation.run(() => retryId ? retryAIJobApi(retryId) : buildAIReportApi(date), () => {
    message.value = `已处理 ${date} 日报请求，请刷新记录查看进度。`
    void load()
    if (date === day.value) check()
  }, "任务未提交，请刷新记录并检查日期、入选分析和日报 AI 配置。")
}
function open(date: string) {
  visible.value = true
  preview.value = undefined
  void previewRequest.run(() => getReportApi(date), value => preview.value = value, "已发布日报读取失败")
}
watch(day, () => {
  coverage.value = undefined
  coverageRequest.invalidate()
  coverageRequest.error.value = ""
})
watch(() => [filters.date_from, filters.date_to], () => {
  if (page.value !== 1) page.value = 1
  else void load()
})
watch(page, load)
onMounted(load)
</script>

<template>
  <div class="stack">
    <div class="page-heading">
      <div><h1>日报管理</h1><p>按来源发布时间归入北京时间当天。汇总已完成的入选分析，引用校验通过后自动发布。</p></div><el-button :loading="request.loading.value" @click="load">
        刷新记录
      </el-button>
    </div><section class="panel gate">
      <div class="gate-title">
        <span class="icon" aria-hidden="true">verified</span><div><h2>按日期生成</h2><p>次日 08:00 起自动处理最近两个到期日。更早的未发布日报可在这里生成。空正文、受限或未完成分析的新闻会跳过。</p></div>
      </div><div class="toolbar">
        <input v-model="day" type="date" aria-label="日报日期"><el-button :loading="coverageRequest.loading.value" :disabled="!day" @click="check">
          查看入选情况
        </el-button><el-button type="primary" :disabled="!coverage?.can_generate || operation.loading.value" @click="generate(day)">
          生成所选日报
        </el-button>
      </div><p v-if="coverageRequest.error.value" role="alert" class="notice error">
        {{ coverageRequest.error.value }}
      </p><div v-if="coverage" class="coverage">
        <span class="badge" :class="coverage.can_generate ? 'success' : 'warning'">{{ coverage.can_generate ? '可生成' : '暂不可生成' }}</span><span>原文 {{ coverage.articles }} · 已分析 {{ coverage.analyses }}</span><span>入选 {{ coverage.selected }} · 过滤 {{ coverage.filtered }}</span><span v-if="coverage.missing_analyses">已跳过 {{ coverage.missing_analyses }} 篇未完成分析的新闻（含待补正文 {{ coverage.pending_details }} 篇、受限 {{ coverage.restricted_articles }} 篇）</span><ul v-if="coverage.blockers.length" class="blockers">
          <li v-for="blocker in coverage.blockers" :key="blocker">
            {{ blocker }}
          </li>
        </ul>
      </div>
    </section><p v-if="message" role="status" class="notice">
      {{ message }}
    </p><p v-if="request.error.value || operation.error.value" role="alert" class="notice error">
      {{ request.error.value || operation.error.value }}
    </p><section class="panel records">
      <div class="records-heading">
        <h2>日期记录</h2><div class="toolbar">
          <label>从 <input v-model="filters.date_from" type="date" aria-label="日报记录开始日期"></label><label>至 <input v-model="filters.date_to" type="date" aria-label="日报记录结束日期"></label>
        </div>
      </div><p v-if="request.loading.value" role="status">
        正在读取日报记录…
      </p><div class="table-scroll">
        <el-table :data="data?.items ?? []" empty-text="暂无日期记录">
          <el-table-column label="日期" min-width="130">
            <template #default="scope">
              <span class="mono">{{ scope.row.report_date }}</span>
            </template>
          </el-table-column><el-table-column label="状态" min-width="140">
            <template #default="scope">
              <span class="badge" :class="scope.row.state === 'published' ? 'success' : scope.row.state === 'failed' ? 'error' : 'warning'">{{ states[scope.row.state] ?? scope.row.state }}</span>
            </template>
          </el-table-column><el-table-column label="原文 / 已分析" min-width="130">
            <template #default="scope">
              {{ scope.row.coverage.articles ?? '未记录' }} / {{ scope.row.coverage.analyses ?? '未记录' }}
            </template>
          </el-table-column><el-table-column label="入选 / 过滤" min-width="120">
            <template #default="scope">
              {{ scope.row.coverage.selected }} / {{ scope.row.coverage.filtered ?? '未记录' }}
            </template>
          </el-table-column><el-table-column label="任务进度 / 发布信息" min-width="250">
            <template #default="scope">
              <p v-if="scope.row.published_report">
                版本 {{ scope.row.published_report.revision }} · {{ shanghaiTime(scope.row.published_report.published_at) }}
              </p><p v-for="blocker in scope.row.blockers" :key="blocker" class="blocker">
                {{ blocker }}
              </p><p v-if="scope.row.latest_job?.status === 'failed'" class="blocker">
                {{ reportError(scope.row.latest_job.last_error) }}
              </p><p v-else-if="scope.row.latest_job?.display_progress?.stage">
                {{ scope.row.latest_job.display_progress.stage }}
              </p><span v-else-if="scope.row.state === 'ready'">生成后自动发布</span>
            </template>
          </el-table-column><el-table-column label="操作" min-width="160">
            <template #default="scope">
              <el-button v-if="scope.row.published_report" text @click="open(scope.row.report_date)">
                查看日报
              </el-button><el-button v-if="scope.row.can_generate && scope.row.latest_job?.actions.retry && !scope.row.latest_job.last_error?.includes('REPORT_INPUT_CHANGED')" text :disabled="operation.loading.value" @click="generate(scope.row.report_date, scope.row.latest_job.id)">
                重试原任务
              </el-button><el-button v-else-if="scope.row.can_generate" text :disabled="operation.loading.value" @click="generate(scope.row.report_date)">
                生成日报
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div><nav v-if="data?.total" class="pagination">
        <el-button :disabled="page <= 1" @click="page--">
          上一页
        </el-button><span>第 {{ page }} 页 · 共 {{ data.total }} 天</span><el-button :disabled="page * data.page_size >= data.total" @click="page++">
          下一页
        </el-button>
      </nav>
    </section>
  </div><el-dialog v-model="visible" title="已发布日报" width="900px" @closed="previewRequest.invalidate()">
    <p v-if="previewRequest.loading.value" role="status">
      正在读取…
    </p><p v-else-if="previewRequest.error.value" role="alert">
      {{ previewRequest.error.value }}
    </p><ReportBody v-else-if="preview" :report="preview" />
  </el-dialog>
</template>

<style scoped lang="scss">
.stack > .page-heading {
  margin-bottom: 8px;
}
.gate-title {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 24px;
}
.gate-title > .icon {
  font-size: 28px;
  padding: 12px;
  background: #edf3f5;
  color: #003441;
  border-radius: 8px;
  box-sizing: content-box;
}
.gate-title h2 {
  margin: 0 0 4px;
}
.gate-title p {
  font-size: var(--font-size-small);
  color: var(--muted);
  margin: 0;
}
input {
  border: 1px solid var(--line);
  padding: 7px 10px;
  border-radius: 4px;
  background: #fff;
  max-width: 100%;
  box-sizing: border-box;
  font-size: var(--font-size-body);
}
.coverage {
  padding: 20px;
  margin-top: 24px;
  border: 1px solid var(--line);
  border-radius: 6px;
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  font-size: var(--font-size-body);
}
.coverage ul {
  width: 100%;
  margin: 0;
  line-height: 1.9;
}
.blockers,
.blocker {
  color: #a15a10;
}
.blocker {
  font-size: var(--font-size-small);
  margin: 4px 0;
}
.coverage p {
  margin: 0;
}
.records-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 20px;
}
.records-heading h2 {
  margin: 0;
}
.records-heading label {
  font-size: var(--font-size-body);
}
.records {
  padding-bottom: 8px;
}
.el-table p {
  margin-bottom: 4px;
  font-size: var(--font-size-small);
}
.notice {
  font-size: var(--font-size-small);
}
@media (max-width: 767px) {
  .gate-title {
    align-items: flex-start;
  }
  .gate-title h2 {
    font-size: 18px;
  }
  .gate .toolbar {
    align-items: stretch;
  }
  .gate .toolbar > input {
    width: 100%;
  }
  .gate .toolbar > .el-button {
    width: 100%;
  }
  .records-heading > .toolbar {
    width: 100%;
  }
  .records-heading label {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
  }
  .records-heading input {
    flex: 1;
  }
}
</style>
