import { api } from './client'
import { taskStatusLabel, taskStatusTagType, type RequirementType } from '../utils/caseDictionaries'
import type { ExternalLinkItem } from './requirements'

export interface ReviewResult {
  id: number
  task_id: number
  draft_id: number
  score: number
  verdict: string
  payload: {
    score?: number
    verdict?: string
    issues?: string[]
    missing_scenarios?: string[]
    prompt_improvement_hints?: string[]
    ready_for_final?: boolean
    raw?: string
    [key: string]: unknown
  }
  created_at: string
}

export interface TaskItem {
  id: number
  requirement_id: number
  project_id?: number | null
  wiki_space_id: number
  wiki_space_name: string
  status: string
  auto_review?: boolean
  model_id: number | null
  prompt_template_id: number | null
  error_message: string | null
  title: string | null
  description: string | null
  focus_tags: string[]
  version_id?: number | null
  version_name?: string | null
  requirement_type?: RequirementType | string
  citation_count: number
  latest_draft_snippet: string | null
  latest_draft_version: number | null
  latest_review: ReviewResult | null
  finalized_draft_id?: number | null
  finalized_at?: string | null
  imported_case_ids?: number[]
  imported_case_count?: number
  generation_granularity: 'compact' | 'standard' | 'detailed' | string
  test_dimensions: string[]
  reference_case_count: number
  test_point_count: number
  created_by_user_id?: number | null
  created_by_username?: string | null
  created_by_display_name?: string | null
  created_at: string
  updated_at: string
}

export interface TaskCreate {
  requirement_id?: number | null
  title: string
  description: string
  source_filename?: string | null
  focus_tags?: string[]
  model_id?: number | null
  prompt_template_id?: number | null
  auto_review?: boolean
  run_generate?: boolean
  wiki_space_id?: number | null
  generation_granularity?: 'compact' | 'standard' | 'detailed'
  test_dimensions?: string[]
  reference_case_ids?: number[]
  reference_text?: string
  version_id?: number | null
  requirement_type?: RequirementType
  requirement_links?: ExternalLinkItem[]
  defect_links?: ExternalLinkItem[]
}

export interface DraftCaseStep {
  step_no: number
  action: string
  expected: string
}

export interface DraftCaseItem {
  case_key: string
  title: string
  priority: string
  type: string
  verification_goal: string
  preconditions: string
  trigger_action?: string
  expected_result?: string
  citation_ids?: string[]
  test_data: string
  steps: DraftCaseStep[]
  pending_items: string[]
  raw_md: string
}

export interface DraftPointGroup {
  test_point_id: number | null
  stable_key: string
  title: string
  verification_goal: string
  dimension: string
  priority: string
  citation_ids: number[]
  cases: DraftCaseItem[]
}

export interface CaseDraft {
  id: number
  task_id: number
  version: number
  content_md: string
  prompt_version_ref: string | null
  created_at: string
  points_with_cases?: DraftPointGroup[]
}

export interface TaskEvent {
  id: number
  task_id: number
  step: string
  message: string
  detail_json: string | null
  created_at: string
  wiki_space_id?: number | null
  wiki_space_name?: string
}

export interface TaskStreamPayload {
  status?: string
  message?: string
  text?: string
  delta?: string
  sequence?: number
  terminal?: 'completed' | 'failed' | null
  attempt?: number
}

export interface PromptRevision {
  id: number
  task_id: number
  base_prompt_id: number | null
  new_content: string
  status: string
  created_at: string
}

export interface TaskCitation {
  id: number
  title: string
  path: string
  score: number
  snippet: string
  wiki_page_id: number | null
  citation_type?: string
  source_chunk_id?: number | null
  knowledge_source_id?: number | null
  file_path?: string | null
  heading_path?: string | null
  external_metadata?: Record<string, unknown>
  evidence_snippet?: string
  content_excerpt?: string
  clause_ids?: string[]
  anchor_clause?: string | null
  available?: boolean
  legacy?: boolean
  legacy_reason?: string | null
}

export interface RetrievalSourceWarning {
  source_id?: number
  source_name?: string
  category?: string
  message: string
}

export interface RetrievalSourceStatus {
  source_id?: number | null
  source_name: string
  provider_type?: string
  mode: 'agent_mcp' | 'provider_api'
  status: 'succeeded' | 'no_hits' | 'failed' | 'fallback_api'
  hit_count: number
  warning_category?: string
  message?: string
}

export type RetrievalKnowledgeStatus = 'ready' | 'not_configured' | 'no_hits' | 'source_error'

export interface RetrievalCheckpoint {
  id: number
  task_id: number
  attempt: number
  version: number
  status: string
  query: string
  candidate_citations: TaskCitation[]
  selected_citation_ids: number[]
  supplemental_text: string
  idempotency_key: string | null
  created_at: string
  updated_at: string
  knowledge_status?: RetrievalKnowledgeStatus
  knowledge_message?: string
  source_warnings?: RetrievalSourceWarning[]
  source_statuses?: RetrievalSourceStatus[]
  conflict_groups?: KnowledgeConflict[]
}

