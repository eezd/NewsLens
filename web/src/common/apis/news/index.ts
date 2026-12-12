import { request } from "@/http/axios"

export interface NewsAnalysisResult {
  title: string
  summary: string
  key_points: string[]
  impact: string[]
  uncertainties: string[]
  tags: string[]
  importance?: number | null
  category?: string | null
  keywords?: string[]
  content_importance?: number | null
  event?: {
    subject: string
    action: string
    object: string
    time: string
    stage?: "confirmed" | "forecast" | "planned" | "rumor" | "denied" | "unknown" | null
  } | null
}

export interface Analysis {
  id: string
  source: string
  source_url: string
  published_at: string
  generated_at: string
  result: NewsAnalysisResult
  packages?: Analysis[]
}

export interface DailyReport {
  id: string
  report_date: string
  revision: number
  published_at: string
  result: {
    title: string
    overview: string
    sections: { heading: string, items: { text: string, analysis_ids: string[] }[] }[]
    risks: string[]
  }
}

export interface CalendarData {
  timezone: string
  month: string
  days: { date: string, analysis_count: number, report_status: string }[]
}

export function getCalendarApi(month: string) {
  return request<ApiResponseData<CalendarData>>({ url: "public/calendar", params: { month } })
}

export interface AnalysisPage {
  items: Analysis[]
  total: number
  page: number
  page_size: number
}

export function getAnalysesApi(date: string, page = 1, source?: string) {
  return request<ApiResponseData<AnalysisPage>>({ url: "public/analyses", params: { date, page, page_size: 20, ...(source ? { source } : {}) } })
}

export function getAnalysisApi(id: string) {
  return request<ApiResponseData<Analysis>>({ url: `public/analyses/${encodeURIComponent(id)}` })
}

export function getReportApi(date: string) {
  return request<ApiResponseData<DailyReport>>({ url: `public/reports/${encodeURIComponent(date)}` })
}
