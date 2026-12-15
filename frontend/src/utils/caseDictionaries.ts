export type TaskStatusTagType = '' | 'success' | 'warning' | 'info' | 'danger'
export type PriorityTagType = 'danger' | 'warning' | 'primary' | 'info'
export type DimensionTagType = 'primary' | 'success' | 'warning' | 'danger' | 'info'
export type CaseStatusTagType = 'success' | 'info'
export type CasePriority = 'P0' | 'P1' | 'P2'

export const CASE_PRIORITIES: readonly CasePriority[] = ['P0', 'P1', 'P2']

export const TASK_STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  retrieving: '检索中',
  awaiting_confirmation: '等待确认',
  generating_test_points: '生成测试点中',
  awaiting_test_point_confirmation: '等待测试点确认',
  generating: '生成中',
  generated: '已生成',
  reviewing: '评审中',
  reviewed: '已评审',
  optimizing: '优化中',
  revising: '修订中',
  regenerating: '再生成中',
  finalized: '已终版',
  failed: '失败',
}

export const TASK_STATUS_TAG_TYPES: Record<string, TaskStatusTagType> = {
  draft: '',
  retrieving: 'warning',
  awaiting_confirmation: 'warning',
  generating_test_points: 'warning',
  awaiting_test_point_confirmation: 'warning',
  generating: 'warning',
  generated: 'info',
  reviewing: 'warning',
  reviewed: 'info',
  optimizing: 'warning',
  revising: 'warning',
  regenerating: 'warning',
  finalized: 'success',
  failed: 'danger',
}

export function taskStatusLabel(status?: string | null): string {
  if (!status) return ''
  return TASK_STATUS_LABELS[status] || status
}

export function taskStatusTagType(status?: string | null): TaskStatusTagType {
  if (!status) return ''
  return TASK_STATUS_TAG_TYPES[status] ?? ''
}

export const PRIORITY_TAG_TYPES: Record<CasePriority, PriorityTagType> = {
  P0: 'danger',
  P1: 'warning',
  P2: 'info',
}

export function normalizePriority(
  priority?: string | null,
  fallback: CasePriority = 'P1',
): CasePriority {
  const normalized = (priority || '').trim().toUpperCase()
  if (normalized === 'P0' || normalized === 'P1' || normalized === 'P2') {
    return normalized
  }
  return fallback
}

export function priorityTagType(priority?: string | null): PriorityTagType {
  const normalized = (priority || '').trim().toUpperCase()
  if (normalized === 'P0') return PRIORITY_TAG_TYPES.P0
  if (normalized === 'P1') return PRIORITY_TAG_TYPES.P1
  if (normalized === 'P2') return PRIORITY_TAG_TYPES.P2
  return 'info'
}

export const DIMENSION_LABELS: Record<string, string> = {
  positive: '正向',
  negative: '反向',
  boundary: '边界',
  permission: '权限',
  security: '安全',
  compatibility: '兼容性',
  performance: '性能',
  capacity: '容量',
  reliability: '可靠性',
  disaster_recovery: '灾备',
  recovery: '恢复',
  usability: '可用性',
}

export const DIMENSION_TAG_TYPES: Record<string, DimensionTagType> = {
  positive: 'primary',
  boundary: 'warning',
  negative: 'danger',
  permission: 'info',
  security: 'info',
  compatibility: 'info',
  performance: 'info',
  capacity: 'info',
  reliability: 'warning',
  disaster_recovery: 'warning',
  recovery: 'info',
  usability: 'info',
}

export function dimensionLabel(dimension?: string | null): string {
  if (!dimension) return ''
  return DIMENSION_LABELS[dimension] || DIMENSION_LABELS[dimension.toLowerCase()] || dimension
}

export function dimensionTagType(dimension?: string | null): DimensionTagType {
  const normalized = (dimension || '').trim().toLowerCase()
  if (!normalized) return 'info'
  if (normalized in DIMENSION_TAG_TYPES) {
    return DIMENSION_TAG_TYPES[normalized]
  }
  if (normalized.includes('positive') || normalized.includes('正向') || normalized.includes('主流程')) {
    return 'primary'
  }
  if (normalized.includes('boundary') || normalized.includes('边界')) {
    return 'warning'
  }
  if (
    normalized.includes('negative')
    || normalized.includes('反向')
    || normalized.includes('异常')
    || normalized.includes('容错')
  ) {
    return 'danger'
  }
  if (normalized.includes('permission') || normalized.includes('auth') || normalized.includes('权限')) {
    return 'info'
  }
  return 'info'
}

export const CASE_STATUS_LABELS: Record<string, string> = {
  active: '当前',
  archived: '已归档',
}

export const CASE_STATUS_TAG_TYPES: Record<string, CaseStatusTagType> = {
  active: 'success',
  archived: 'info',
}

export function caseStatusLabel(status?: string | null): string {
  if (!status) return ''
  return CASE_STATUS_LABELS[status] || status
}

export function caseStatusTagType(status?: string | null): CaseStatusTagType {
  if (!status) return 'info'
  return CASE_STATUS_TAG_TYPES[status] ?? 'info'
}

export type CaseConflictStrategy = 'error' | 'overwrite' | 'skip'

