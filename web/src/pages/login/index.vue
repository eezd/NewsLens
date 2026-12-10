<script setup lang="ts">
import type { FormRules } from "element-plus"
import type { LoginRequestData } from "./apis/type"
import { isCancel } from "axios"
import { useUserStore } from "@/pinia/stores/user"
import { getCaptchaApi, loginApi } from "./apis"

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const loginFormRef = useTemplateRef("loginFormRef")
const loading = ref(false)
const codeUrl = ref("")
const captchaError = ref("")
let captchaGeneration = 0
let disposed = false

const loginFormData = reactive<LoginRequestData>({ username: "", password: "", code: "", captcha_id: "" })
const loginFormRules: FormRules<LoginRequestData> = {
  username: [{ required: true, message: "请输入用户名", trigger: "blur" }],
  password: [{ required: true, message: "请输入密码", trigger: "blur" }],
  code: [{ required: true, message: "请输入验证码", trigger: "blur" }]
}

async function createCode() {
  const current = ++captchaGeneration
  const session = userStore.getSessionVersion()
  const active = () => !disposed && current === captchaGeneration && session === userStore.getSessionVersion()
  loginFormData.code = ""
  loginFormData.captcha_id = ""
  codeUrl.value = ""
  captchaError.value = ""
  try {
    const { data } = await getCaptchaApi()
    if (!active()) return
    codeUrl.value = data.image
    loginFormData.captcha_id = data.captcha_id
  } catch (error) {
    if (isCancel(error) || !active()) return
    // 请求层已报告原因，此处提供持续可见的重试入口。
    captchaError.value = "验证码加载失败，请检查后端配置后重试"
  }
}

async function handleLogin() {
  if (loading.value) return
  loading.value = true
  const version = userStore.getSessionVersion()
  try {
    const valid = await loginFormRef.value?.validate().catch(() => false)
    if (!valid || !loginFormData.captcha_id || version !== userStore.getSessionVersion()) return
    try {
      const { data } = await loginApi(loginFormData)
      if (version !== userStore.getSessionVersion()) return
      userStore.setToken(data.token)
    } catch (error) {
      if (isCancel(error) || version !== userStore.getSessionVersion()) return
      // 登录失败保留表单，让用户修改后重试；错误由请求层统一提示。
      loginFormData.password = ""
      await createCode()
      return
    }
    // Vue Router 已解码查询参数；只接受站内路径，不再次 decodeURIComponent。
    const redirect = route.query.redirect
    await router.replace(typeof redirect === "string" && redirect.startsWith("/") && !redirect.startsWith("//") ? redirect : "/")
  } finally {
    loading.value = false
  }
}

onMounted(createCode)
onBeforeUnmount(() => {
  disposed = true
  captchaGeneration++
  loginFormData.password = ""
})
</script>

<template>
  <main class="login-container">
    <router-link class="login-brand" to="/">
      <span class="icon" aria-hidden="true">newspaper</span> NewsLens
    </router-link>
    <p class="brand-caption">
      财经新闻分析系统
    </p>
    <el-card class="login-card" shadow="never">
      <div class="login-heading">
        <span class="lock icon" aria-hidden="true">lock</span><h1>管理员登录</h1><p>登录以管理新闻来源、AI 配置与任务。</p>
      </div>
      <el-form ref="loginFormRef" :model="loginFormData" :rules="loginFormRules" label-position="top" @submit.prevent="handleLogin">
        <el-form-item prop="username" label="用户名">
          <el-input v-model.trim="loginFormData.username" placeholder="用户名" autocomplete="username" aria-label="用户名" />
        </el-form-item>
        <el-form-item prop="password" label="密码">
          <el-input v-model="loginFormData.password" placeholder="密码" type="password" autocomplete="current-password" aria-label="密码" show-password />
        </el-form-item>
        <el-form-item prop="code" label="安全验证码">
          <el-input v-model.trim="loginFormData.code" placeholder="验证码" autocomplete="off" aria-label="验证码">
            <template #append>
              <button type="button" class="captcha-button" aria-label="刷新验证码" @click="createCode">
                <img v-if="codeUrl" :src="codeUrl" alt="验证码">
                <span v-else>重试验证码</span>
              </button>
            </template>
          </el-input>
        </el-form-item>
        <p v-if="captchaError" role="alert" class="captcha-error">
          {{ captchaError }}
        </p>
        <el-button :loading="loading" type="primary" native-type="submit" class="login-button">
          登录
        </el-button>
      </el-form>
    </el-card>
    <p class="security">
      <span class="icon" aria-hidden="true">verified_user</span> 仅限授权管理员访问 · 安全会话认证
    </p>
    <router-link to="/" class="back">
      ← 返回公开阅读
    </router-link>
  </main>
</template>

<style scoped lang="scss">
.login-container {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 40px 20px;
  background: #f9f9fa;
}
.login-brand {
  font-family: "Baskervville", serif;
  font-size: 32px;
  font-weight: 700;
  color: var(--ink);
  display: flex;
  align-items: center;
  gap: 12px;
}
.login-brand .icon {
  font-size: 30px;
}
.brand-caption {
  color: var(--muted);
  font-size: var(--font-size-small);
  margin: 8px 0 32px;
  letter-spacing: 2px;
}
.login-card {
  width: 440px;
  max-width: 100%;
  padding: 12px;
  border-color: var(--line);
  border-radius: 12px;
  box-shadow: 0 4px 12px #00344105;
}
.login-heading {
  text-align: center;
  margin-bottom: 32px;
}
.lock {
  border-radius: 50%;
  background: #edf3f5;
  color: #003441;
  padding: 12px;
  box-sizing: content-box;
  margin-bottom: 16px;
}
.login-heading h1 {
  font-size: var(--font-size-page);
  margin-bottom: 8px;
}
.login-heading p {
  font-size: var(--font-size-body);
  color: var(--muted);
}
.captcha-button {
  display: grid;
  width: 100px;
  height: 30px;
  padding: 0;
  place-items: center;
  border: 0;
  background: transparent;
  cursor: pointer;
}
.captcha-button img {
  max-width: 100%;
  max-height: 100%;
}
.captcha-error {
  color: var(--el-color-danger);
}
.login-button {
  width: 100%;
  margin-top: 8px;
  min-height: 44px;
}
.security {
  font-size: var(--font-size-small);
  color: var(--muted);
  display: flex;
  gap: 6px;
  align-items: center;
  margin-top: 24px;
}
.security .icon {
  font-size: 15px;
}
.back {
  font-size: var(--font-size-small);
  color: var(--muted);
  margin-top: 12px;
}
@media (max-width: 540px) {
  .login-container {
    justify-content: flex-start;
    padding-top: 48px;
  }
  .login-card {
    padding: 4px;
  }
}
</style>
