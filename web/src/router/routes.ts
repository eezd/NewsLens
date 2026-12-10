import type { RouteRecordRaw } from "vue-router"
import { DASHBOARD_PATH } from "./config"

/** 常驻页面仍需通过登录守卫，匿名访问由白名单决定。 */
export const constantRoutes: RouteRecordRaw[] = [
  { path: "/", name: "Home", component: () => import("@/pages/home/index.vue"), meta: { title: "NewsLens" } },
  {
    path: "/login",
    name: "Login",
    component: () => import("@/pages/login/index.vue"),
    meta: { title: "登录" }
  },
  {
    path: DASHBOARD_PATH,
    name: "Dashboard",
    redirect: "/"
  },
  {
    path: "/admin",
    name: "Admin",
    component: () => import("@/pages/admin/index.vue"),
    redirect: "/admin/sources",
    meta: { title: "系统管理" },
    children: [
      { path: "sources", name: "AdminSources", component: () => import("@/pages/admin-sources/index.vue"), meta: { title: "来源管理" } },
      { path: "ai", name: "AdminAI", component: () => import("@/pages/admin-ai/index.vue"), meta: { title: "AI 配置" } },
      { path: "news", name: "AdminNews", component: () => import("@/pages/admin-news/index.vue"), meta: { title: "新闻分析" } },
      { path: "reports", name: "AdminReports", component: () => import("@/pages/admin-reports/index.vue"), meta: { title: "日报管理" } },
      { path: "jobs", name: "AdminJobs", component: () => import("@/pages/admin-jobs/index.vue"), meta: { title: "任务队列" } },
      { path: "skills", name: "AdminSkills", component: () => import("@/pages/admin-skills/index.vue"), meta: { title: "SKILL 管理" } }
    ]
  },
  {
    path: "/analysis/:id",
    name: "Analysis",
    component: () => import("@/pages/reading/index.vue"),
    meta: { title: "新闻分析" }
  },
  { path: "/daily", name: "DailyLatest", component: () => import("@/pages/reading/index.vue"), meta: { title: "每日日报" } },
  { path: "/rss", name: "RSS", component: () => import("@/pages/rss/index.vue"), meta: { title: "RSS 订阅" } },
  {
    path: "/daily/:date",
    name: "DailyReport",
    component: () => import("@/pages/reading/index.vue"),
    meta: { title: "日报" }
  },
  {
    path: "/403",
    name: "Forbidden",
    component: () => import("@/pages/error/403.vue"),
    meta: { title: "访问受限" }
  },
  {
    path: "/404",
    name: "NotFound",
    component: () => import("@/pages/error/404.vue"),
    alias: "/:pathMatch(.*)*",
    meta: { title: "页面不存在" }
  }
]

/** 按当前用户角色或权限筛选后注册；注销时按名称移除。 */
export const dynamicRoutes: RouteRecordRaw[] = [
  {
    path: "/permission",
    name: "Permission",
    component: () => import("@/pages/permission/index.vue"),
    meta: {
      title: "权限示例",
      roles: ["admin"],
      permissions: ["permission:page-level"]
    }
  }
]
