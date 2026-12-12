<script setup lang="ts">
import type { Analysis } from "@@/apis/news"
import { categoryName, safeNewsUrl, shanghaiTime, sourceName } from "@@/utils/news"

defineProps<{ analysis: Analysis }>()
</script>

<template>
  <article class="analysis-body">
    <header>
      <div class="toolbar">
        <span class="badge">{{ categoryName(analysis.result.category) }}</span><span class="score">重要级 {{ analysis.result.importance == null ? '未评定' : `${analysis.result.importance} / 10` }}</span>
      </div><h1>{{ analysis.result.title }}</h1><p class="metadata">
        {{ sourceName(analysis.source) }} · 新闻发布于 <time :datetime="analysis.published_at">{{ shanghaiTime(analysis.published_at) }}</time> UTC+8
      </p><p class="metadata">
        分析生成于 <time :datetime="analysis.generated_at">{{ shanghaiTime(analysis.generated_at) }}</time> UTC+8
      </p>
    </header>
    <p class="overview">
      {{ analysis.result.summary }}
    </p>
    <section class="facts">
      <h2><span class="icon" aria-hidden="true">fact_check</span>核心事实</h2><ul>
        <li v-for="(point, index) in analysis.result.key_points" :key="index">
          {{ point }}
        </li>
      </ul>
    </section>
    <section class="impacts">
      <h2><span class="icon" aria-hidden="true">trending_up</span>可能影响</h2><ul v-if="analysis.result.impact.length">
        <li v-for="(point, index) in analysis.result.impact" :key="index">
          {{ point }}
        </li>
      </ul><p v-else class="metadata">
        本条分析未列出明确影响。
      </p>
    </section>
    <section class="uncertainties">
      <h2><span class="icon" aria-hidden="true">help</span>不确定性</h2><ul v-if="analysis.result.uncertainties.length">
        <li v-for="(point, index) in analysis.result.uncertainties" :key="index">
          {{ point }}
        </li>
      </ul><p v-else class="metadata">
        本条分析未列出其他不确定性。
      </p>
    </section>
    <section v-if="analysis.result.keywords?.length">
      <h2>事件关键词</h2><p>{{ analysis.result.keywords.join(' · ') }}</p>
    </section>
    <section v-if="analysis.packages && analysis.packages.length > 1">
      <h2>同事件分析包 · {{ analysis.packages.length }} 篇</h2>
      <details v-for="item in analysis.packages" :key="item.id">
        <summary>{{ sourceName(item.source) }} · {{ item.result.title }}</summary>
        <p>{{ item.result.summary }}</p>
        <ul>
          <li v-for="(point, index) in item.result.key_points" :key="index">
            {{ point }}
          </li>
        </ul>
        <a v-if="safeNewsUrl(item.source_url)" :href="safeNewsUrl(item.source_url)" target="_blank" rel="noopener noreferrer">查看该包原文 ↗</a>
      </details>
    </section>
    <footer class="toolbar">
      <span v-for="tag in analysis.result.tags" :key="tag" class="tag">{{ tag }}</span><a v-if="safeNewsUrl(analysis.source_url)" :href="safeNewsUrl(analysis.source_url)" target="_blank" rel="noopener noreferrer">前往原文 ↗</a>
    </footer>
  </article>
</template>

<style scoped lang="scss">
.analysis-body {
  line-height: 1.8;
  overflow-wrap: anywhere;
}
h1 {
  font-size: var(--font-size-page);
  margin: 16px 0;
}
.metadata {
  font-size: var(--font-size-small);
  color: var(--muted);
  margin-bottom: 8px;
}
.score {
  font-size: var(--font-size-small);
  color: var(--ink);
  font-weight: 700;
  margin-left: auto;
}
.overview {
  font-size: 16px;
  border-block: 1px solid var(--line);
  padding: 20px 0;
  margin: 24px 0;
  white-space: pre-line;
}
section {
  padding: 16px;
  background: #f3f4f5;
  border-radius: 6px;
  margin: 16px 0;
}
h2 {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--font-size-heading);
  margin: 0 0 8px;
}
ul {
  padding-left: 22px;
  margin: 8px 0;
}
li {
  margin: 6px 0;
  white-space: pre-line;
}
.impacts {
  background: #edf3f5;
}
.uncertainties {
  background: #fffbeb;
}
.tag {
  background: #f3f4f5;
  border: 1px solid #dce4e7;
  border-radius: 20px;
  padding: 2px 10px;
  font-size: var(--font-size-small);
}
footer {
  margin-top: 24px;
  font-size: var(--font-size-small);
}
footer a {
  margin-left: auto;
  color: var(--ink);
}
</style>
