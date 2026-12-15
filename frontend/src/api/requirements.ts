import { api } from './client'
import type { RequirementStatus, RequirementType, WorkflowStage } from '../utils/caseDictionaries'

export interface ExternalLinkItem {
  label: string
  url: string
}

export interface RequirementWorkflowSummary {
  task_count: number
  running_task_count: number
  latest_task_id?: number | null
  latest_task_status?: string | null
  latest_review_score?: number | null
  active_case_count: number
  archived_case_count: number
  platform_render_count: number
  platform_artifact_count: number
  stage: WorkflowStage | string
}

export interface RequirementCitationItem {
  doc: string
  heading_path: string
  pages: number[]
  doc_id?: number | null
  section_lineage_id?: string | null
  preview_url?: string | null
}

export interface RequirementJiraContent {
  jira_key: string
  summary: string
  description: string
  acceptance_criteria: string
  issuetype: string
  status: string
  remark: string
  updated_at?: string | null
}

export interface RequirementDiffItem {
  doc: string
  doc_type: string
  heading_path: string
  change_type: string
  content_snippet: string
  diff_text: string
  pages: number[]
  doc_id?: number | null
  section_lineage_id?: string | null
  change_unit_id?: number | null
}

export interface RequirementKbItem {
  title: string
  source_name: string
  snippet: string
  score?: number | null
  path: string
}

export interface RequirementSourceBlocks {
  jira_content?: RequirementJiraContent | null
  diff_items: RequirementDiffItem[]
  kb_items: RequirementKbItem[]
  user_supplement: string
  user_supplement_updated_at?: string | null
  summary_stale: boolean
}

export interface RequirementItem {
  id: number
  project_id?: number | null
  version_id?: number | null
  version_name?: string | null
  external_key?: string | null
  title: string
  description: string
  focus_tags: string[]
  source_filename?: string | null
  requirement_type: RequirementType | string
  status: RequirementStatus | string
  change_class?: string | null
  confidence?: number | null
  evidence_mode?: string | null
  citations?: RequirementCitationItem[]
  gaps?: string[]
  manual_edited_fields?: string[]
  extra?: Record<string, unknown>
  source_blocks?: RequirementSourceBlocks
  requirement_links: ExternalLinkItem[]
  defect_links: ExternalLinkItem[]
  archived_at?: string | null
  created_at: string
  updated_at: string
  workflow_summary?: RequirementWorkflowSummary | null
}

export interface RequirementTimelineItem {
  requirement_id: number
  version_id?: number | null
  version_name?: string | null
  title: string
  requirement_type: string
  status: string
  change_class?: string | null
  confidence?: number | null
  evidence_mode?: string | null
  task_count: number
  active_case_count: number
  created_at: string
  updated_at: string
}

export interface RequirementTimeline {
  requirement_id: number
  external_key?: string | null
  baseline_status?: string | null
  items: RequirementTimelineItem[]
}

export interface RequirementCreate {
  project_id?: number | null
  title: string
  external_key?: string | null
  description: string
  user_supplement?: string
  focus_tags?: string[]
  source_filename?: string | null
  version_id?: number | null
  requirement_type?: RequirementType
  requirement_links?: ExternalLinkItem[]
  defect_links?: ExternalLinkItem[]
}

export interface RequirementUpdate {
  title?: string
  external_key?: string | null
  description?: string
  user_supplement?: string
  focus_tags?: string[]
  version_id?: number | null
  requirement_type?: RequirementType
  requirement_links?: ExternalLinkItem[]
  defect_links?: ExternalLinkItem[]
  status?: RequirementStatus
}

export interface TaskTraceItem {
  id: number
  requirement_id: number
  status: string
  latest_draft_version?: number | null
  latest_review_score?: number | null
  latest_review_verdict?: string | null
  finalized_draft_id?: number | null
  finalized_at?: string | null
  created_at: string
  updated_at: string
}

