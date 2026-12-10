import type { AIPurpose } from "@@/apis/admin/ai"
import type { Page } from "@@/apis/admin/jobs"
import { request } from "@/http/axios"

export interface Skill {
  revision: number
  content: string
  hash: string
  created_at: string | null
  created_by: string | null
  change_note: string
  rollback_from: number | null
  deleted_at: string | null
  origin: "builtin" | "custom"
}
export interface SkillVersion extends Omit<Skill, "content"> { is_current: boolean }
export const getSkillApi = (purpose: AIPurpose) => request<ApiResponseData<Skill>>({ url: `admin/skills/${purpose}` })
export const getVersionsApi = (purpose: AIPurpose, page: number) => request<ApiResponseData<Page<SkillVersion>>>({ url: `admin/skills/${purpose}/versions`, params: { page, page_size: 10 } })
export const getVersionApi = (purpose: AIPurpose, revision: number) => request<ApiResponseData<Skill>>({ url: `admin/skills/${purpose}/versions/${revision}` })
export const getDiffApi = (purpose: AIPurpose, from: number, to: number) => request<ApiResponseData<{ from_revision: number, to_revision: number, diff: string }>>({ url: `admin/skills/${purpose}/diff`, params: { from_revision: from, to_revision: to } })
export const saveSkillApi = (purpose: AIPurpose, data: { content: string, change_note: string, expected_revision: number }) => request<ApiResponseData<Skill>>({ url: `admin/skills/${purpose}/versions`, method: "post", data })
export const rollbackSkillApi = (purpose: AIPurpose, data: { target_revision: number, change_note: string, expected_revision: number }) => request<ApiResponseData<Skill>>({ url: `admin/skills/${purpose}/rollback`, method: "post", data })
export const deleteVersionApi = (purpose: AIPurpose, revision: number) => request<ApiResponseData<null>>({ url: `admin/skills/${purpose}/versions/${revision}`, method: "delete" })
