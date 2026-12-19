<script setup lang="ts">
import type { Page } from "@@/apis/admin/jobs"
import type { NewsDetail, NewsItem } from "./apis"
import { analyzeNewsApi, retryAIJobApi } from "@@/apis/admin/ai"
import AnalysisBody from "@@/components/AnalysisBody.vue"
import { usePageRequest } from "@@/composables/usePageRequest"
import { categoryName, NEWS_CATEGORIES, NEWS_SOURCES, safeNewsUrl, shanghaiTime, sourceName } from "@@/utils/news"
import { discardNewsApi, getNewsApi, getNewsDetailApi } from "./apis"

const filters = reactive({ q: "", source: "", date_from: "", date_to: "", category: "", analysis_status: "" })
const page = ref(1)
const data = ref<Page<NewsItem>>()
const selected = ref<string[]>([])
const request = usePageRequest()
const operation = usePageRequest()
const previewRequest = usePageRequest()
const preview = ref<NewsDetail>()
const discardReason = ref("")
const visible = ref(false)
const message = ref("")
const statuses: Record<string, string> = { low_weight: "低权重（已隐藏）", discarded: "废稿", missing_content: "正文未齐", unanalysed: "待分析", queued: "已排队", running: "分析中", analysed: "已分析", failed: "分析失败", cancelled: "已取消" }
function load() {
  selected.value = []
  data.value = undefined
  return request.run(() => getNewsApi({ ...filters, page: page.value, page_size: 20 }), value => data.value = value)
}
function search() {
  if (page.value !== 1) page.value = 1
  else void load()
}
function open(id: string) {
  preview.value = undefined
  discardReason.value = ""
  visible.value = true
  void previewRequest.run(() => getNewsDetailApi(id), value => preview.value = value, "新闻详情读取失败")
}
function discard() {
  if (!preview.value || !discardReason.value.trim() || operation.loading.value) return
  const id = preview.value.id
  void operation.run(() => discardNewsApi(id, discardReason.value.trim()), () => {
    visible.value = false
    message.value = "已确认废稿；原文及原因保留，不再补抓、分析或参与日报。"
    void load()
  }, "废稿操作失败，未模拟成功")
}
function submit(ids: string[]) {
  if (!ids.length || ids.length > 100 || operation.loading.value) return
  void operation.run(() => analyzeNewsApi(ids), (value) => {
    message.value = `已提交 ${value.job_ids.length} 个逐条分析任务；仅处理显式选择项。`
    void load()
  }, "任务未提交，请确认正文、AI 配置和新闻状态")
}
function retry(item: NewsItem) {
  if (!item.latest_job?.actions.retry || operation.loading.value) return
  void operation.run(() => retryAIJobApi(item.latest_job!.id), () => {
    message.value = "已显式建立重试任务，保留原固定快照。"
    void load()
  }, "重试失败；只有失败的 AI 任务允许重试")
}
watch(() => [filters.source, filters.date_from, filters.date_to, filters.category, filters.analysis_status], search)
watch(page, load)
onMounted(load)
</script>

