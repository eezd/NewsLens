<script setup lang="ts">
import type { DailyReport } from "@@/apis/news"
import { shanghaiTime } from "@@/utils/news"

defineProps<{ report: DailyReport }>()
</script>

<template>
  <article class="report-body">
    <header>
      <p class="eyebrow">
        DAILY INTELLIGENCE
      </p><h1>{{ report.result.title }}</h1><p class="metadata">
        {{ report.report_date }} · 版本 {{ report.revision }} · 北京时间 UTC+8
      </p><p class="metadata">
        发布于 {{ shanghaiTime(report.published_at) }}
      </p>
    </header><p class="overview">
      {{ report.result.overview }}
    </p><section v-for="(section, index) in report.result.sections" :key="index">
      <h2>{{ section.heading }}</h2><ul>
        <li v-for="(item, itemIndex) in section.items" :key="itemIndex">
          <p>{{ item.text }}</p><span class="references">关联分析：<router-link v-for="(id, refIndex) in item.analysis_ids" :key="id" :to="`/analysis/${id}`">[分析 {{ refIndex + 1 }}]</router-link></span>
        </li>
      </ul>
    </section><section>
      <h2>风险与不确定性</h2><ul v-if="report.result.risks.length">
        <li v-for="(risk, index) in report.result.risks" :key="index">
          {{ risk }}
        </li>
      </ul><p v-else class="metadata">
        本期未列出其他风险项。
      </p>
    </section>
  </article>
</template>

<style scoped lang="scss">
.report-body {
  overflow-wrap: anywhere;
  line-height: 1.9;
}
.eyebrow {
  font-size: var(--font-size-small);
  letter-spacing: 2px;
  color: var(--muted);
}
h1 {
  font-size: clamp(28px, 4vw, 36px);
  line-height: 1.5;
  margin: 16px 0 20px;
}
.metadata,
.references {
  font-size: var(--font-size-small);
  color: var(--muted);
}
.overview {
  font-size: var(--font-size-heading);
  padding: 24px 0;
  border-block: 1px solid var(--line);
  margin: 32px 0;
  white-space: pre-line;
}
h2 {
  font-size: 20px;
  border-left: 3px solid #003441;
  padding-left: 12px;
  margin-top: 32px;
}
li {
  margin: 12px 0;
  white-space: pre-line;
}
.references a {
  display: inline-block;
  margin-right: 10px;
  color: var(--ink);
}
</style>
