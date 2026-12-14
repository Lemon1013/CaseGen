import { api } from './client'
import type {
  CaseTraceItem,
  ExternalLinkItem,
  PlatformArtifactTraceItem,
  PlatformRenderTraceItem,
  RequirementItem,
  TaskTraceItem,
} from './requirements'
import type { VersionStatus } from '../utils/caseDictionaries'

export interface VersionSummaryCounts {
  requirement_count: number
  feature_count: number
  bugfix_count: number
  covered_requirement_count: number
  task_count: number
  running_task_count: number
  finalized_task_count: number
  active_case_count: number
  p0_case_count: number
  p1_case_count: number
  p2_case_count: number
  platform_render_count: number
  platform_artifact_count: number
}

export interface VersionItem {
  id: number
  project_id: number
  name: string
  description: string
  status: VersionStatus | string
  target_date?: string | null
  external_key?: string | null
  source?: string
  artifact_url?: string | null
  monitor_delivery_id?: number | null
  requirement_links: ExternalLinkItem[]
  defect_links: ExternalLinkItem[]
  released_at?: string | null
  created_at: string
  updated_at: string
  summary: VersionSummaryCounts
}

export interface VersionCreate {
  name: string
  description?: string
  status?: VersionStatus
  target_date?: string | null
  external_key?: string | null
  source?: 'manual' | 'artifactory' | 'upload'
  artifact_url?: string | null
  requirement_links?: ExternalLinkItem[]
  defect_links?: ExternalLinkItem[]
  requirement_ids?: number[]
}

export interface VersionUpdate {
  name?: string
  description?: string
  status?: VersionStatus
  target_date?: string | null
  requirement_links?: ExternalLinkItem[]
  defect_links?: ExternalLinkItem[]
}

export interface VersionDeleteResult {
  ok: boolean
  id: number
  unbound_requirement_count: number
}

export interface VersionWorkflow {
  version: VersionItem
  requirements: RequirementItem[]
  tasks: TaskTraceItem[]
  cases: CaseTraceItem[]
  platform_renders: PlatformRenderTraceItem[]
  platform_artifacts: PlatformArtifactTraceItem[]
}

export interface ListVersionsOptions {
  project_id?: number | null
  status?: VersionStatus | ''
  external_key?: string
  name?: string
  keyword?: string
  include_archived?: boolean
}

export function listVersions(opts?: ListVersionsOptions) {
  const query = new URLSearchParams()
  if (opts?.project_id != null && Number.isInteger(opts.project_id) && opts.project_id > 0) {
    query.set('project_id', String(opts.project_id))
  }
  if (opts?.status) query.set('status', opts.status)
  if (opts?.external_key?.trim()) query.set('external_key', opts.external_key.trim())
  if (opts?.name?.trim()) query.set('name', opts.name.trim())
  if (opts?.keyword?.trim()) query.set('keyword', opts.keyword.trim())
  if (opts?.include_archived) query.set('include_archived', 'true')
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<VersionItem[]>(`/api/versions${suffix}`)
}

export function createVersion(body: VersionCreate) {
  return api<VersionItem>('/api/versions', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function getVersion(id: number) {
  return api<VersionItem>(`/api/versions/${id}`)
}

export function updateVersion(id: number, body: VersionUpdate) {
  return api<VersionItem>(`/api/versions/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

export function deleteVersion(id: number) {
  return api<VersionDeleteResult>(`/api/versions/${id}`, {
    method: 'DELETE',
  })
}

export function bindVersionRequirements(versionId: number, requirementIds: number[]) {
  return api<VersionItem>(`/api/versions/${versionId}/requirements/bind`, {
    method: 'POST',
    body: JSON.stringify({ requirement_ids: requirementIds }),
  })
}

export function unbindVersionRequirement(versionId: number, requirementId: number) {
  return api<{ ok: boolean; version_id: number; requirement_id: number }>(
    `/api/versions/${versionId}/requirements/${requirementId}/unbind`,
    { method: 'POST' },
  )
}

export function getVersionWorkflow(versionId: number) {
  return api<VersionWorkflow>(`/api/versions/${versionId}/workflow`)
}

export function versionCasesExportUrl(versionId: number) {
  return `/api/versions/${versionId}/export-cases`
}