export interface CaseTraceItem {
  id: number
  requirement_id: number
  case_key: string
  title: string
  priority: 'P0' | 'P1' | 'P2' | string
  status: 'active' | 'archived' | string
  source_type: 'pipeline' | 'agent_or_manual' | string
  source_task_id?: number | null
  updated_at: string
}

export interface PlatformArtifactTraceItem {
  id: number
  run_id: number
  kind: string
  filename: string
  media_type: string
  content_hash: string
  created_at: string
}

export interface PlatformRenderTraceItem {
  id: number
  wiki_space_id: number
  platform_id: number
  platform_name: string
  variant_id: number
  variant_name: string
  status: string
  matched_case_ids: number[]
  artifact_count: number
  created_at: string
  updated_at: string
}

export interface RequirementWorkflow {
  requirement: RequirementItem
  summary: RequirementWorkflowSummary
  tasks: TaskTraceItem[]
  cases: CaseTraceItem[]
  platform_renders: PlatformRenderTraceItem[]
  platform_artifacts: PlatformArtifactTraceItem[]
}

export interface RequirementDocImport {
  title: string
  text: string
  char_count: number
  stored_path: string
  sha256: string
}

export interface ListRequirementsOptions {
  project_id?: number | null
  version_id?: number | null
  unassigned_version?: boolean
  external_key?: string
  requirement_type?: RequirementType | ''
  change_class?: string
  tag?: string
  status?: RequirementStatus | ''
  include_archived?: boolean
  keyword?: string
}

export function listRequirements(opts?: number | null | ListRequirementsOptions) {
  const query = new URLSearchParams()
  if (typeof opts === 'number') {
    if (Number.isInteger(opts) && opts > 0) {
      query.set('project_id', String(opts))
    }
  } else if (opts && typeof opts === 'object') {
    if (opts.project_id != null && Number.isInteger(opts.project_id) && opts.project_id > 0) {
      query.set('project_id', String(opts.project_id))
    }
    if (opts.version_id != null && Number.isInteger(opts.version_id) && opts.version_id > 0) {
      query.set('version_id', String(opts.version_id))
    } else if (opts.unassigned_version) {
      query.set('unassigned_version', 'true')
    }
    if (opts.external_key?.trim()) query.set('external_key', opts.external_key.trim())
    if (opts.requirement_type) query.set('requirement_type', opts.requirement_type)
    if (opts.change_class) query.set('change_class', opts.change_class)
    if (opts.tag?.trim()) query.set('tag', opts.tag.trim())
    if (opts.status) query.set('status', opts.status)
    if (opts.include_archived) query.set('include_archived', 'true')
    if (opts.keyword?.trim()) query.set('keyword', opts.keyword.trim())
  }
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<RequirementItem[]>(`/api/requirements${suffix}`)
}

export function getRequirement(id: number) {
  return api<RequirementItem>(`/api/requirements/${id}`)
}

export function createRequirement(body: RequirementCreate) {
  return api<RequirementItem>('/api/requirements', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function updateRequirement(id: number, body: RequirementUpdate) {
  return api<RequirementItem>(`/api/requirements/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

export function archiveRequirement(id: number) {
  return api<RequirementItem>(`/api/requirements/${id}/archive`, {
    method: 'POST',
  })
}

export function restoreRequirement(id: number) {
  return api<RequirementItem>(`/api/requirements/${id}/restore`, {
    method: 'POST',
  })
}

export function deleteRequirement(id: number) {
  return api<{ ok: boolean; id: number }>(`/api/requirements/${id}`, {
    method: 'DELETE',
  })
}

export function getRequirementWorkflow(id: number) {
  return api<RequirementWorkflow>(`/api/requirements/${id}/workflow`)
}

export function getRequirementTimeline(id: number) {
  return api<RequirementTimeline>(`/api/requirements/${id}/timeline`)
}

export function importRequirementDoc(file: File, projectId?: number | null) {
  const form = new FormData()
  form.append('file', file)
  return api<RequirementDocImport>(
    `/api/requirements/import-doc${projectId ? `?project_id=${projectId}` : ''}`,
    { method: 'POST', body: form },
  )
}
