<script setup lang="ts">
import { sourceName } from "@@/utils/news"
import { isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"
import { saveSourceWeightApi } from "../apis"

const { source, initialWeight } = defineProps<{ source: string, initialWeight: number }>()
const emit = defineEmits<{ close: [], saved: [weight: number] }>()
const user = useUserStore()
const weight = ref<number | undefined>(initialWeight)
const saving = ref(false)
const error = ref("")
const valid = computed(() => Number.isInteger(weight.value) && weight.value !== undefined && weight.value >= 1 && weight.value <= 10)
let disposed = false
onBeforeUnmount(() => {
  disposed = true
})
async function save() {
  if (saving.value || !valid.value || weight.value === undefined) return
  saving.value = true
  error.value = ""
  const session = user.getSessionVersion()
  try {
    const response = await saveSourceWeightApi(source, { weight: weight.value })
    if (!disposed && session === user.getSessionVersion()) emit("saved", response.data.weight)
  } catch (cause) {
    if (!disposed && session === user.getSessionVersion() && !isCancel(cause)) error.value = "权重保存失败，未确认生效；请重试。"
  } finally {
    if (!disposed && session === user.getSessionVersion()) saving.value = false
  }
}
</script>

<template>
  <el-dialog :model-value="true" :title="`来源权重 · ${sourceName(source)}`" width="520px" :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving" @update:model-value="value => { if (!value && !saving) emit('close') }">
    <el-form label-position="top" :disabled="saving" @submit.prevent="save">
      <el-form-item label="AI 来源权重（1–10，默认5）">
        <el-input-number v-model="weight" :min="1" :max="10" :precision="0" aria-label="AI 来源权重" />
      </el-form-item>
      <p class="notice">
        最终星级按金融内容分 80%、来源权重 20% 四舍五入。星级不超过 4 不公开；内容分不超过 4 也不入日报。权重不代表事实可信度。
      </p>
      <p class="muted">
        仅影响后续 AI 生成，不改变采集启停、回补、请求限流、任务优先级或模型配置。已有逐条分析不自动重做；日报按当前权重生成并校验输入快照。
      </p>
      <p v-if="error" role="alert" class="notice error">
        {{ error }}
      </p>
      <el-button type="primary" native-type="submit" :loading="saving" :disabled="!valid">
        保存来源权重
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