export type VersionStatus = 'planning' | 'in_progress' | 'testing' | 'released' | 'archived'
export type VersionStatusTagType = 'info' | 'primary' | 'warning' | 'success'
export type RequirementType = 'feature' | 'bugfix'
export type RequirementTypeTagType = 'primary' | 'warning'
export type RequirementStatus = 'active' | 'archived'
export type RequirementStatusTagType = 'success' | 'info'
export type WorkflowStage = 'requirement' | 'generating' | 'generated' | 'cased' | 'rendered'

export const VERSION_STATUS_OPTIONS: ReadonlyArray<{ value: VersionStatus; label: string }> = [
  { value: 'planning', label: '规划中' },
  { value: 'in_progress', label: '研发中' },
  { value: 'testing', label: '测试中' },
  { value: 'released', label: '已发布' },
  { value: 'archived', label: '已归档' },
]

export const VERSION_STATUS_LABELS: Record<string, string> = {
  planning: '规划中',
  in_progress: '研发中',
  testing: '测试中',
  released: '已发布',
  archived: '已归档',
}

export const VERSION_STATUS_TAG_TYPES: Record<string, VersionStatusTagType> = {
  planning: 'info',
  in_progress: 'primary',
  testing: 'warning',
  released: 'success',
  archived: 'info',
}

export function versionStatusLabel(status?: string | null): string {
  if (!status) return ''
  return VERSION_STATUS_LABELS[status] || status
}

export function versionStatusTagType(status?: string | null): VersionStatusTagType {
  if (!status) return 'info'
  return VERSION_STATUS_TAG_TYPES[status] ?? 'info'
}

export const REQUIREMENT_TYPE_OPTIONS: ReadonlyArray<{ value: RequirementType; label: string }> = [
  { value: 'feature', label: '新功能' },
  { value: 'bugfix', label: '问题修复' },
]

export const REQUIREMENT_TYPE_LABELS: Record<string, string> = {
  feature: '新功能',
  bugfix: '问题修复',
}

export const REQUIREMENT_TYPE_TAG_TYPES: Record<string, RequirementTypeTagType> = {
  feature: 'primary',
  bugfix: 'warning',
}

export function requirementTypeLabel(type?: string | null): string {
  if (!type) return '新功能'
  return REQUIREMENT_TYPE_LABELS[type] || type
}

export function requirementTypeTagType(type?: string | null): RequirementTypeTagType {
  if (!type) return 'primary'
  return REQUIREMENT_TYPE_TAG_TYPES[type] ?? 'primary'
}

export const REQUIREMENT_STATUS_LABELS: Record<string, string> = {
  active: '进行中',
  archived: '已归档',
}

export const REQUIREMENT_STATUS_TAG_TYPES: Record<string, RequirementStatusTagType> = {
  active: 'success',
  archived: 'info',
}

export function requirementStatusLabel(status?: string | null): string {
  if (!status) return '进行中'
  return REQUIREMENT_STATUS_LABELS[status] || status
}

export function requirementStatusTagType(status?: string | null): RequirementStatusTagType {
  if (!status) return 'success'
  return REQUIREMENT_STATUS_TAG_TYPES[status] ?? 'info'
}

export const WORKFLOW_STAGE_LABELS: Record<string, string> = {
  requirement: '需求就绪',
  generating: '生成中',
  generated: '已生成草稿',
  cased: '已入库用例',
  rendered: '已生成平台产物',
}

export function workflowStageLabel(stage?: string | null): string {
  if (!stage) return '需求就绪'
  return WORKFLOW_STAGE_LABELS[stage] || stage
}

export type RequirementChangeClass =
  | 'first_import'
  | 'added'
  | 'modified'
  | 'continued'
  | 'continued_doc_changed'
  | 'removed'

export const CHANGE_CLASS_LABELS: Record<string, string> = {
  first_import: '首次接入',
  added: '新增',
  modified: '变更',
  continued: '延续',
  continued_doc_changed: '延续(文档有改动)',
  removed: '移除',
}

export const CHANGE_CLASS_TAG_TYPES: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'primary'> = {
  first_import: 'primary',
  added: 'success',
  modified: 'warning',
  continued: 'info',
  continued_doc_changed: 'warning',
  removed: 'danger',
}

export function changeClassLabel(cls?: string | null): string {
  if (!cls) return ''
  return CHANGE_CLASS_LABELS[cls] || cls
}

export function changeClassTagType(cls?: string | null): 'success' | 'warning' | 'danger' | 'info' | 'primary' {
  if (!cls) return 'info'
  return CHANGE_CLASS_TAG_TYPES[cls] ?? 'info'
}

export interface CaseConflictStrategyOption {
  value: CaseConflictStrategy
  label: string
  description: string
}

export const CASE_CONFLICT_STRATEGY_OPTIONS: CaseConflictStrategyOption[] = [
  {
    value: 'error',
    label: '遇重名报错提示',
    description: '发现目标需求中已有同编号用例时中止入库并列出冲突，由你确认后再决定处理方式',
  },
  {
    value: 'overwrite',
    label: '覆盖更新已有用例',
    description: '用当前 Agent 生成的标题、优先级与正文覆盖同编号用例，并递增修订号与记录日志',
  },
  {
    value: 'skip',
    label: '跳过已有同编号用例',
    description: '保留目标需求中的原有同编号用例不变，仅写入不冲突的新编号用例',
  },
]
