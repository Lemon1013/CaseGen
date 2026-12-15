<script setup lang="ts">
import { useAuthStore } from '../authStore'
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import {
  archiveRequirement,
  deleteRequirement,
  listRequirements,
  restoreRequirement,
  type RequirementItem,
} from '../api/requirements'
import { listVersions, type VersionItem } from '../api/versions'
import ExternalLinkPills from '../components/delivery/ExternalLinkPills.vue'
import RequirementFormDialog from '../components/delivery/RequirementFormDialog.vue'
import {
  REQUIREMENT_TYPE_OPTIONS,
  changeClassLabel,
  changeClassTagType,
  requirementStatusLabel,
  requirementStatusTagType,
  requirementTypeLabel,
  requirementTypeTagType,
  taskStatusLabel,
  taskStatusTagType,
  versionStatusLabel,
  workflowStageLabel,
  type RequirementType,
} from '../utils/caseDictionaries'
import { formatDateTime as formatTime } from '../utils/datetime'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const loading = ref(false)
const requirements = ref<RequirementItem[]>([])
const versions = ref<VersionItem[]>([])

const keyword = ref('')
// '' = all, 'unassigned' = unassigned_version, or numeric string version_id
const versionFilter = ref<string>('')
const typeFilter = ref<RequirementType | ''>('')
const changeClassFilter = ref<string>('')
const onlyAiPending = ref(false)
const includeArchived = ref(false)
const actingId = ref<number | null>(null)

const formVisible = ref(false)
const editingRequirement = ref<RequirementItem | null>(null)
const formDefaultVersionId = ref<number | null>(null)

function baseProjectQuery(): Record<string, string> {
  const query: Record<string, string> = {}
  const pid = Array.isArray(route.query.project_id) ? route.query.project_id[0] : route.query.project_id
  if (pid) query.project_id = String(pid)
  return query
}

function clearQueryKeys(keys: string[]) {
  const keySet = new Set(keys)
  const hasAny = keys.some((k) => k in route.query)
  if (!hasAny) return
  const query: Record<string, string> = {}
  for (const [key, value] of Object.entries(route.query)) {
    if (value === undefined || keySet.has(key)) continue
    const normalized = Array.isArray(value) ? String(value[0] ?? '') : String(value)
    if (normalized) query[key] = normalized
  }
  void router.replace({ query })
}

