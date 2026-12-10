import { isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"

/** 页面代次与认证代次分别核对，阻止离页、换筛选或换会话后的响应写回。 */
export function usePageRequest() {
  const user = useUserStore()
  let generation = 0
  let disposed = false
  const loading = ref(false)
  const error = ref("")
  function invalidate() {
    generation++
  }
  async function run<T>(action: () => Promise<{ data: T }>, apply: (data: T) => void, message = "数据读取失败，请重试") {
    const current = ++generation
    const session = user.getSessionVersion()
    const active = () => !disposed && current === generation && session === user.getSessionVersion()
    loading.value = true
    error.value = ""
    try {
      const response = await action()
      if (active()) apply(response.data)
    } catch (cause) {
      if (active() && !isCancel(cause)) error.value = message
    } finally {
      if (active()) loading.value = false
    }
  }
  onBeforeUnmount(() => {
    disposed = true
    invalidate()
  })
  return { loading, error, run, invalidate }
}
