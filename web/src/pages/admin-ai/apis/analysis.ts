import { request } from "@/http/axios"

export interface AnalysisProgress {
  start_at: string
  end_at: string
  counts: Record<"total" | "ready" | "analysed" | "missing_content" | "excluded" | "queued" | "running" | "failed" | "cancelled" | "succeeded" | "unsubmitted", number>
}
export interface AnalysisBackfill { start_at: string, end_at: string, submitted: number }
export const getAnalysisProgressApi = (params: { start_at: string, end_at?: string }) => request<ApiResponseData<AnalysisProgress>>({ url: "admin/ai/analyses/progress", params })
export const backfillAnalysesApi = (start_at: string) => request<ApiResponseData<AnalysisBackfill>>({ url: "admin/ai/analyses/backfill", method: "post", data: { start_at } })
