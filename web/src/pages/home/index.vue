<script setup lang="ts">
import type { Analysis, AnalysisPage, CalendarData } from "@@/apis/news"
import { getAnalysesApi, getAnalysisApi, getCalendarApi } from "@@/apis/news"
import AnalysisBody from "@@/components/AnalysisBody.vue"
import PublicHeader from "@@/components/PublicHeader.vue"
import { usePageRequest } from "@@/composables/usePageRequest"
import { categoryName, isCalendarDate, NEWS_SOURCES, safeNewsUrl, shanghaiDate, shanghaiTime, sourceName } from "@@/utils/news"
import { isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"

const userStore = useUserStore()
const source = computed(() => NEWS_SOURCES.some(item => item === route.query.source) ? String(route.query.source) : "")
const detail = ref<Analysis>()
const detailVisible = ref(false)
const detailRequest = usePageRequest()
function openAnalysis(id: string) {
  detail.value = undefined
  detailVisible.value = true
  void detailRequest.run(() => getAnalysisApi(id), value => detail.value = value, "分析详情读取失败，请重试")
}
function closeDetail() {
  detailRequest.invalidate()
  detail.value = undefined
}
function chooseSource(value: string) {
  void router.push({ path: "/", query: { date: selectedDate.value, ...(value ? { source: value } : {}) } })
}
const route = useRoute()
const router = useRouter()
const today = shanghaiDate()
const selectedDate = computed(() => isCalendarDate(route.query.date) ? route.query.date : today)
const month = computed(() => selectedDate.value.slice(0, 7))
const page = computed(() => {
  const value = Number(route.query.page ?? 1)
  return Number.isSafeInteger(value) && value >= 1 ? value : 1
})
const calendar = ref<CalendarData>()
const analyses = ref<AnalysisPage>()
const loading = ref(false)
const dayLoading = ref(false)
const error = ref("")
const dayError = ref("")
let calendarGeneration = 0
let dayGeneration = 0
const analysisCount = computed(() => calendar.value?.days.reduce((sum, day) => sum + day.analysis_count, 0) ?? 0)
const selectedDay = computed(() => calendar.value?.days.find(day => day.date === selectedDate.value))
const cells = computed<(CalendarData["days"][number] | null)[]>(() => {
  const days = calendar.value?.days ?? []
  const weekday = new Date(`${month.value}-01T00:00:00Z`).getUTCDay()
  const result: (CalendarData["days"][number] | null)[] = [...days]
  for (let index = 0; index < (weekday + 6) % 7; index++) result.unshift(null)
  return result
})

async function loadCalendar() {
  const session = userStore.getSessionVersion()
  const current = ++calendarGeneration
  calendar.value = undefined
  loading.value = true
  error.value = ""
  try {
    const response = await getCalendarApi(month.value)
    if (current === calendarGeneration && session === userStore.getSessionVersion()) calendar.value = response.data
  } catch (cause) {
    if (current === calendarGeneration && session === userStore.getSessionVersion() && !isCancel(cause)) error.value = "月历数据暂不可用，请重试"
  } finally {
    if (current === calendarGeneration && session === userStore.getSessionVersion()) loading.value = false
  }
}

async function loadDay() {
  const session = userStore.getSessionVersion()
  const current = ++dayGeneration
  analyses.value = undefined
  dayLoading.value = true
  dayError.value = ""
  try {
    const response = await getAnalysesApi(selectedDate.value, page.value, source.value)
    if (current === dayGeneration && session === userStore.getSessionVersion()) analyses.value = response.data
  } catch (cause) {
    if (current === dayGeneration && session === userStore.getSessionVersion() && !isCancel(cause)) dayError.value = "当日分析暂不可用，请重试"
  } finally {
    if (current === dayGeneration && session === userStore.getSessionVersion()) dayLoading.value = false
  }
}

function chooseDate(date: string, nextPage = 1) {
  return router.push({ path: "/", query: { date, ...(source.value ? { source: source.value } : {}), ...(nextPage > 1 ? { page: nextPage } : {}) } })
}

function changeMonth(value: string) {
  if (isCalendarDate(`${value}-01`)) void chooseDate(`${value}-01`)
}

function stepMonth(step: number) {
  const value = new Date(`${month.value}-01T00:00:00Z`)
  value.setUTCMonth(value.getUTCMonth() + step)
  if (value.getUTCFullYear() >= 1 && value.getUTCFullYear() <= 9998) changeMonth(value.toISOString().slice(0, 7))
}

function refresh() {
  void loadCalendar()
  void loadDay()
}

watch(month, loadCalendar, { immediate: true })
watch([selectedDate, page, source], loadDay, { immediate: true })
onBeforeUnmount(() => {
  calendarGeneration++
  dayGeneration++
})
</script>

<template>
  <PublicHeader />
  <main class="home">
    <div class="archive">
      <aside class="sidebar">
        <section class="panel" aria-label="新闻分析日历">
          <div class="calendar-toolbar">
            <h2>阅读日历</h2><button aria-label="上个月" @click="stepMonth(-1)">
              ‹
            </button><input aria-label="阅读月份" type="month" :value="month" @change="changeMonth(($event.target as HTMLInputElement).value)"><button aria-label="下个月" @click="stepMonth(1)">
              ›
            </button>
          </div>
          <div class="calendar-grid" role="group" :aria-label="`${month} 月历`">
            <span v-for="weekday in ['一', '二', '三', '四', '五', '六', '日']" :key="weekday" class="weekday">{{ weekday }}</span><template v-for="(day, index) in cells" :key="day?.date ?? index">
              <button v-if="day" class="day-cell" :class="{ selected: day.date === selectedDate, today: day.date === today }" :aria-pressed="day.date === selectedDate" :aria-label="`${day.date}，${day.analysis_count} 条分析，日报${day.report_status === 'published' ? '已发布' : '未发布'}`" @click="chooseDate(day.date)">
                {{ Number(day.date.slice(-2)) }}<i v-if="day.analysis_count" /><span v-if="day.report_status === 'published'" class="report-mark" />
              </button><span v-else />
            </template>
          </div>
          <p v-if="loading" role="status">
            正在读取月历…
          </p><p v-else-if="error" role="alert">
            {{ error }}
          </p><p v-else class="calendar-status">
            {{ analysisCount ? `本月 ${analysisCount} 条已发布分析` : '本月暂无已发布分析；采集数据不等于已发布分析。' }}
          </p>
          <div class="toolbar">
            <el-button text @click="chooseDate(today)">
              今天
            </el-button><el-button text :disabled="loading || dayLoading" @click="refresh">
              刷新
            </el-button>
          </div>
        </section>
        <section class="panel sources">
          <h3>新闻来源</h3><button :class="{ active: !source }" @click="chooseSource('')">
            全部来源 <span class="icon" aria-hidden="true">language</span>
          </button><button v-for="item in NEWS_SOURCES" :key="item" :class="{ active: source === item }" @click="chooseSource(item)">
            {{ sourceName(item) }}<span v-if="source === item" class="icon" aria-hidden="true">check</span>
          </button>
        </section>
        <router-link class="rss-link" to="/rss">
          <span class="icon" aria-hidden="true">rss_feed</span> RSS 订阅中心 →
        </router-link><a class="rss-link" href="/api/v1/rss/daily.xml">日报 XML Feed ↗</a>
      </aside>
      <section class="day-reading" :aria-busy="dayLoading">
        <div class="section-heading">
          <div><span class="eyebrow">DAILY INTELLIGENCE</span><h2>{{ selectedDate }}</h2></div><span class="muted">{{ analyses?.total ?? '—' }} 条分析 · 最新优先</span>
        </div><section class="daily-panel">
          <div><span class="eyebrow">{{ selectedDate }} · AI 日报</span><h3>每日财经归纳</h3><p>{{ selectedDay?.report_status === 'published' ? '当日日报已发布，阅读完整归纳与引用。' : '当日日报尚未发布。次日 08:00 起汇总当日已入选的新闻。' }}</p></div><router-link v-if="selectedDay?.report_status === 'published'" :to="`/daily/${selectedDate}`">
            阅读当日日报 →
          </router-link>
        </section><p v-if="dayLoading" role="status" class="notice">
          正在读取当日分析…
        </p><div v-else-if="dayError" class="notice error" role="alert">
          <p>{{ dayError }}</p><el-button @click="loadDay">
            重试当日分析
          </el-button>
        </div><template v-else-if="analyses">
          <div v-if="!analyses.total" class="empty-state panel">
            当日暂无已发布分析；原始新闻与未发布结果不会在此展示。
          </div><div class="news-grid">
            <article v-for="item in analyses.items" :key="item.id" class="analysis-card panel">
              <div class="article-meta">
                <span class="badge">{{ sourceName(item.source) }}</span><time>{{ shanghaiTime(item.published_at) }}</time>
              </div><h3><a :href="router.resolve(`/analysis/${item.id}`).href" @click.exact.prevent="openAnalysis(item.id)">{{ item.result.title }}</a></h3><p class="summary">
                {{ item.result.summary }}
              </p><div class="article-footer">
                <span class="badge">{{ categoryName(item.result.category) }}</span><span class="score">{{ item.result.importance == null ? '未评定' : `${item.result.importance} / 10` }}</span>
              </div><div class="card-links">
                <button @click="openAnalysis(item.id)">
                  阅读分析 <span aria-hidden="true">→</span>
                </button><a v-if="safeNewsUrl(item.source_url)" :href="safeNewsUrl(item.source_url)" target="_blank" rel="noopener noreferrer">原文 ↗</a>
              </div>
            </article>
          </div><p v-if="analyses.total && !analyses.items.length">
            当前页暂无内容，请返回上一页。
          </p><nav v-if="analyses.total" class="pagination" aria-label="分析分页">
            <el-button :disabled="page <= 1" @click="chooseDate(selectedDate, page - 1)">
              上一页
            </el-button><span>第 {{ page }} 页 · 共 {{ analyses.total }} 条</span><el-button :disabled="page * analyses.page_size >= analyses.total" @click="chooseDate(selectedDate, page + 1)">
              下一页
            </el-button>
          </nav>
        </template>
      </section>
    </div><footer>NEWSLENS · 事实、影响与不确定性，分别呈现。内容不构成投资建议。</footer>
  </main>
  <el-dialog v-model="detailVisible" title="新闻分析" width="800px" @closed="closeDetail">
    <p v-if="detailRequest.loading.value" role="status">
      正在读取…
    </p><p v-else-if="detailRequest.error.value" role="alert">
      {{ detailRequest.error.value }}
    </p><template v-else-if="detail">
      <AnalysisBody :analysis="detail" /><router-link :to="`/analysis/${detail.id}`">
        独立阅读此分析 →
      </router-link>
    </template>
  </el-dialog>
</template>

<style scoped lang="scss">
.home {
  max-width: 1280px;
  margin: auto;
  padding: 32px 24px;
}
.eyebrow {
  font-size: var(--font-size-small);
  letter-spacing: 2px;
  color: var(--muted);
}
.archive {
  display: grid;
  grid-template-columns: minmax(280px, 4fr) minmax(0, 8.35fr);
  gap: 32px;
}
.sidebar {
  display: flex;
  flex-direction: column;
  gap: 24px;
}
.calendar-toolbar {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.calendar-toolbar h2 {
  font-size: var(--font-size-heading);
  margin: 0 auto 0 0;
}
.calendar-toolbar input {
  border: 0;
  background: transparent;
  width: 150px;
  font-size: var(--font-size-body);
}
.calendar-toolbar button {
  border: 0;
  background: transparent;
  font-size: 20px;
  color: var(--ink);
}
.calendar-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 4px;
  margin-top: 20px;
  text-align: center;
}
.weekday {
  font-size: var(--font-size-small);
  color: #6b777b;
  padding: 8px 0;
}
.day-cell {
  position: relative;
  border: 0;
  border-radius: 6px;
  height: 36px;
  padding: 0;
  background: transparent;
  color: #40484b;
  font-family: "Spline Sans Mono", monospace;
  font-size: var(--font-size-small);
}
.day-cell.selected {
  background: #003441;
  color: white;
}
.day-cell.today {
  box-shadow: inset 0 0 0 1px #003441;
}
.day-cell i {
  position: absolute;
  width: 3px;
  height: 3px;
  background: #0f4c5c;
  bottom: 2px;
  left: calc(50% - 1px);
  border-radius: 50%;
}
.day-cell.selected i {
  background: white;
}
.report-mark {
  position: absolute;
  right: 2px;
  top: 3px;
  width: 4px;
  height: 4px;
  background: #b45309;
  border-radius: 50%;
}
.calendar-status {
  font-size: var(--font-size-small);
  color: var(--muted);
  margin: 16px 0 0;
}
.sources button {
  display: flex;
  justify-content: space-between;
  width: 100%;
  border: 0;
  background: transparent;
  padding: 10px 12px;
  border-radius: 5px;
  color: #40484b;
}
.sources button.active {
  background: #edf3f5;
  color: var(--ink);
  font-weight: 700;
}
.daily-panel {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 24px;
  margin-bottom: 24px;
  border-radius: 12px;
  background: #003441;
  color: white;
}
.daily-panel .eyebrow {
  color: #a1d1e1;
}
.daily-panel h3 {
  margin: 8px 0 4px;
}
.daily-panel p {
  margin: 0;
}
.daily-panel > a {
  flex-shrink: 0;
  padding: 8px 16px;
  background: white;
  border-radius: 6px;
  color: var(--ink);
  font-weight: 700;
}
.daily-panel .icon {
  margin-bottom: 16px;
  color: #a1d1e1;
}
.daily-panel p {
  font-size: var(--font-size-body);
  opacity: 0.8;
}
.daily-panel a {
  font-size: var(--font-size-small);
}
.rss-link {
  display: flex;
  gap: 12px;
  align-items: center;
  padding: 0 12px;
  color: var(--ink);
}
.section-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 24px;
  gap: 12px;
}
.section-heading h2 {
  margin: 4px 0 0;
  font-family: "Baskervville", serif;
  font-weight: 400;
  font-size: 36px;
}
.section-heading > .muted {
  font-size: var(--font-size-small);
}
.news-grid {
  columns: 2;
  column-gap: 16px;
}
.analysis-card {
  break-inside: avoid;
  padding: 16px;
  margin-bottom: 16px;
  overflow-wrap: anywhere;
}
.article-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: var(--font-size-small);
  color: var(--muted);
}
.article-meta time {
  max-width: 165px;
}
.analysis-card h3 {
  font-size: var(--font-size-heading);
  line-height: 1.5;
  margin: 10px 0 6px;
}
.analysis-card h3 a {
  color: #191c1d;
  text-decoration: none;
}
.summary {
  font-size: var(--font-size-body);
  color: #40484b;
  line-height: 1.6;
  white-space: pre-line;
  padding: 8px;
  margin-bottom: 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #f3f4f5;
}
.article-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin: 8px 0;
}
.score {
  font-size: var(--font-size-small);
  font-family: "Spline Sans Mono", monospace;
  color: #0f4c5c;
}
.card-links {
  display: flex;
  justify-content: space-between;
  border-top: 1px solid #e1e5e7;
  padding-top: 8px;
  font-size: var(--font-size-small);
}
.card-links button {
  background: none;
  border: 0;
  color: #003441;
  font-weight: 700;
  padding: 0;
}
.card-links a {
  color: var(--muted);
}
footer {
  border-top: 1px solid var(--line);
  margin-top: 48px;
  padding-top: 24px;
  font-size: var(--font-size-small);
  color: var(--muted);
}
@media (max-width: 1050px) {
  .archive {
    grid-template-columns: 270px minmax(0, 1fr);
    gap: 24px;
  }
  .news-grid {
    columns: 1;
  }
}
@media (max-width: 767px) {
  .home {
    padding: 24px 16px 96px;
  }
  .archive {
    display: block;
  }
  .sidebar {
    gap: 16px;
  }
  .sources {
    padding: 12px;
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .sources h3 {
    width: 100%;
    margin: 0;
  }
  .sources button {
    width: auto;
    font-size: var(--font-size-small);
    gap: 8px;
  }
  .sources .icon {
    display: none;
  }
  .daily-panel {
    flex-wrap: wrap;
    padding: 16px;
  }
  .section-heading h2 {
    font-size: 28px;
  }
  .rss-link {
    display: none;
  }
  .day-reading {
    margin-top: 28px;
  }
  .news-grid {
    columns: 1;
  }
  .analysis-card {
    margin-bottom: 16px;
  }
  .section-heading {
    align-items: flex-start;
  }
  .section-heading > .muted {
    font-size: var(--font-size-small);
  }
}
</style>
