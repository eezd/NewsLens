<script setup lang="ts">
import { usePermissionStore } from "@/pinia/stores/permission"
import { useUserStore } from "@/pinia/stores/user"

const user = useUserStore()
const permission = usePermissionStore()
async function logout() {
  try {
    await user.logout()
  } catch { /* 请求层已报告远端撤销失败。 */ }
}
</script>

<template>
  <header class="public-header">
    <div class="header-inner">
      <router-link to="/" class="brand">
        <span class="brand-icon icon" aria-hidden="true">newspaper</span><span>NewsLens<span class="brand-sub">财经新闻分析</span></span>
      </router-link>
      <nav aria-label="站点导航" class="public-links">
        <router-link to="/" :class="{ active: $route.name === 'Home' }">
          <span class="icon" aria-hidden="true">calendar_month</span>新闻分析
        </router-link>
        <router-link to="/daily" :class="{ active: ['DailyReport', 'DailyLatest'].includes(String($route.name)) }">
          <span class="icon" aria-hidden="true">auto_stories</span>AI 日报
        </router-link>
        <router-link to="/rss">
          <span class="icon" aria-hidden="true">rss_feed</span>RSS 订阅
        </router-link>
      </nav>
      <div class="account">
        <template v-if="user.token">
          <span class="welcome">欢迎，{{ user.username }}</span><router-link v-for="item in permission.addRoutes" :key="item.name" :to="item.path" class="welcome">
            {{ item.meta?.title }}
          </router-link><router-link to="/admin">
            系统管理
          </router-link><el-button text @click="logout">
            退出登录
          </el-button>
        </template>
        <router-link v-else to="/login" class="login-link">
          <span class="icon" aria-hidden="true">admin_panel_settings</span>管理员登录
        </router-link>
      </div>
    </div>
  </header>
</template>

<style scoped lang="scss">
.public-header {
  background: #fff;
  border-bottom: 1px solid var(--line);
}
.header-inner {
  max-width: 1280px;
  margin: auto;
  min-height: 64px;
  padding: 12px 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--ink);
  font-family: "Baskervville", serif;
  font-size: 20px;
  font-weight: 700;
  line-height: 1.1;
}
.brand-icon {
  width: 32px;
  height: 32px;
  display: grid;
  place-content: center;
  color: #fff;
  background: var(--ink);
  border-radius: 6px;
  font-size: 22px;
}
.brand-sub {
  display: none;
  font: var(--font-size-small)/1.6 var(--el-font-family);
  color: var(--muted);
  margin-top: 3px;
}
.public-links,
.account {
  display: flex;
  align-items: center;
  gap: 24px;
  font-weight: 600;
}
.public-links a,
.login-link {
  display: flex;
  align-items: center;
  gap: 6px;
}
.public-links .icon {
  display: none;
}
.public-links a {
  color: var(--muted);
  padding: 8px 0;
}
.public-links a.active {
  color: var(--ink);
  border-bottom: 2px solid var(--ink);
}
.login-link {
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 7px 12px;
  font-size: var(--font-size-small);
}
.account {
  gap: 10px;
  font-size: var(--font-size-small);
  flex-wrap: wrap;
}
@media (max-width: 1000px) {
  .welcome {
    display: none;
  }
}
@media (max-width: 767px) {
  .header-inner {
    min-height: 64px;
    padding: 12px 16px;
    gap: 8px;
  }
  .brand {
    font-size: 22px;
  }
  .account {
    font-size: var(--font-size-small);
  }
  .account .icon {
    display: none;
  }
  .login-link {
    padding: 6px 8px;
  }
  .public-links {
    position: fixed;
    bottom: 0;
    left: 0;
    right: 0;
    z-index: 20;
    background: #fff;
    border-top: 1px solid var(--line);
    justify-content: space-around;
    gap: 0;
    padding: 8px 0 max(8px, env(safe-area-inset-bottom));
  }
  .public-links .icon {
    display: inline-block;
  }
  .public-links a {
    flex-direction: column;
    gap: 3px;
    font-size: var(--font-size-small);
    padding: 0 12px;
  }
  .public-links a.active {
    border-bottom: 0;
  }
}
</style>
