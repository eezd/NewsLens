import type { Coverage } from "@@/apis/admin/ai"
import type { Job, Page } from "@@/apis/admin/jobs"
import { request } from "@/http/axios"

export interface ReportItem {
  report_date: string
  state: string
  coverage: Coverage
  blockers: string[]
  can_generate: boolean
  latest_job: Job | null
  published_report: { id: string, revision: number, published_at: string, title: string } | null
}
export function getReportsApi(params: { date_from?: string, date_to?: string, page: number, page_size: number }) {
  return request<ApiResponseData<Page<ReportItem>>>({
    url: "admin/reports",
    params: { ...params, date_from: params.date_from || undefined, date_to: params.date_to || undefined }
  })
}