<template>
  <div class="stack">
    <div class="page-heading">
      <div><h1>新闻与分析</h1><p>检索原文、检查正文，查看 AI 分析与重要级。</p></div><el-button :loading="request.loading.value" @click="load">
        刷新新闻
      </el-button>
    </div><section class="panel">
      <form class="filters" @submit.prevent="search">
        <el-input v-model="filters.q" placeholder="搜索新闻标题或正文" aria-label="搜索新闻" clearable /><el-select v-model="filters.source" placeholder="全部来源" aria-label="新闻来源" clearable>
          <el-option v-for="source in NEWS_SOURCES" :key="source" :value="source" :label="sourceName(source)" />
        </el-select><el-select v-model="filters.analysis_status" placeholder="全部分析状态" aria-label="分析状态" clearable>
          <el-option v-for="(label, key) in statuses" :key="key" :value="key" :label="label" />
        </el-select><el-select v-model="filters.category" placeholder="全部分类" aria-label="新闻分类" clearable>
          <el-option v-for="(label, key) in NEWS_CATEGORIES" :key="key" :value="key" :label="label" /><el-option value="unclassified" label="未分类" />
        </el-select><label class="date-filter">开始日期<input v-model="filters.date_from" type="date" aria-label="新闻开始日期"></label><label class="date-filter">结束日期<input v-model="filters.date_to" type="date" aria-label="新闻结束日期"></label><el-button native-type="submit" type="primary">
          检索
        </el-button>
      </form>
    </section>
    <div class="toolbar batch">
      <span>共 {{ data?.total ?? '—' }} 条原文 · 当前页已选 {{ selected.length }}</span><el-button type="primary" :disabled="!selected.length || operation.loading.value" @click="submit(selected)">
        提交所选分析
      </el-button>
    </div><p v-if="message" role="status" class="notice">
      {{ message }}
    </p><p v-if="request.error.value || operation.error.value" role="alert" class="notice error">
      {{ request.error.value || operation.error.value }}
    </p><p v-if="request.loading.value" role="status">
      正在读取新闻…
    </p><div v-else-if="data && !data.total" class="empty-state panel">
      暂无符合条件的新闻。不会显示演示数据。
    </div>
    <el-checkbox-group v-model="selected" class="news-grid">
      <article v-for="item in data?.items" :key="item.id" class="panel news-card">
        <header><span class="badge">{{ sourceName(item.source) }}</span><span class="badge" :class="item.analysis_status === 'analysed' ? 'success' : item.analysis_status === 'failed' ? 'error' : ''">{{ statuses[item.analysis_status] ?? item.analysis_status }}</span><el-checkbox :value="item.id" :aria-label="`选择 ${item.title}`" :disabled="item.content_status !== 'ready' || ['queued', 'running'].includes(item.analysis_status) || (selected.length >= 100 && !selected.includes(item.id))" /></header><p class="news-time mono">
          {{ shanghaiTime(item.published_at) }}
        </p><h3>
          <button @click="open(item.id)">
            {{ item.title }}
          </button>
        </h3><p class="summary">
          {{ item.summary || (item.content_status === 'ready' ? '正文已齐备，尚无当前版本分析摘要。' : '正文尚未齐备，不可提交分析。') }}
        </p><div class="score-row">
          <span class="badge">{{ categoryName(item.category) }}</span><span class="score">{{ item.importance == null ? '未评定' : `${item.importance} / 10` }}</span>
        </div><p class="body-state">
          正文：{{ item.content_status }} · {{ item.body_length }} 字符 · 修订 {{ item.revision }}
        </p><footer>
          <el-button text @click="open(item.id)">
            查看详情 →
          </el-button><el-button v-if="item.latest_job?.actions.retry" text :disabled="operation.loading.value" @click="retry(item)">
            显式重试
          </el-button><el-button v-else-if="!['analysed', 'low_weight'].includes(item.analysis_status)" text :disabled="item.content_status !== 'ready' || ['queued', 'running'].includes(item.analysis_status) || operation.loading.value" @click="submit([item.id])">
            提交分析
          </el-button>
        </footer>
      </article>
    </el-checkbox-group>
    <nav v-if="data?.total" class="pagination">
      <el-button :disabled="page <= 1" @click="page--">
        上一页
      </el-button><span>第 {{ page }} 页 · 共 {{ data.total }} 条</span><el-button :disabled="page * data.page_size >= data.total" @click="page++">
        下一页
      </el-button>
    </nav><aside class="notice">
      一次最多提交 100 条。受限和空正文新闻已隐藏，空正文每隔至少 15 分钟自动补抓，最多 3 次。旧分析没有评分或分类时显示未评定、未分类，不自动补分。
    </aside>
  </div>
  <el-dialog v-model="visible" title="新闻详情" width="850px" @closed="previewRequest.invalidate()">
    <p v-if="previewRequest.loading.value" role="status">
      正在读取…
    </p><p v-else-if="previewRequest.error.value" role="alert">
      {{ previewRequest.error.value }}
    </p><template v-else-if="preview">
      <template v-if="preview.analysis">
        <AnalysisBody :analysis="preview.analysis" /><details class="model-meta">
          <summary>模型与快照信息</summary><p>模型：{{ preview.analysis.model_id }} · 思考强度：{{ preview.analysis.reasoning_effort }}</p><p>SKILL：{{ preview.analysis.skill_hash }}</p><p>配置：{{ preview.analysis.config_hash }}</p>
        </details>
      </template><template v-else>
        <h2>{{ preview.title }}</h2><p>{{ sourceName(preview.source) }} · {{ shanghaiTime(preview.published_at) }}</p><p class="notice">
          {{ statuses[preview.analysis_status] }} · 正文 {{ preview.content_status }}
        </p>
      </template><details>
        <summary>原始正文（纯文本）</summary><p class="raw-body">
          {{ preview.body_text || '正文暂不可用或受限。' }}
        </p>
      </details><p v-if="preview.content_status === 'discarded'" class="notice">
        废稿原因：{{ preview.discard_reason }}
      </p>
      <form v-else class="notice" @submit.prevent="discard">
        <p>仅对已确认删除、下架或经管理员确认不再使用的文章标记废稿。HTTP 500、超时不代表废稿；确认后保留元数据和原因，不再参与分析与日报。</p>
        <el-input v-model="discardReason" aria-label="废稿原因" placeholder="请填写已核实的废稿原因" maxlength="500" />
        <el-button native-type="submit" type="danger" :disabled="!discardReason.trim() || operation.loading.value">
          确认标记废稿
        </el-button>
      </form><a v-if="safeNewsUrl(preview.canonical_url)" :href="safeNewsUrl(preview.canonical_url)" target="_blank" rel="noopener noreferrer">前往原文 ↗</a>
    </template>
  </el-dialog>
