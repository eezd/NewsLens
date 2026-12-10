<script setup lang="ts">
import PublicHeader from "@@/components/PublicHeader.vue"

const copied = ref("")
const error = ref("")
const feeds = [
  { key: "analyses", title: "逐条新闻分析", subtitle: "NEWS ANALYSIS", path: "/api/v1/rss/analyses.xml", description: "订阅已发布的逐条财经新闻分析，包含核心事实、市场影响与不确定性。" },
  { key: "daily", title: "每日财经归纳", subtitle: "DAILY INTELLIGENCE", path: "/api/v1/rss/daily.xml", description: "订阅完整性检查后发布的日报，聚焦当日主题、风险与引用分析。" }
]
function address(path: string) {
  return new URL(path, window.location.origin).href
}
async function copy(path: string) {
  error.value = ""
  try {
    await navigator.clipboard.writeText(address(path))
    copied.value = path
  } catch {
    error.value = "无法访问剪贴板，请手动选择并复制订阅地址。"
  }
}
</script>

<template>
  <PublicHeader /><main class="rss-page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">
          STAY INFORMED
        </p><h1>RSS 订阅中心</h1><p>用你喜欢的阅读器，持续关注财经脉络。</p>
      </div><span class="icon" aria-hidden="true">rss_feed</span>
    </div><div class="feeds">
      <section v-for="feed in feeds" :key="feed.key" class="panel">
        <span class="feed-icon icon" aria-hidden="true">{{ feed.key === 'daily' ? 'auto_stories' : 'article' }}</span><p class="eyebrow">
          {{ feed.subtitle }}
        </p><h2>{{ feed.title }}</h2><p class="muted">
          {{ feed.description }}
        </p><label :for="feed.key">订阅地址</label><input :id="feed.key" :value="address(feed.path)" readonly :aria-label="`${feed.title}订阅地址`"><div class="toolbar">
          <el-button type="primary" @click="copy(feed.path)">
            {{ copied === feed.path ? '已复制' : '复制地址' }}
          </el-button><a :href="feed.path" target="_blank" rel="noopener noreferrer">打开 RSS ↗</a>
        </div>
      </section>
    </div><p v-if="error" role="alert" class="notice error">
      {{ error }}
    </p><aside class="notice">
      <h3>如何使用 RSS？</h3><p>复制订阅地址，粘贴到支持 RSS 的阅读器中即可。订阅只包含真实已发布结果；暂无结果时 Feed 可以为空。日报从次日北京时间 08:00 开始生成，完整优先，发布时间可能延后。</p><p>AI 分析与归纳不构成投资建议。</p>
    </aside>
  </main>
</template>

<style scoped lang="scss">
.rss-page {
  max-width: 1000px;
  margin: auto;
  padding: 48px 32px;
}
.eyebrow {
  font-size: var(--font-size-small);
  letter-spacing: 2px;
  color: var(--muted);
}
.feeds {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 24px;
  margin-bottom: 32px;
}
.feed-icon {
  font-size: 28px;
  padding: 14px;
  box-sizing: content-box;
  border-radius: 8px;
  background: #edf3f5;
  color: #003441;
  margin-bottom: 24px;
}
.feeds p {
  line-height: 1.8;
}
.feeds label {
  display: block;
  font-size: var(--font-size-body);
  margin: 24px 0 8px;
}
.feeds input {
  width: 100%;
  padding: 12px;
  background: #f3f4f5;
  border: 1px solid var(--line);
  border-radius: 4px;
  font-size: var(--font-size-body);
  box-sizing: border-box;
}
.toolbar {
  margin-top: 16px;
  justify-content: space-between;
}
.toolbar a {
  color: var(--ink);
  font-size: var(--font-size-small);
}
.notice {
  font-size: var(--font-size-small);
}
.notice p:last-child {
  margin-bottom: 0;
}
@media (max-width: 767px) {
  .rss-page {
    padding: 24px 16px 96px;
  }
  .feeds {
    grid-template-columns: 1fr;
  }
}
</style>
