import { request } from "@/http/axios"

export type Source = "wallstreetcn" | "cls" | "jin10"
export interface CrawlJob {
  id: string
  source: Source | null
  kind: string
  status: string
  last_error: string | null
}
export interface Jin10AuthState {
  status: "missing" | "available" | "expired" | "unavailable"
  saved_at: string | null
  verified_at: string | null
  last_error: string | null
}
export function getJin10AuthApi() {
  return request<ApiResponseData<Jin10AuthState>>({ url: "admin/sources/jin10/auth" })
}
export interface BrowserState {
  session_id: string
  mode: string
  login_check?: "checking" | "authenticated" | "not_authenticated" | "sdk_unavailable" | "request_failed" | "timeout" | "page_unavailable" | null
}
export function getJobsApi() {
  return request<ApiResponseData<{ items: CrawlJob[], total: number }>>({ url: "admin/jobs" })
}
export function startCrawlApi(source: Source, mode: "incremental" | "backfill" | "details") {
  return request<ApiResponseData<{ job_id: string }>>({ url: `admin/sources/${source}/crawl`, method: "post", data: { mode } })
}
export function cancelJobApi(id: string) {
  return request<ApiResponseData<null>>({ url: `admin/jobs/${id}/cancel`, method: "post" })
}
export function startBrowserApi() {
  return request<ApiResponseData<{ job_id: string }>>({ url: "admin/browser/jin10/start", method: "post" })
}
export function getBrowserApi() {
  return request<ApiResponseData<BrowserState | null>>({ url: "admin/browser/jin10" })
}
export function browserCommandApi(session_id: string, action: "takeover" | "resume" | "release") {
  return request<ApiResponseData<null>>({ url: "admin/browser/jin10/command", method: "post", data: { session_id, action } })
}
export function browserTicketApi(session_id: string, mode: "view" | "control") {
  return request<ApiResponseData<{ ticket: string }>>({ url: "admin/browser/jin10/ticket", method: "post", data: { session_id, mode } })
}