</template>

<style scoped lang="scss">
.stack > .page-heading {
  margin-bottom: 8px;
}
.date-filter {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--font-size-small);
  color: var(--muted);
}
.date-filter input {
  border: 1px solid var(--line);
  border-radius: 4px;
  background: white;
  padding: 6px;
  max-width: 170px;
  font-size: var(--font-size-body);
}
.batch {
  justify-content: space-between;
  font-size: var(--font-size-small);
}
.news-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.news-card {
  padding: 16px;
  display: flex;
  flex-direction: column;
  font-size: var(--font-size-body);
  line-height: 1.6;
}
.news-card header {
  display: flex;
  gap: 8px;
  align-items: center;
}
.news-card header > .el-checkbox {
  margin-left: auto;
  height: 20px;
  margin-right: 0;
}
.news-time {
  font-size: var(--font-size-small);
  color: var(--muted);
  margin: 6px 0;
}
.news-card h3 {
  margin-bottom: 6px;
  font-size: var(--font-size-heading);
}
.news-card h3 button {
  border: 0;
  padding: 0;
  background: none;
  text-align: left;
  line-height: 1.6;
  font-weight: 700;
  color: #191c1d;
}
.summary {
  font-size: var(--font-size-body);
  line-height: 1.65;
  color: var(--muted);
  padding: 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #f3f4f5;
  margin-bottom: 6px;
  flex: 1;
  overflow-wrap: anywhere;
}
.score-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 6px 0;
}
.score {
  font:
    var(--font-size-small) "Spline Sans Mono",
    monospace;
  color: #0f4c5c;
}
.body-state {
  font-size: var(--font-size-small);
  color: var(--muted);
}
.news-card footer {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  border-top: 1px solid #e1e5e7;
  padding-top: 6px;
}
.news-card footer .el-button {
  padding: 4px;
  font-size: var(--font-size-small);
}
.raw-body {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 400px;
  overflow: auto;
  line-height: 1.9;
}
details {
  margin: 24px 0;
}
summary {
  cursor: pointer;
  font-weight: 700;
}
.model-meta {
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
}
.notice {
  font-size: var(--font-size-small);
}
@media (max-width: 1200px) {
  .news-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 767px) {
  .news-grid {
    grid-template-columns: 1fr;
    gap: 16px;
  }
  .filters .date-filter {
    width: 100%;
    justify-content: space-between;
  }
  .date-filter input {
    max-width: none;
    width: 65%;
  }
}
</style>