export interface RetrievalCheckpointConfirm {
  selected_citation_ids: number[]
  supplemental_text: string
  expected_version: number
  idempotency_key: string
  allow_empty_context?: boolean
}

export interface KnowledgeConflictCandidate {
  id: number | null
  title: string
  space_id?: number | null
  space_name?: string
  space_scope?: string
  revision?: number | null
  assertion_summary?: string | null
}

export interface KnowledgeConflict { conflict_key: string; canonical_topic: string; candidates: KnowledgeConflictCandidate[] }

export interface TaskReferenceCase {
  id: number
  task_id: number
  source_case_id: number | null
  source_case_key: string | null
  title_snapshot: string
  content_md_snapshot: string
  content_hash: string
  source: 'case_library' | 'manual' | string
  created_at: string
}

export interface TestPointItem {
  id: number
  task_id: number
  checkpoint_id: number
  stable_key: string
  title: string
  verification_goal: string
  dimension: string
  priority: 'P0' | 'P1' | 'P2' | string
  sort_order: number
  is_selected: boolean
  is_excluded: boolean
  citation_ids: number[]
  created_at: string
  updated_at: string
}

export interface TestPointCheckpoint {
  id: number
  task_id: number
  retrieval_checkpoint_id: number | null
  attempt: number
  version: number
  status: string
  points: TestPointItem[]
  idempotency_key: string | null
  created_at: string
  updated_at: string
}

export interface CoveragePoint {
  stable_key: string
  title: string
  priority: string
  dimension: string
  selected: boolean
  excluded: boolean
  covered: boolean
  case_ids: number[]
  citation_ids: number[]
}

export interface CoverageCitation {
  citation_id: number
  title: string
  path: string
  test_point_keys: string[]
  case_ids: number[]
  used: boolean
}

export interface CoverageSummary {
  task_id: number
  total_test_points: number
  selected_test_points: number
  covered_test_points: number
  uncovered_test_points: number
  coverage_percent: number
  points: CoveragePoint[]
  citations: CoverageCitation[]
}

export type ApplyPromptMode = 'task_temp'

export const IN_PROGRESS_STATUSES = new Set([
  'retrieving',
  'generating',
  'reviewing',
  'optimizing',
  'revising',
  'regenerating',
  'generating_test_points',
])

export function shouldPollTaskStatus(status: string | null | undefined): boolean {
  return Boolean(status && IN_PROGRESS_STATUSES.has(status))
}

/** Append ?project_id=… for project-scoped task endpoints. */
function _projectQuery(projectId?: number | null): string {
  if (!projectId) return ''
  return `?project_id=${projectId}`
}

export function listTasks(opts?: { requirement_id?: number; version_id?: number }) {
  const query = new URLSearchParams()
  if (opts?.requirement_id != null) query.set('requirement_id', String(opts.requirement_id))
  if (opts?.version_id != null) query.set('version_id', String(opts.version_id))
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<TaskItem[]>(`/api/tasks${suffix}`)
}

export function getTask(id: number, projectId?: number | null) {
  return api<TaskItem>(`/api/tasks/${id}${_projectQuery(projectId)}`)
}

/** SSE 地址：EventSource 不吃 client.ts 的自动 project_id 注入，必须手工拼 query。 */
export function taskStreamUrl(id: number, projectId: number) {
  return `/api/tasks/${id}/stream${_projectQuery(projectId)}`
}

export function deleteTask(id: number) {
  return api<{ ok: boolean; id: number }>(`/api/tasks/${id}`, { method: 'DELETE' })
}

export function updateTaskModel(id: number, modelId: number | null) {
  return api<TaskItem>(`/api/tasks/${id}/model`, {
    method: 'PATCH',
    body: JSON.stringify({ model_id: modelId }),
  })
}

export function stopTask(id: number, projectId?: number | null) {
  return api<TaskItem>(`/api/tasks/${id}/stop${_projectQuery(projectId)}`, { method: 'POST' })
}

