<script setup lang="ts">
import type { Analysis, DailyReport } from "@@/apis/news"
import { getAnalysisApi, getReportApi } from "@@/apis/news"
import AnalysisBody from "@@/components/AnalysisBody.vue"
import PublicHeader from "@@/components/PublicHeader.vue"

import ReportBody from "@@/components/ReportBody.vue"
import { shanghaiDate, yesterdayShanghai } from "@@/utils/news"
import { isAxiosError, isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"

const user = useUserStore()
const router = useRouter()
const route = useRoute()
const day = computed(() => String(route.params.date || yesterdayShanghai()))
function chooseDay(value: string) {
  void router.push(`/daily/${value}`)
}
const analysis = ref<Analysis>()
const report = ref<DailyReport>()
const loading = ref(false)
const error = ref("")
const unavailable = ref(false)
const dayLink = computed(() => {
  const date = analysis.value ? shanghaiDate(analysis.value.published_at) : report.value?.report_date
  return date ? { path: "/", query: { date } } : { path: "/" }
})
let generation = 0

async function load() {
  const session = user.getSessionVersion()
  const current = ++generation
  analysis.value = undefined
  report.value = undefined
  loading.value = true
  error.value = ""
  unavailable.value = false
  try {
    if (route.name === "Analysis") {
      const response = await getAnalysisApi(String(route.params.id))
      if (current === generation && session === user.getSessionVersion()) analysis.value = response.data
    } else {
      const response = await getReportApi(day.value)
      if (current === generation && session === user.getSessionVersion()) report.value = response.data
    }
  } catch (cause) {
    if (current === generation && session === user.getSessionVersion() && !isCancel(cause)) {
      unavailable.value = isAxiosError(cause) && cause.response?.status === 404
      error.value = unavailable.value
        ? "暂无已发布内容。内容可能尚未生成、已更新或暂不可见，未发布结果不会公开展示。"
        : "内容暂不可用，请稍后重试。"
    }
  } finally {
    if (current === generation && session === user.getSessionVersion()) loading.value = false
  }
}

watch(() => route.fullPath, load, { immediate: true })
onBeforeUnmount(() => generation++)
</script>

<template>
  <PublicHeader />
  <main class="reading" :aria-busy="loading">
    <nav class="reading-nav" aria-label="阅读导航">
      <router-link :to="dayLink">
        ← {{ analysis || report ? '返回当日日历' : '公开首页' }}
      </router-link>
      <a href="/api/v1/rss/analyses.xml">分析 RSS</a>
      <a href="/api/v1/rss/daily.xml">日报 RSS</a>
    </nav>
    <div v-if="route.name !== 'Analysis'" class="daily-heading">
      <h1>每日财经归纳</h1><input aria-label="日报阅读日期" type="date" :value="day" @change="chooseDay(($event.target as HTMLInputElement).value)">
    </div>
    <p v-if="loading" role="status">
      正在读取…
    </p>
    <section v-else-if="error" role="alert" class="unavailable">
      <el-empty :description="error" />
      <button v-if="!unavailable" type="button" @click="load">
        重试读取
      </button>
    </section>
    <AnalysisBody v-else-if="analysis" :analysis="analysis" />
    <ReportBody v-else-if="report" :report="report" />
    <footer class="reading-footer">
      内容为 AI 分析与归纳，不构成投资建议。请结合原文与其他可靠信息独立判断。
    </footer>
  </main>
</template>

<style scoped lang="scss">
.daily-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 32px;
}
.daily-heading input {
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px;
  background: white;
}
.reading {
  max-width: 850px;
  margin: 0 auto;
  padding: 32px 24px;
  line-height: 1.9;
  color: #191c1d;
  overflow-wrap: anywhere;
}
.reading-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  border-bottom: 1px solid #c0c8cb;
  padding-bottom: 20px;
  margin-bottom: 36px;
  font-size: 14px;
}
a {
  color: #003441;
  text-underline-offset: 4px;
}
h1 {
  font-size: clamp(26px, 4vw, 38px);
  line-height: 1.5;
  margin: 12px 0 20px;
}
h2 {
  font-size: 21px;
  margin-top: 32px;
  border-left: 3px solid #003441;
  padding-left: 12px;
}
.eyebrow {
  font-size: var(--font-size-small);
  letter-spacing: 2px;
  color: #476c64;
}
.metadata,
.references {
  color: #40484b;
  font-size: var(--font-size-small);
}
.overview {
  font-size: 18px;
  border-block: 1px solid #c0c8cb;
  padding: 24px 0;
  margin: 32px 0;
}
.overview,
li {
  white-space: pre-line;
}
li {
  margin: 12px 0;
}
.references a {
  display: inline-block;
  margin-right: 10px;
}
.tags {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 32px;
}
.tags span {
  background: #edf3ee;
  padding: 2px 10px;
  font-size: var(--font-size-small);
  border-radius: 4px;
}
.reading-footer {
  border-top: 1px solid #c0c8cb;
  padding-top: 20px;
  margin-top: 48px;
  font-size: var(--font-size-small);
  color: #40484b;
}
.unavailable {
  text-align: center;
}
@media (max-width: 540px) {
  .reading {
    padding: 24px 16px 96px;
  }
}
</style>