function parsePositiveIntQuery(name: string): number | null {
  const raw = Array.isArray(route.query[name]) ? route.query[name][0] : route.query[name]
  const parsed = Number(raw)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

async function loadVersions() {
  if (!auth.canAccessPage('versions')) return
  try {
    versions.value = await listVersions({ include_archived: true })
  } catch {
    versions.value = []
  }
}

async function loadRequirements() {
  loading.value = true
  try {
    const isUnassigned = versionFilter.value === 'unassigned'
    const numericVersionId =
      versionFilter.value && !isUnassigned ? Number(versionFilter.value) : null
    requirements.value = await listRequirements({
      version_id: numericVersionId && Number.isInteger(numericVersionId) ? numericVersionId : undefined,
      unassigned_version: isUnassigned || undefined,
      requirement_type: typeFilter.value,
      change_class: changeClassFilter.value || undefined,
      tag: onlyAiPending.value ? 'AI待确认' : undefined,
      include_archived: includeArchived.value,
      keyword: keyword.value,
    })
  } catch (e) {
    ElMessage.error(`加载需求列表失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

async function loadAll() {
  await loadVersions()
  const qVersionId = parsePositiveIntQuery('version_id')
  if (qVersionId != null) {
    if (versions.value.some((v) => v.id === qVersionId)) {
      versionFilter.value = String(qVersionId)
    } else {
      clearQueryKeys(['version_id'])
    }
  }
  await loadRequirements()
  syncQueryRequirementDrawer()
}

function syncQueryRequirementDrawer() {
  const qReqId = parsePositiveIntQuery('requirement_id')
  if (qReqId == null) return
  void router.replace({
    path: `/requirements/${qReqId}`,
    query: baseProjectQuery(),
  })
}

function openCreateDialog() {
  editingRequirement.value = null
  const currentVid = Number(versionFilter.value)
  formDefaultVersionId.value = Number.isInteger(currentVid) && currentVid > 0 ? currentVid : null
  formVisible.value = true
}

function goDetail(row: RequirementItem) {
  void router.push({
    path: `/requirements/${row.id}`,
    query: baseProjectQuery(),
  })
}

function goGenerate(row: RequirementItem) {
  if (row.status === 'archived') return
  void router.push({
    path: '/tasks/new',
    query: { ...baseProjectQuery(), requirement_id: String(row.id) },
  })
}

function goVersion(versionId: number) {
  void router.push({
    path: '/versions',
    query: { ...baseProjectQuery(), version_id: String(versionId) },
  })
}

async function handleToggleArchive(row: RequirementItem) {
  const isArchived = row.status === 'archived'
  actingId.value = row.id
  try {
    if (isArchived) {
      await restoreRequirement(row.id)
      ElMessage.success('需求已恢复')
    } else {
      await archiveRequirement(row.id)
      ElMessage.success('需求已归档')
    }
    await loadRequirements()
  } catch (e) {
    ElMessage.error(`${isArchived ? '恢复' : '归档'}失败：${(e as Error).message}`)
  } finally {
    actingId.value = null
  }
}

async function handleDelete(row: RequirementItem) {
  try {
    await ElMessageBox.confirm(
      `确认彻底删除需求 #${row.id}「${row.title}」？若已关联生成任务或测试用例，将无法删除并提示改用归档。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  actingId.value = row.id
  try {
    await deleteRequirement(row.id)
    ElMessage.success('需求已删除')
    await loadRequirements()
  } catch (e) {
    ElMessage.error((e as Error).message || '删除需求失败')
  } finally {
    actingId.value = null
  }
}

async function onSaved() {
  await loadRequirements()
}

watch(
  () => route.query.requirement_id,
  () => {
    syncQueryRequirementDrawer()
  },
)

watch(
  () => route.query.version_id,
  () => {
    const qVid = parsePositiveIntQuery('version_id')
    if (qVid != null && versions.value.some((v) => v.id === qVid)) {
      if (versionFilter.value !== String(qVid)) {
        versionFilter.value = String(qVid)
        void loadRequirements()
      }
    }
  },
)

onMounted(loadAll)
</script>

<template>
  <div class="page requirements-page">
    <div class="page-header">
      <div>
        <h1 class="page-title">需求管理</h1>
        <p class="page-subtitle">管理项目下的新功能与问题修复需求，绑定版本与双平台链接，追踪全流程进展</p>
      </div>
      <div class="page-actions">
        <el-button :icon="Refresh" :loading="loading" @click="loadRequirements">刷新</el-button>
        <el-button type="primary" :icon="Plus" @click="openCreateDialog">新建需求</el-button>
      </div>
    </div>

    <el-card shadow="never" class="filter-card">
      <div class="filter-bar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索标题、描述或标签"
          :prefix-icon="Search"
          style="width: 240px"
          @keyup.enter="loadRequirements"
          @clear="loadRequirements"
        />
        <el-select
          v-model="versionFilter"
          clearable
          filterable
          placeholder="全部版本"
          style="width: 200px"
          @change="loadRequirements"
        >
          <el-option label="全部版本" value="" />
          <el-option label="未绑定版本" value="unassigned" />
          <el-option
            v-for="ver in versions"
            :key="ver.id"
            :label="`${ver.name}（${versionStatusLabel(ver.status)}）`"
            :value="String(ver.id)"
          />
        </el-select>
        <el-select
          v-model="typeFilter"
          clearable
          placeholder="需求类型"
          style="width: 130px"
          @change="loadRequirements"
        >
          <el-option
            v-for="opt in REQUIREMENT_TYPE_OPTIONS"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>
        <el-select
          v-model="changeClassFilter"
          clearable
          placeholder="变更分类"
          style="width: 145px"
          @change="loadRequirements"
        >
          <el-option label="首次接入" value="first_import" />
          <el-option label="新增" value="added" />
          <el-option label="变更" value="modified" />
          <el-option label="延续" value="continued" />
          <el-option label="延续(文档有改动)" value="continued_doc_changed" />
          <el-option label="移除" value="removed" />
        </el-select>
        <div class="switch-item">
          <span class="switch-label">仅看 AI待确认</span>
          <el-switch v-model="onlyAiPending" @change="loadRequirements" />
        </div>
        <div class="switch-item">
          <span class="switch-label">显示已归档</span>
          <el-switch v-model="includeArchived" @change="loadRequirements" />
        </div>
        <el-button @click="loadRequirements">查询</el-button>
      </div>
    </el-card>

    <el-table
      v-loading="loading"
      :data="requirements"
      stripe
      empty-text="暂无需求，点击右上角「新建需求」或前往用例生成创建"
      class="requirements-table"
      @row-click="goDetail"
    >
      <el-table-column label="需求" min-width="230">
        <template #default="{ row }">
          <div class="req-title-cell">
            <span class="req-id font-mono">{{ row.external_key || `#${row.id}` }}</span>
            <span class="req-title">{{ row.title }}</span>
            <el-tag
              v-if="row.change_class"
              :type="changeClassTagType(row.change_class)"
              size="small"
              effect="light"
            >
              {{ changeClassLabel(row.change_class) }}
            </el-tag>
            <el-tag
              v-if="row.focus_tags?.includes('AI待确认')"
              type="warning"
              size="small"
              effect="plain"
            >
              AI待确认
            </el-tag>
            <el-tag
              v-if="row.manual_edited_fields?.length"
              type="info"
              size="small"
              effect="plain"
            >
              人工保护
            </el-tag>
            <el-tag
              v-if="row.status === 'archived'"
              :type="requirementStatusTagType(row.status)"
              size="small"
              effect="plain"
            >
              {{ requirementStatusLabel(row.status) }}
            </el-tag>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="类型" width="95">
        <template #default="{ row }">
          <el-tag :type="requirementTypeTagType(row.requirement_type)" size="small" effect="light">
            {{ requirementTypeLabel(row.requirement_type) }}
          </el-tag>
        </template>
      </el-table-column>

      <el-table-column label="所属版本" width="140">
        <template #default="{ row }">
          <button
            v-if="row.version_id"
            type="button"
            class="version-pill font-mono"
            :disabled="!auth.canAccessPage('versions')"
            @click.stop="goVersion(row.version_id)"
          >
            {{ row.version_name || `版本 #${row.version_id}` }}
          </button>
          <span v-else class="muted">-</span>
        </template>
      </el-table-column>

      <el-table-column label="双平台链接" min-width="175">
        <template #default="{ row }">
          <ExternalLinkPills
            :requirement-links="row.requirement_links"
            :defect-links="row.defect_links"
            compact
            :max-visible="2"
          />
        </template>
      </el-table-column>

      <el-table-column label="全流程进展" min-width="210">
        <template #default="{ row }">
          <div v-if="row.workflow_summary" class="workflow-summary-cell">
            <div class="workflow-stage-row">
              <el-tag
                v-if="row.workflow_summary.latest_task_status"
                :type="taskStatusTagType(row.workflow_summary.latest_task_status)"
                size="small"
                effect="light"
              >
                {{ taskStatusLabel(row.workflow_summary.latest_task_status) }}
              </el-tag>
              <el-tag v-else type="info" size="small" effect="plain">
                {{ workflowStageLabel(row.workflow_summary.stage) }}
              </el-tag>
              <span
                v-if="row.workflow_summary.latest_review_score != null"
                class="score-inline font-mono"
                :class="{ good: row.workflow_summary.latest_review_score >= 80 }"
              >
                {{ row.workflow_summary.latest_review_score }}分
              </span>
            </div>
            <div class="workflow-counts">
              <span>用例 <strong class="font-mono">{{ row.workflow_summary.active_case_count }}</strong></span>
              <span>产物 <strong class="font-mono">{{ row.workflow_summary.platform_artifact_count }}</strong></span>
            </div>
          </div>
          <span v-else class="muted">-</span>
        </template>
      </el-table-column>

      <el-table-column label="更新时间" width="160">
        <template #default="{ row }">
          {{ formatTime(row.updated_at) }}
        </template>
      </el-table-column>

      <el-table-column label="操作" width="245" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click.stop="goDetail(row)">详情/编辑</el-button>
          <el-button
            link
            type="primary"
            :disabled="row.status === 'archived'"
            :title="row.status === 'archived' ? '已归档需求请先恢复后再生成用例' : ''"
            v-if="auth.canAccessPage('tasks')"
            @click.stop="goGenerate(row)"
          >
            去生成用例
          </el-button>
          <el-button
            link
            :type="row.status === 'archived' ? 'success' : 'warning'"
            :loading="actingId === row.id"
            @click.stop="handleToggleArchive(row)"
          >
            {{ row.status === 'archived' ? '恢复' : '归档' }}
          </el-button>
          <el-button
            link
            type="danger"
            :loading="actingId === row.id"
            @click.stop="handleDelete(row)"
          >
            删除
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <RequirementFormDialog
      v-model="formVisible"
      :requirement="editingRequirement"
      :versions="versions"
      :default-version-id="formDefaultVersionId"
      @saved="onSaved"
    />
  </div>
</template>

<style scoped>
.filter-card {
  margin-bottom: 16px;
}

.filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.switch-item {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.switch-label {
  font-size: 13px;
  color: var(--cg-text-secondary);
}

.requirements-table :deep(.el-table__row) {
  cursor: pointer;
}

.req-title-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.req-id {
  color: var(--cg-accent-brand-deep);
  font-weight: 700;
  font-size: 12.5px;
  flex-shrink: 0;
}

.req-title {
  font-weight: 500;
  color: var(--cg-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.version-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  border: 1px solid var(--cg-border-strong);
  background: var(--cg-surface);
  color: var(--cg-text);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  max-width: 125px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition: all 0.15s ease;
}

.version-pill:hover {
  border-color: var(--cg-accent-brand);
  color: var(--cg-accent-brand-deep);
  background: var(--cg-accent-brand-soft);
}

.workflow-summary-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.workflow-stage-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.score-inline {
  font-size: 12px;
  color: var(--cg-text-secondary);
}

.workflow-counts {
  display: flex;
  gap: 10px;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.workflow-counts strong {
  color: var(--cg-text);
}

.muted {
  color: var(--cg-text-muted);
}

.font-mono {
  font-family: var(--cg-font-mono);
}
</style>