export function createTask(body: TaskCreate) {
  return api<TaskItem>('/api/tasks', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function generateTask(id: number, opts?: { auto_review?: boolean }) {
  const q = opts?.auto_review ? '?auto_review=true' : ''
  return api<TaskItem>(`/api/tasks/${id}/generate${q}`, { method: 'POST' })
}

export function reviewTask(id: number) {
  return api<TaskItem>(`/api/tasks/${id}/review`, { method: 'POST' })
}

export function optimizePromptTask(id: number) {
  return api<TaskItem>(`/api/tasks/${id}/optimize-prompt`, { method: 'POST' })
}

export interface ReviseFromReviewRequest {
  review_id?: number
  selected_issue_indices?: number[]
  selected_missing_indices?: number[]
  extra_instruction?: string
}

export function reviseFromReviewTask(id: number, body: ReviseFromReviewRequest, projectId?: number | null) {
  return api<TaskItem>(`/api/tasks/${id}/revise-from-review${_projectQuery(projectId)}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function regenerateTask(id: number) {
  return api<TaskItem>(`/api/tasks/${id}/regenerate`, { method: 'POST' })
}

export interface FinalizeConflict {
  case_key: string
  existing_case_id: number
  existing_title: string
  existing_status: string
  new_title: string
}

export interface FinalizeConflicts {
  conflicts: FinalizeConflict[]
}

export function getFinalizeConflicts(id: number, draftId?: number | null) {
  const query = draftId == null ? '' : `?draft_id=${draftId}`
  return api<FinalizeConflicts>(`/api/tasks/${id}/finalize-conflicts${query}`)
}

export function finalizeTask(id: number, draftId?: number | null, overwriteExisting = false) {
  const body: { draft_id?: number; overwrite_existing?: boolean } = {}
  if (draftId != null) body.draft_id = draftId
  if (overwriteExisting) body.overwrite_existing = true
  return api<TaskItem>(`/api/tasks/${id}/finalize`, {
    method: 'POST',
    ...(Object.keys(body).length ? { body: JSON.stringify(body) } : {}),
  })
}

export function applyPrompt(
  id: number,
  body: { revision_id: number; mode?: 'task_temp'; content?: string },
) {
  const { mode = 'task_temp', ...rest } = body
  return api<TaskItem>(`/api/tasks/${id}/apply-prompt`, {
    method: 'POST',
    body: JSON.stringify({ ...rest, mode }),
  })
}

export function listDrafts(id: number, projectId?: number | null) {
  return api<CaseDraft[]>(`/api/tasks/${id}/drafts${_projectQuery(projectId)}`)
}

export function listEvents(id: number, projectId?: number | null) {
  return api<TaskEvent[]>(`/api/tasks/${id}/events${_projectQuery(projectId)}`)
}

export function listReviews(id: number, projectId?: number | null) {
  return api<ReviewResult[]>(`/api/tasks/${id}/reviews${_projectQuery(projectId)}`)
}

export function listRevisions(id: number, projectId?: number | null) {
  return api<PromptRevision[]>(`/api/tasks/${id}/revisions${_projectQuery(projectId)}`)
}

export function listCitations(id: number, projectId?: number | null) {
  return api<TaskCitation[]>(`/api/tasks/${id}/citations${_projectQuery(projectId)}`)
}

export function getRetrievalCheckpoint(id: number, projectId?: number | null) {
  return api<RetrievalCheckpoint>(`/api/tasks/${id}/retrieval-checkpoint${_projectQuery(projectId)}`)
}

export function confirmRetrievalCheckpoint(id: number, body: RetrievalCheckpointConfirm) {
  return api<TaskItem>(`/api/tasks/${id}/retrieval-checkpoint/confirm`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function optimizeRequirement(body: {
  title: string
  description: string
  focus_tags?: string[]
  model_id?: number | null
}) {
  return api<{
    title: string
    description: string
    questions: string[]
    prompt_type: string
  }>('/api/tasks/requirement-optimize', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function getTestPointCheckpoint(id: number, projectId?: number | null) {
  return api<TestPointCheckpoint>(`/api/tasks/${id}/test-points${_projectQuery(projectId)}`)
}

export function editTestPoints(id: number, body: {
  points: Array<Partial<TestPointItem> & {
    stable_key: string
    title: string
    verification_goal: string
    dimension: string
    priority: string
    sort_order: number
    is_selected: boolean
    is_excluded: boolean
    citation_ids: number[]
  }>
  expected_version: number
}) {
  return api<TestPointCheckpoint>(`/api/tasks/${id}/test-points`, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function confirmTestPoints(id: number, body: {
  points: Array<{
    stable_key: string
    title: string
    verification_goal: string
    dimension: string
    priority: string
    sort_order: number
    is_selected: boolean
    is_excluded: boolean
    citation_ids: number[]
  }>
  expected_version: number
  idempotency_key: string
}) {
  return api<TaskItem>(`/api/tasks/${id}/test-points/confirm`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function listTaskReferences(id: number, projectId?: number | null) {
  return api<TaskReferenceCase[]>(`/api/tasks/${id}/references${_projectQuery(projectId)}`)
}

export function getTaskCoverage(id: number, projectId?: number | null) {
  return api<CoverageSummary>(`/api/tasks/${id}/coverage${_projectQuery(projectId)}`)
}

export function statusLabel(status: string): string {
  return taskStatusLabel(status)
}

export function statusTagType(status: string): '' | 'success' | 'warning' | 'info' | 'danger' {
  return taskStatusTagType(status)
}
