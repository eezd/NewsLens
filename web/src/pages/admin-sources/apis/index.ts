import { request } from "@/http/axios"

export interface Status {
  database: boolean
  redis: boolean
  worker_heartbeat: string | null
  phase: number
  capabilities: { collectors: boolean, ai: boolean, rss: boolean, browser: boolean }
  skills: Record<string, string>
  ai: { available: boolean, master_key_ready: boolean, realtime: { configured: boolean, verified: boolean, enabled: boolean }, daily: { configured: boolean, verified: boolean, enabled: boolean } }
  worker: { online: boolean, last_heartbeat_at: string | null }
  checked_at: string
}
export interface SourceState {
  source: string
  weight: number
  enabled: boolean
  adapter_ready: boolean
  backfill_start_at: string
  login_state: string
  last_success_at: string | null
  status_message: string
  incremental_checkpoint?: { coverage_gaps?: [string, string][] }
  counts: { articles: number, ready: number, pending: number, restricted: number }
}
export interface RateLimitSettings {
  requests_per_minute: number
  min_interval_ms: number
}
export const getRateLimitApi = (source: string) => request<ApiResponseData<RateLimitSettings>>({ url: `admin/sources/${source}/rate-limit` })
export const saveRateLimitApi = (source: string, data: RateLimitSettings) => request<ApiResponseData<RateLimitSettings>>({ url: `admin/sources/${source}/rate-limit`, method: "put", data })
export const saveSourceWeightApi = (source: string, data: { weight: number }) => request<ApiResponseData<{ weight: number }>>({ url: `admin/sources/${source}/weight`, method: "put", data })
export const getStatusApi = () => request<ApiResponseData<Status>>({ url: "admin/status" })
export const getSourcesApi = () => request<ApiResponseData<SourceState[]>>({ url: "admin/sources" })
export const patchSourceApi = (source: string, data: { enabled?: boolean, backfill_start_at?: string }) => request<ApiResponseData<SourceState>>({ url: `admin/sources/${source}`, method: "patch", data })
