import { request } from "@/http/axios"

export type AIPurpose = "realtime" | "daily"
export type AIProtocol = "openai_chat" | "openai_responses" | "anthropic_messages"
export type AIEffort = "off" | "low" | "medium" | "high" | "xhigh" | "max"
export interface AIConfig {
  protocol: AIProtocol
  base_url: string
  model_id: string
  reasoning_effort: AIEffort
}
export interface AIState {
  skill?: { revision: number, hash: string }
  configured: boolean
  enabled: boolean
  verified: boolean
  verified_at?: string
  config?: AIConfig
  has_key?: boolean
}
export interface AINews {
  id: string
  title: string
  source: string
  content_status: string
  revision: number
  published_at: string
}
export interface AnalysisConcurrency {
  max_concurrency: number
}
export const getAnalysisConcurrencyApi = () => request<ApiResponseData<AnalysisConcurrency>>({ url: "admin/ai/realtime/concurrency", method: "get" })
export const saveAnalysisConcurrencyApi = (maxConcurrency: number) => request<ApiResponseData<AnalysisConcurrency>>({ url: "admin/ai/realtime/concurrency", method: "put", data: { max_concurrency: maxConcurrency } })
export const getAISettingsApi = () => request<ApiResponseData<Record<AIPurpose, AIState>>>({ url: "admin/ai/settings", method: "get" })
export function saveAISettingsApi(purpose: AIPurpose, config: AIConfig, key: string) {
  return request<ApiResponseData<AIState>>({
    url: `admin/ai/settings/${purpose}`,
    method: "put",
    data: { ...config, ...(key ? { api_key: key } : {}) }
  })
}
export const getAIModelsApi = (purpose: AIPurpose) => request<ApiResponseData<{ id: string }[]>>({ url: `admin/ai/settings/${purpose}/models`, method: "post", timeout: 190000 })
export const testAISettingsApi = (purpose: AIPurpose) => request<ApiResponseData<AIState>>({ url: `admin/ai/settings/${purpose}/test`, method: "post", timeout: 190000 })
export const enableAIApi = (purpose: AIPurpose, enabled: boolean) => request<ApiResponseData<AIState>>({ url: `admin/ai/settings/${purpose}/enable`, method: "post", data: { enabled } })
export const getAINewsApi = () => request<ApiResponseData<AINews[]>>({ url: "admin/ai/news", method: "get" })
export const analyzeNewsApi = (newsIds: string[]) => request<ApiResponseData<{ job_ids: string[] }>>({ url: "admin/ai/analyses", method: "post", data: { news_ids: newsIds } })
export interface Coverage {
  complete: boolean
  analyses: number | null
  articles: number | null
  selected: number
  filtered: number | null
  enabled_sources: string[]
  scanned_sources: string[]
  pending_details: number
  restricted_articles: number
  missing_analyses: number
  due: boolean
  blockers: string[]
  can_generate: boolean
}
export const getAICoverageApi = (day: string) => request<ApiResponseData<Coverage>>({ url: `admin/ai/reports/${day}/coverage`, method: "get" })
export const buildAIReportApi = (day: string) => request<ApiResponseData<{ job_id: string }>>({ url: `admin/ai/reports/${day}`, method: "post" })
export interface AIJob {
  id: string
  kind: string
  status: string
  last_error: string | null
  progress: Record<string, unknown>
}
export const getAIJobsApi = () => request<ApiResponseData<AIJob[]>>({ url: "admin/ai/jobs", method: "get" })
export const retryAIJobApi = (id: string) => request<ApiResponseData<{ job_id: string }>>({ url: `admin/ai/jobs/${id}/retry`, method: "post" })
