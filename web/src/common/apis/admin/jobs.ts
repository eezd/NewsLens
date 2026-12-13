import { request } from "@/http/axios"

export interface Job {
  id: string
  kind: string
  source: string | null
  status: string
  priority: number
  attempts: number
  enqueued_at: string | null
  completed_at: string | null
  progress: Record<string, unknown>
  last_error: string | null
  news_id: string | null
  news_title: string | null
  news_published_at: string | null
  report_date: string | null
  actions: { cancel: boolean, retry: boolean, open_browser: boolean }
  display_progress: { completed: number | null, total: number | null, percent: number | null, stage: string | null }
}
export interface Page<T> { items: T[], total: number, page: number, page_size: number }
export interface JobsPage extends Page<Job> { counts: Record<string, number> }
export function getJobsApi(params: { kind?: string, source?: string, status?: string, page: number, page_size: number }) {
  return request<ApiResponseData<JobsPage>>({
    url: "admin/jobs",
    params: { ...params, kind: params.kind || undefined, source: params.source || undefined, status: params.status || undefined }
  })
}
export const cancelJobApi = (id: string) => request<ApiResponseData<null>>({ url: `admin/jobs/${id}/cancel`, method: "post" })
