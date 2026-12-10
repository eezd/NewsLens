<script setup lang="ts">
import { useUserStore } from "@/pinia/stores/user"

const user = useUserStore()
const more = ref(false)
const links = [
  { path: "sources", title: "来源管理", icon: "sensors" },
  { path: "ai", title: "AI 配置", icon: "neurology" },
  { path: "news", title: "新闻分析", icon: "newspaper" },
  { path: "reports", title: "日报管理", icon: "summarize" },
  { path: "jobs", title: "任务队列", icon: "queue" },
  { path: "skills", title: "SKILL 管理", icon: "terminal" }
]
async function logout() {
  try {
    await user.logout()
  } catch { /* 请求层已报告撤销失败。 */ }
}
</script>

<template>
  <div class="admin-layout">
    <aside class="admin-sidebar">
      <router-link to="/" class="brand">
        <span class="brand-icon icon" aria-hidden="true">newspaper</span><span class="brand-name">NewsLens <small>管理控制台 · UTC+8</small></span>
      </router-link><nav aria-label="管理导航">
        <router-link v-for="link in links" :key="link.path" :to="`/admin/${link.path}`">
          <span class="icon" aria-hidden="true">{{ link.icon }}</span>{{ link.title }}
        </router-link>
      </nav><div class="sidebar-footer">
        <router-link to="/">
          <span class="icon" aria-hidden="true">open_in_new</span> 公开阅读
        </router-link><div class="admin-user">
          <span class="avatar">{{ user.username.slice(0, 1) || 'A' }}</span><div><strong>{{ user.username }}</strong><small>系统管理员</small></div><el-button text aria-label="退出登录" @click="logout">
            <span class="icon" aria-hidden="true">logout</span>
          </el-button>
        </div>
      </div>
    </aside><div class="admin-body">
      <header class="admin-top">
        <span>工作空间 <span class="separator">/</span> {{ $route.meta.title }}</span><div class="toolbar">
          <router-link to="/">
            公开阅读 ↗
          </router-link><span class="badge">管理员</span>
        </div>
      </header><main class="admin-main">
        <router-view />
      </main>
    </div><nav class="mobile-admin" aria-label="移动管理导航">
      <router-link v-for="link in links.filter(item => ['sources', 'ai', 'reports', 'jobs'].includes(item.path))" :key="link.path" :to="`/admin/${link.path}`">
        <span class="icon" aria-hidden="true">{{ link.icon }}</span>{{ link.title }}
      </router-link><button :aria-expanded="more" @click="more = !more">
        <span class="icon" aria-hidden="true">more_horiz</span>更多
      </button>
    </nav><div v-if="more" class="more-menu">
      <button aria-label="关闭更多导航" @click="more = false">
        关闭 ×
      </button><router-link v-for="link in links" :key="link.path" :to="`/admin/${link.path}`" @click="more = false">
        {{ link.title }}
      </router-link><router-link to="/">
        公开阅读
      </router-link><el-button text @click="logout">
        退出登录
      </el-button>
    </div>
  </div>
</template>

<style scoped lang="scss">
.admin-layout {
  min-height: 100vh;
}
.admin-sidebar {
  position: fixed;
  width: 240px;
  inset: 0 auto 0 0;
  background: #fff;
  border-right: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  padding: 24px 16px 16px;
  z-index: 30;
  box-sizing: border-box;
}
.brand {
  display: flex;
  align-items: center;
  gap: 8px;
  font:
    20px "Baskervville",
    serif;
  color: var(--ink);
  padding: 0 8px 24px;
}
.brand-icon {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 6px;
  background: var(--ink);
  color: white;
}
.brand-name small {
  display: block;
  margin-top: 4px;
  font: var(--font-size-small) var(--el-font-family);
  color: var(--muted);
}
.admin-sidebar nav {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.admin-sidebar nav a {
  display: flex;
  align-items: center;
  gap: 12px;
  border-radius: 6px;
  padding: 8px 16px;
  color: #40484b;
  font-size: var(--font-size-body);
  font-weight: 600;
}
.admin-sidebar nav a.router-link-active {
  background: #003441;
  color: white;
}
.sidebar-footer {
  margin-top: auto;
}
.sidebar-footer > a {
  display: block;
  padding: 16px;
  color: var(--muted);
  font-size: var(--font-size-small);
}
.admin-user {
  display: flex;
  align-items: center;
  gap: 8px;
  border-top: 1px solid #e1e5e7;
  padding-top: 20px;
  margin-top: 16px;
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
}
.admin-user small {
  display: block;
  color: var(--muted);
  font-size: var(--font-size-small);
}
.avatar {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: #e3eef2;
  color: #003441;
  flex-shrink: 0;
}
.admin-user .el-button {
  margin-left: auto;
  padding: 6px;
}
.admin-body {
  margin-left: 240px;
  min-width: 0;
}
.admin-top {
  height: 72px;
  padding: 0 40px;
  background: white;
  border-bottom: 1px solid var(--line);
  display: none;
  justify-content: space-between;
  align-items: center;
  font-size: var(--font-size-small);
  color: #40484b;
}
.separator {
  padding: 0 16px;
  color: #899295;
}
.admin-top a {
  color: var(--muted);
}
.admin-main {
  max-width: 1100px;
  box-sizing: content-box;
  margin: auto;
  padding: 32px;
}
.mobile-admin,
.more-menu {
  display: none;
}
@media (max-width: 1050px) {
  .admin-main {
    padding: 32px 24px;
  }
  .admin-top {
    padding: 0 24px;
  }
}
@media (max-width: 767px) {
  .admin-sidebar {
    display: none;
  }
  .admin-body {
    margin: 0;
  }
  .admin-top {
    display: flex;
    height: 60px;
    padding: 0 16px;
  }
  .admin-top > .toolbar > .badge {
    display: none;
  }
  .admin-main {
    padding: 24px 16px 100px;
  }
  .mobile-admin {
    position: fixed;
    bottom: 0;
    left: 0;
    right: 0;
    display: flex;
    justify-content: space-around;
    padding: 10px 0 max(10px, env(safe-area-inset-bottom));
    border-top: 1px solid var(--line);
    background: white;
    z-index: 35;
  }
  .mobile-admin a,
  .mobile-admin button {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    font-size: var(--font-size-small);
    color: var(--muted);
    background: none;
    border: 0;
    padding: 0;
  }
  .mobile-admin .router-link-active {
    color: var(--ink);
    font-weight: 700;
  }
  .more-menu {
    position: fixed;
    bottom: 72px;
    left: 12px;
    right: 12px;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    background: white;
    border: 1px solid var(--line);
    box-shadow: 0 8px 32px #00344120;
    border-radius: 12px;
    padding: 16px;
    z-index: 40;
  }
  .more-menu a,
  .more-menu > button {
    padding: 10px;
    color: var(--ink);
    background: #f3f4f5;
    border: 0;
    border-radius: 4px;
  }
  .more-menu > button:first-child {
    grid-column: 1/-1;
    background: none;
    text-align: right;
  }
}
</style>
