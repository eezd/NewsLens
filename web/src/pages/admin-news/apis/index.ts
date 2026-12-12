import type { Job, Page } from "@@/apis/admin/jobs"
import type { Analysis } from "@@/apis/news"
import { request } from "@/http/axios"

export interface NewsItem {
  id: string
  title: string
  source: string
  canonical_url: string
  published_at: string
  fetched_at: string
  content_status: string
  revision: number
  body_length: number
  analysis_status: string
  analysis_id: string | null
  summary: string | null
  category: string | null
  importance: number | null
  latest_job: Job | null
}
export interface NewsDetail extends NewsItem {
  discard_reason: string | null
  body_text: string | null
  analysis: (Analysis & { model_id: string, reasoning_effort: string, skill_hash: string, config_hash: string }) | null
}
export function getNewsApi(params: { q?: string, source?: string, date_from?: string, date_to?: string, category?: string, analysis_status?: string, page: number, page_size: number }) {
  return request<ApiResponseData<Page<NewsItem>>>({
    url: "admin/news",
    params: {
      ...params,
      q: params.q || undefined,
      source: params.source || undefined,
      date_from: params.date_from || undefined,
      date_to: params.date_to || undefined,
      category: params.category || undefined,
      analysis_status: params.analysis_status || undefined
    }
  })
}
export const discardNewsApi = (id: string, reason: string) => request<ApiResponseData<null>>({ url: `admin/news/${id}/discard`, method: "post", data: { reason } })
export const getNewsDetailApi = (id: string) => request<ApiResponseData<NewsDetail>>({ url: `admin/news/${id}` })
