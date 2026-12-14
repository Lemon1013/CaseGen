import { api } from './client'

export interface MonitorConfigItem {
  id?: number | null
  project_id: number
  enabled: boolean
  artifactory_url: string
  artifactory_repo: string
  path_pattern: string
  version_regex: string
  has_artifactory_token: boolean
  has_webhook_secret: boolean
  quiet_window_minutes: number
  completion_marker: string
  last_poll_cursor?: string | null
  last_polled_at?: string | null
  jira_url: string
  jira_auth_type: 'pat' | 'basic' | string
  jira_email: string
  has_jira_token: boolean
  jira_acceptance_field: string
  jira_removed_statuses: string[]
  doc_rules: Record<string, string[]>
  revision_rules: Record<string, unknown>
  noise_headings: string[]
  diff_similarity_threshold: number
  first_version_top_k: number
  low_confidence_threshold: number
  low_confidence_tag: string
  gitlab_enabled: boolean
  gitlab_url: string
  gitlab_project_id: string
  has_gitlab_token: boolean
  notify_webhook_url: string
  im_notify_enabled: boolean
  im_channel_id?: number | null
  im_group_name_template: string
  im_notify_on_manual_upload: boolean
  webhook_endpoint: string
}

export interface MonitorConfigUpdatePayload {
  enabled?: boolean
  artifactory_url?: string
  artifactory_repo?: string
  path_pattern?: string
  version_regex?: string
  artifactory_token?: string
  webhook_secret?: string
  quiet_window_minutes?: number
  completion_marker?: string
  jira_url?: string
  jira_auth_type?: 'pat' | 'basic'
  jira_email?: string
  jira_token?: string
  jira_acceptance_field?: string
  jira_removed_statuses?: string[]
  doc_rules?: Record<string, string[]>
  noise_headings?: string[]
  diff_similarity_threshold?: number
  first_version_top_k?: number
  low_confidence_threshold?: number
  low_confidence_tag?: string
  gitlab_enabled?: boolean
  gitlab_url?: string
  gitlab_project_id?: string
  gitlab_token?: string
  notify_webhook_url?: string
  im_notify_enabled?: boolean
  im_channel_id?: number | null
  im_group_name_template?: string
  im_notify_on_manual_upload?: boolean
}

export interface MonitorDeliveryItem {
  id: number
  project_id: number
  config_id?: number | null
  version: string
  trigger_source: string
  archive_filename: string
  sha256: string
  status: string
  failed_stage?: string | null
  error_message?: string | null
  stabilize_until?: string | null
  base_delivery_id?: number | null
  base_version?: string | null
  platform_version_id?: number | null
  evidence_mode: string
  skip_jira: boolean
  use_llm: boolean
  stage_metrics: Record<string, number>
  parse_logs: string[]
  summary_counts: Record<string, number>
  created_at: string
  updated_at: string
}

export interface MonitorDocumentItem {
  id: number
  delivery_id: number
  doc_identity: string
  filename: string
  doc_type: string
  diff_status: string
  sha256: string
  has_markdown: boolean
  has_preview: boolean
  section_count: number
  revision_rows: Array<Record<string, unknown>>
  added_revisions: Array<Record<string, unknown>>
  audit_warnings: string[]
  created_at: string
}

export interface MonitorSectionItem {
  id: number
  document_id: number
  section_lineage_id: string
  heading_path: string
  numbering: string
  title_norm: string
  level: number
  sort_order: number
  content_md: string
  content_hash: string
  page_start?: number | null
  page_end?: number | null
}

export interface MonitorDocumentMarkdown {
  document: MonitorDocumentItem
  markdown: string
  sections: MonitorSectionItem[]
}

export interface MonitorChangeUnitItem {
  id: number
  delivery_id: number
  document_id?: number | null
  doc_identity: string
  doc_type: string
  section_lineage_id: string
  heading_path: string
  change_type: 'ADDED' | 'MODIFIED' | 'DELETED' | string
  old_text: string
  new_text: string
  diff_text: string
  pages: number[]
  substantive: boolean
  is_unclaimed: boolean
  ignored: boolean
  claimed_jira_keys: string[]
}

export interface MonitorDiffData {
  delivery_id: number
  version: string
  base_delivery_id?: number | null
  base_version?: string | null
  evidence_mode: string
  documents: MonitorDocumentItem[]
  change_units: MonitorChangeUnitItem[]
}

export interface MonitorSnapshotItem {
  id: number
  delivery_id: number
  jira_key: string
  issuetype: string
  requirement_type: 'feature' | 'bugfix' | string
  title: string
  summary: Record<string, unknown>
  confidence: number
  evidence_mode: string
  change_class: string
  platform_req_id?: number | null
  sync_status: string
  error_message?: string | null
  matched_change_unit_ids: number[]
  linked_section_ids: number[]
  linked_section_lineages: string[]
  updated_at: string
}

export interface VersionMonitorOverview {
  platform_version_id: number
  delivery?: MonitorDeliveryItem | null
  documents: MonitorDocumentItem[]
  snapshots: MonitorSnapshotItem[]
  unclaimed_changes: MonitorChangeUnitItem[]
}

export function getMonitorConfig(projectId?: number | null) {
  const qs = projectId ? `?project_id=${projectId}` : ''
  return api<MonitorConfigItem>(`/api/req-monitor/config${qs}`)
}

