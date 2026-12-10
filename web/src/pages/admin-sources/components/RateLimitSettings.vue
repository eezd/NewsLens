<script setup lang="ts">
import { usePageRequest } from "@@/composables/usePageRequest"
import { sourceName } from "@@/utils/news"
import { isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"
import { getRateLimitApi, saveRateLimitApi } from "../apis"

const { source } = defineProps<{ source: string }>()
const emit = defineEmits<{ close: [] }>()
const request = usePageRequest()
const user = useUserStore()
const count = ref<number | undefined>(30)
const interval = ref<number | undefined>(1000)
const loaded = ref(false)
const saving = ref(false)
const error = ref("")
const saved = ref(false)
let disposed = false
const valid = computed(() => Number.isInteger(count.value) && Number.isInteger(interval.value) && count.value !== undefined && count.value >= 1 && count.value <= 600000 && interval.value !== undefined && interval.value >= 0 && interval.value <= 60000)
onMounted(() => request.run(() => getRateLimitApi(source), (data) => {
  count.value = data.requests_per_minute
  interval.value = data.min_interval_ms
  loaded.value = true
}, "请求限流设置读取失败，请关闭后重试"))
onBeforeUnmount(() => {
  disposed = true
})
async function save() {
  if (saving.value || !loaded.value || !valid.value || count.value === undefined || interval.value === undefined) return
  saving.value = true
  error.value = ""
  saved.value = false
  const session = user.getSessionVersion()
  try {
    await saveRateLimitApi(source, { requests_per_minute: count.value, min_interval_ms: interval.value })
    if (!disposed && session === user.getSessionVersion()) saved.value = true
  } catch (cause) {
    if (!disposed && session === user.getSessionVersion() && !isCancel(cause)) error.value = "保存失败，未确认生效；请重新读取设置。"
  } finally {
    if (!disposed && session === user.getSessionVersion()) saving.value = false
  }
}
</script>

<template>
  <el-dialog :model-value="true" :title="`请求限流 · ${sourceName(source)}`" width="520px" :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving" @update:model-value="value => { if (!value && !saving) emit('close') }">
    <p v-if="request.error.value" role="alert" class="notice error">
      {{ request.error.value }}
    </p>
    <p v-if="request.loading.value" role="status">
      正在读取请求限流…
    </p>
    <el-form v-if="loaded" label-position="top" :disabled="saving" @submit.prevent="save">
      <el-form-item label="每分钟最多请求数（连续 60 秒窗口，1–600000）">
        <el-input-number v-model="count" :min="1" :max="600000" :precision="0" aria-label="每分钟最多请求数" @change="saved = false" />
      </el-form-item>
      <el-form-item label="最短请求间隔（毫秒，0–60000）">
        <el-input-number v-model="interval" :min="0" :max="60000" :precision="0" aria-label="最短请求间隔" @change="saved = false" />
      </el-form-item>
      <p class="notice warning">
        此设置仅用于 HTTP 采集请求、跳转和安全重试，不是每分钟新闻篇数。浏览器原生加载页面及资源，不受此处限流，也不执行逐资源域名检查或共享 429 冷却。0 毫秒仅取消 HTTP 最短间隔，窗口额度和上游 429 冷却仍有效。提高设置不代表获得上游许可，请谨慎调整。
      </p>
      <p class="muted">
        默认 30 次/分钟、1000 毫秒。保存后 HTTP 采集在下次占额检查时读取，等待中的请求约每秒重读；不清空已用额度或冷却，不重启、不自动重试失败任务。
      </p>
      <p v-if="error" role="alert" class="notice error">
        {{ error }}
      </p>
      <p v-if="saved" role="status" class="notice">
        请求限流已保存，仅影响该来源。
      </p>
      <el-button type="primary" native-type="submit" :loading="saving" :disabled="!valid">
        保存请求限流
      </el-button>
    </el-form>
  </el-dialog>
</template>

<style scoped lang="scss">
p {
  line-height: 1.65;
  overflow-wrap: anywhere;
}
</style>