export function updateMonitorConfig(body: MonitorConfigUpdatePayload, projectId?: number | null) {
  const qs = projectId ? `?project_id=${projectId}` : ''
  return api<MonitorConfigItem>(`/api/req-monitor/config${qs}`, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function testMonitorConfig(target: 'artifactory' | 'jira' | 'notify', projectId?: number | null) {
  const qs = projectId ? `?project_id=${projectId}` : ''
  return api<{ ok: boolean; message: string }>(`/api/req-monitor/config/test${qs}`, {
    method: 'POST',
    body: JSON.stringify({ target }),
  })
}

export function pollArtifactoryNow() {
  return api<{ ok: boolean; discovered: number; delivery_ids: number[] }>('/api/req-monitor/poll', {
    method: 'POST',
  })
}

export function uploadDeliveryArchive(params: {
  file: File
  version: string
  base_delivery_id?: number | null
  skip_jira?: boolean
  use_llm?: boolean
  wait?: boolean
}) {
  const form = new FormData()
  form.append('file', params.file)
  form.append('version', params.version)
  if (params.base_delivery_id) form.append('base_delivery_id', String(params.base_delivery_id))
  form.append('skip_jira', String(params.skip_jira ?? true))
  form.append('use_llm', String(params.use_llm ?? false))
  const qs = params.wait ? '?wait=true' : ''
  return api<MonitorDeliveryItem>(`/api/req-monitor/deliveries/upload${qs}`, {
    method: 'POST',
    body: form,
  })
}

export function listMonitorDeliveries(status?: string) {
  const qs = status ? `?status=${encodeURIComponent(status)}` : ''
  return api<MonitorDeliveryItem[]>(`/api/req-monitor/deliveries${qs}`)
}

export function startMonitorDelivery(deliveryId: number, wait = false) {
  return api<MonitorDeliveryItem>(
    `/api/req-monitor/deliveries/${deliveryId}/start${wait ? '?wait=true' : ''}`,
    { method: 'POST' },
  )
}

export function retryMonitorDelivery(deliveryId: number, fromStage?: string | null, wait = false) {
  return api<MonitorDeliveryItem>(
    `/api/req-monitor/deliveries/${deliveryId}/retry${wait ? '?wait=true' : ''}`,
    {
      method: 'POST',
      body: JSON.stringify({ from_stage: fromStage || null }),
    },
  )
}

export function switchDeliveryBase(deliveryId: number, baseDeliveryId: number | null, rerun = true, wait = false) {
  return api<MonitorDeliveryItem>(
    `/api/req-monitor/deliveries/${deliveryId}/base${wait ? '?wait=true' : ''}`,
    {
      method: 'PATCH',
      body: JSON.stringify({ base_delivery_id: baseDeliveryId, rerun }),
    },
  )
}

export function getDocumentMarkdown(deliveryId: number, docId: number) {
  return api<MonitorDocumentMarkdown>(
    `/api/req-monitor/deliveries/${deliveryId}/documents/${docId}/markdown`,
  )
}

export function monitorDocumentPreviewUrl(
  deliveryId: number,
  docId: number,
  projectId?: number | null,
  download = false,
): string {
  const q = new URLSearchParams()
  if (projectId) q.set('project_id', String(projectId))
  if (download) q.set('download', 'true')
  const suffix = q.toString() ? `?${q.toString()}` : ''
  return `/api/req-monitor/deliveries/${deliveryId}/documents/${docId}/preview${suffix}`
}

export function getDeliveryDiff(deliveryId: number) {
  return api<MonitorDiffData>(`/api/req-monitor/deliveries/${deliveryId}/diff`)
}

export function resynthesizeSnapshot(
  deliveryId: number,
  snapshotId: number,
  wait = true,
  useLlm?: boolean,
) {
  const q = new URLSearchParams()
  q.set('wait', wait ? 'true' : 'false')
  if (useLlm !== undefined) q.set('use_llm', useLlm ? 'true' : 'false')
  return api<MonitorDeliveryItem>(
    `/api/req-monitor/deliveries/${deliveryId}/snapshots/${snapshotId}/resynthesize?${q.toString()}`,
    { method: 'POST' },
  )
}

export function updateSnapshotSections(deliveryId: number, snapshotId: number, sectionIds: number[]) {
  return api<MonitorSnapshotItem>(
    `/api/req-monitor/deliveries/${deliveryId}/snapshots/${snapshotId}/sections`,
    {
      method: 'PUT',
      body: JSON.stringify({ section_ids: sectionIds }),
    },
  )
}

export function createRequirementFromUnclaimed(
  deliveryId: number,
  changeUnitId: number,
  body: { title: string; requirement_type: 'feature' | 'bugfix'; external_key?: string | null },
) {
  return api<{ ok: boolean; requirement_id: number; change_unit_id: number }>(
    `/api/req-monitor/deliveries/${deliveryId}/unclaimed/${changeUnitId}/create-requirement`,
    {
      method: 'POST',
      body: JSON.stringify(body),
    },
  )
}

export function ignoreUnclaimedChange(deliveryId: number, changeUnitId: number, ignored: boolean) {
  return api<{ ok: boolean; change_unit_id: number; ignored: boolean }>(
    `/api/req-monitor/deliveries/${deliveryId}/unclaimed/${changeUnitId}/ignore`,
    {
      method: 'POST',
      body: JSON.stringify({ ignored }),
    },
  )
}

export function getVersionMonitorOverview(versionId: number) {
  return api<VersionMonitorOverview>(`/api/req-monitor/versions/${versionId}/overview`)
}
