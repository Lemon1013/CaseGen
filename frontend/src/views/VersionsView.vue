<script setup lang="ts">
import { useAuthStore } from '../authStore'
import { onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import {
  listRequirements,
  type ExternalLinkItem,
  type RequirementItem,
} from '../api/requirements'
import {
  bindVersionRequirements,
  createVersion,
  deleteVersion,
  listVersions,
  updateVersion,
  type VersionItem,
} from '../api/versions'
import ExternalLinkPills from '../components/delivery/ExternalLinkPills.vue'
import ExternalLinksEditor from '../components/delivery/ExternalLinksEditor.vue'
import RequirementFormDialog from '../components/delivery/RequirementFormDialog.vue'
import RequirementWorkflowDrawer from '../components/delivery/RequirementWorkflowDrawer.vue'
import VersionWorkflowDrawer from '../components/delivery/VersionWorkflowDrawer.vue'
import {
  VERSION_STATUS_OPTIONS,
  requirementTypeLabel,
  versionStatusLabel,
  versionStatusTagType,
  type VersionStatus,
} from '../utils/caseDictionaries'
import { formatDateTime as formatTime } from '../utils/datetime'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const loading = ref(false)
const versions = ref<VersionItem[]>([])
const allVersions = ref<VersionItem[]>([])
const keyword = ref('')
const statusFilter = ref<VersionStatus | ''>('')
const includeArchived = ref(false)
const deletingId = ref<number | null>(null)

// Version create / edit dialog
const versionDialogVisible = ref(false)
const editingVersion = ref<VersionItem | null>(null)
const savingVersion = ref(false)
const unassignedRequirements = ref<RequirementItem[]>([])
const loadingUnassigned = ref(false)

const versionForm = reactive({
  name: '',
  description: '',
  status: 'planning' as VersionStatus,
  target_date: '' as string | null,
  requirement_links: [] as ExternalLinkItem[],
  defect_links: [] as ExternalLinkItem[],
  requirement_ids: [] as number[],
})

// Version workflow drawer
const workflowDrawerVisible = ref(false)
const activeVersionId = ref<number | null>(null)
const versionDrawerRef = ref<InstanceType<typeof VersionWorkflowDrawer> | null>(null)

// Bind existing requirements dialog
const bindDialogVisible = ref(false)
const bindTargetVersionId = ref<number | null>(null)
const bindSelectedIds = ref<number[]>([])
const bindCandidates = ref<RequirementItem[]>([])
const loadingBindCandidates = ref(false)
const bindingSubmitting = ref(false)

// Requirement form & workflow drawers opened from VersionWorkflowDrawer
const reqFormVisible = ref(false)
const editingRequirement = ref<RequirementItem | null>(null)
const reqDefaultVersionId = ref<number | null>(null)
const reqLockVersion = ref(false)

const reqDrawerVisible = ref(false)
const activeRequirementId = ref<number | null>(null)
const reqDrawerRef = ref<InstanceType<typeof RequirementWorkflowDrawer> | null>(null)

function clearVersionQueryParam() {
  if (!('version_id' in route.query)) return
  const query: Record<string, string> = {}
  for (const [key, value] of Object.entries(route.query)) {
    if (value === undefined || key === 'version_id') continue
    const normalized = Array.isArray(value) ? String(value[0] ?? '') : String(value)
    if (normalized) query[key] = normalized
  }
  void router.replace({ query })
}

function parseQueryVersionId(): number | null {
  const raw = Array.isArray(route.query.version_id)
    ? route.query.version_id[0]
    : route.query.version_id
  const parsed = Number(raw)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

async function load() {
  loading.value = true
  try {
    const [filteredRows, allRows] = await Promise.all([
      listVersions({
        status: statusFilter.value,
        keyword: keyword.value,
        include_archived: includeArchived.value,
      }),
      listVersions({ include_archived: true }).catch(() => [] as VersionItem[]),
    ])
    versions.value = filteredRows
    allVersions.value = allRows.length ? allRows : filteredRows
    syncQueryVersionDrawer()
  } catch (e) {
    ElMessage.error(`加载版本列表失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

function syncQueryVersionDrawer() {
  const qid = parseQueryVersionId()
  if (qid == null) return
  const pool = allVersions.value.length ? allVersions.value : versions.value
  if (pool.some((item) => item.id === qid)) {
    activeVersionId.value = qid
    workflowDrawerVisible.value = true
  } else {
    clearVersionQueryParam()
  }
}

function openWorkflow(row: VersionItem) {
  activeVersionId.value = row.id
  workflowDrawerVisible.value = true
}

function validateAndNormalizeLinks(
  links: ExternalLinkItem[],
  groupName: string,
): ExternalLinkItem[] | null {
  const result: ExternalLinkItem[] = []
  for (const item of links) {
    const label = (item.label || '').trim()
    const url = (item.url || '').trim()
    if (!label && !url) continue
    if (!url) {
      ElMessage.warning(`${groupName}存在未填写 URL 的条目，请补全或删除`)
      return null
    }
    try {
      const parsed = new URL(url)
      if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.host) {
        ElMessage.warning(`${groupName}包含无效链接：${url}`)
        return null
      }
    } catch {
      ElMessage.warning(`${groupName}包含无效链接：${url}`)
      return null
    }
    result.push({ label, url })
  }
  return result
}

async function openCreateDialog() {
  editingVersion.value = null
  versionForm.name = ''
  versionForm.description = ''
  versionForm.status = 'planning'
  versionForm.target_date = null
  versionForm.requirement_links = []
  versionForm.defect_links = []
  versionForm.requirement_ids = []
  versionDialogVisible.value = true
  if (!auth.canAccessPage('requirements')) return
  loadingUnassigned.value = true
  try {
    unassignedRequirements.value = await listRequirements({ unassigned_version: true })
  } catch {
    unassignedRequirements.value = []
  } finally {
    loadingUnassigned.value = false
  }
}

function openEditDialog(row: VersionItem) {
  editingVersion.value = row
  versionForm.name = row.name
  versionForm.description = row.description || ''
  versionForm.status = (
    VERSION_STATUS_OPTIONS.some((opt) => opt.value === row.status) ? row.status : 'planning'
  ) as VersionStatus
  versionForm.target_date = row.target_date || null
  versionForm.requirement_links = (row.requirement_links || []).map((item) => ({
    label: item.label,
    url: item.url,
  }))
  versionForm.defect_links = (row.defect_links || []).map((item) => ({
    label: item.label,
    url: item.url,
  }))
  versionForm.requirement_ids = []
  versionDialogVisible.value = true
}

async function handleSaveVersion() {
  const name = versionForm.name.trim()
  if (!name) {
    ElMessage.warning('请填写版本号或版本名称')
    return
  }
  const reqLinks = validateAndNormalizeLinks(versionForm.requirement_links, '需求平台链接')
  if (reqLinks === null) return
  const defLinks = validateAndNormalizeLinks(versionForm.defect_links, '缺陷平台链接')
  if (defLinks === null) return

  savingVersion.value = true
  try {
    if (editingVersion.value) {
      await updateVersion(editingVersion.value.id, {
        name,
        description: versionForm.description.trim(),
        status: versionForm.status,
        target_date: versionForm.target_date || null,
        requirement_links: reqLinks,
        defect_links: defLinks,
      })
      ElMessage.success('版本已更新')
    } else {
      await createVersion({
        name,
        description: versionForm.description.trim(),
        status: versionForm.status,
        target_date: versionForm.target_date || null,
        requirement_links: reqLinks,
        defect_links: defLinks,
        requirement_ids: versionForm.requirement_ids,
      })
      ElMessage.success('版本已创建')
    }
    versionDialogVisible.value = false
    await load()
    if (workflowDrawerVisible.value) {
      await versionDrawerRef.value?.reload()
    }
  } catch (e) {
    ElMessage.error(`${editingVersion.value ? '更新' : '创建'}版本失败：${(e as Error).message}`)
  } finally {
    savingVersion.value = false
  }
}

async function handleDeleteVersion(row: VersionItem) {
  try {
    await ElMessageBox.confirm(
      `确认删除版本「${row.name}」？已关联的 ${row.summary.requirement_count} 条子需求将自动解绑并保留，不会被删除。`,
      '删除版本确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  deletingId.value = row.id
  try {
    const res = await deleteVersion(row.id)
    ElMessage.success(
      res.unbound_requirement_count > 0
        ? `版本已删除，已解绑 ${res.unbound_requirement_count} 条需求`
        : '版本已删除',
    )
    if (activeVersionId.value === row.id) {
      workflowDrawerVisible.value = false
      activeVersionId.value = null
      clearVersionQueryParam()
    }
    await load()
  } catch (e) {
    ElMessage.error(`删除版本失败：${(e as Error).message}`)
  } finally {
    deletingId.value = null
  }
}

async function openBindDialog(versionId: number) {
  bindTargetVersionId.value = versionId
  bindSelectedIds.value = []
  bindDialogVisible.value = true
  loadingBindCandidates.value = true
  try {
    const allReqs = await listRequirements()
    bindCandidates.value = allReqs.filter((item) => item.version_id !== versionId)
  } catch (e) {
    bindCandidates.value = []
    ElMessage.error(`加载可关联需求失败：${(e as Error).message}`)
  } finally {
    loadingBindCandidates.value = false
  }
}

async function handleBindSubmit() {
  if (!bindTargetVersionId.value || !bindSelectedIds.value.length) {
    ElMessage.warning('请至少选择一条需求')
    return
  }
  bindingSubmitting.value = true
  try {
    await bindVersionRequirements(bindTargetVersionId.value, bindSelectedIds.value)
    ElMessage.success(`已关联 ${bindSelectedIds.value.length} 条需求`)
    bindDialogVisible.value = false
    await load()
    await versionDrawerRef.value?.reload()
  } catch (e) {
    ElMessage.error(`关联需求失败：${(e as Error).message}`)
  } finally {
    bindingSubmitting.value = false
  }
}

function openCreateChildRequirement(versionId: number) {
  editingRequirement.value = null
  reqDefaultVersionId.value = versionId
  reqLockVersion.value = true
  reqFormVisible.value = true
}

function openEditChildRequirement(item: RequirementItem) {
  editingRequirement.value = item
  reqDefaultVersionId.value = item.version_id ?? null
  reqLockVersion.value = false
  reqFormVisible.value = true
}

function openChildRequirementWorkflow(requirementId: number) {
  activeRequirementId.value = requirementId
  reqDrawerVisible.value = true
}

function goVersionDetail(row: VersionItem) {
  const query: Record<string, string> = {}
  const pid = Array.isArray(route.query.project_id) ? route.query.project_id[0] : route.query.project_id
  if (pid) query.project_id = String(pid)
  void router.push({ path: `/versions/${row.id}`, query })
}

async function onRequirementSaved() {
  await load()
  if (workflowDrawerVisible.value) {
    await versionDrawerRef.value?.reload()
  }
  if (reqDrawerVisible.value) {
    await reqDrawerRef.value?.reload()
  }
}

watch(
  () => route.query.version_id,
  () => {
    syncQueryVersionDrawer()
  },
)

onMounted(load)
</script>

<template>
  <div class="page versions-page">
    <div class="page-header">
      <div>
        <h1 class="page-title">版本交付</h1>
        <p class="page-subtitle">管理版本交付计划、关联子需求与双平台链接，按版本维度追溯全流程与产物</p>
      </div>
      <div class="page-actions">
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        <el-button type="primary" :icon="Plus" @click="openCreateDialog">新建版本</el-button>
      </div>
    </div>

    <el-card shadow="never" class="filter-card">
      <div class="filter-bar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索版本号或版本说明"
          :prefix-icon="Search"
          style="width: 260px"
          @keyup.enter="load"
          @clear="load"
        />
        <el-select
          v-model="statusFilter"
          clearable
          placeholder="版本状态"
          style="width: 140px"
          @change="load"
        >
          <el-option
            v-for="opt in VERSION_STATUS_OPTIONS"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>
        <div class="switch-item">
          <span class="switch-label">显示已归档</span>
          <el-switch v-model="includeArchived" @change="load" />
        </div>
        <el-button @click="load">查询</el-button>
      </div>
    </el-card>

    <el-table
      v-loading="loading"
      :data="versions"
      stripe
      empty-text="暂无交付版本，点击右上角「新建版本」创建第一个版本"
      class="versions-table"
      @row-click="openWorkflow"
    >
      <el-table-column label="版本" min-width="200">
        <template #default="{ row }">
          <div class="version-cell">
            <div style="display: flex; align-items: center; gap: 6px">
              <span class="version-name font-mono">{{ row.name }}</span>
              <el-tag v-if="row.source && row.source !== 'manual'" size="small" effect="plain">
                {{ row.source === 'artifactory' ? '监控' : '上传' }}
              </el-tag>
            </div>
            <p v-if="row.description" class="version-desc-snippet">{{ row.description }}</p>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <el-tag :type="versionStatusTagType(row.status)" size="small" effect="light">
            {{ versionStatusLabel(row.status) }}
          </el-tag>
        </template>
      </el-table-column>

      <el-table-column label="目标日期" width="115">
        <template #default="{ row }">
          <span class="font-mono muted-date">{{ row.target_date || '-' }}</span>
        </template>
      </el-table-column>

      <el-table-column label="子需求拆分" width="165">
        <template #default="{ row }">
          <div class="breakdown-cell">
            <span class="breakdown-total font-mono">{{ row.summary.requirement_count }} 条</span>
            <span class="breakdown-sub">
              新功能 {{ row.summary.feature_count }} · 修复 {{ row.summary.bugfix_count }}
            </span>
          </div>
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

      <el-table-column label="下游产物" width="175">
        <template #default="{ row }">
          <div class="downstream-metrics">
            <span>任务 <strong class="font-mono">{{ row.summary.task_count }}</strong></span>
            <span>用例 <strong class="font-mono">{{ row.summary.active_case_count }}</strong></span>
            <span>产物 <strong class="font-mono">{{ row.summary.platform_artifact_count }}</strong></span>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="更新时间" width="160">
        <template #default="{ row }">
          {{ formatTime(row.updated_at) }}
        </template>
      </el-table-column>

      <el-table-column label="操作" width="245" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click.stop="goVersionDetail(row)">版本详情</el-button>
          <el-button link @click.stop="openWorkflow(row)">快览抽屉</el-button>
          <el-button link @click.stop="openEditDialog(row)">编辑</el-button>
          <el-button
            link
            type="danger"
            :loading="deletingId === row.id"
            @click.stop="handleDeleteVersion(row)"
          >
            删除
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog
      v-model="versionDialogVisible"
      :title="editingVersion ? `编辑版本 ${editingVersion.name}` : '新建版本'"
      width="680px"
      :close-on-click-modal="!savingVersion"
    >
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="版本名称 / 版本号" required>
          <el-input
            v-model="versionForm.name"
            maxlength="120"
            show-word-limit
            placeholder="例如：v2.4.0 或 2026-Q4 支付稳定性迭代"
          />
        </el-form-item>

        <div class="form-row-two">
          <el-form-item label="版本状态">
            <el-select v-model="versionForm.status" style="width: 100%">
              <el-option
                v-for="opt in VERSION_STATUS_OPTIONS"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
          </el-form-item>

          <el-form-item label="目标交付日期">
            <el-date-picker
              v-model="versionForm.target_date"
              type="date"
              value-format="YYYY-MM-DD"
              placeholder="可选：选择目标日期"
              style="width: 100%"
            />
          </el-form-item>
        </div>

        <el-form-item label="版本说明">
          <el-input
            v-model="versionForm.description"
            type="textarea"
            :rows="3"
            maxlength="5000"
            show-word-limit
            placeholder="可选：填写版本交付目标、重点范围或发布说明"
          />
        </el-form-item>

        <el-form-item v-if="!editingVersion && auth.canAccessPage('requirements')" label="初始关联未绑定需求（可选）">
          <el-select
            v-model="versionForm.requirement_ids"
            multiple
            filterable
            collapse-tags
            collapse-tags-tooltip
            :loading="loadingUnassigned"
            placeholder="可选：直接选择尚未绑定版本的需求"
            style="width: 100%"
          >
            <el-option
              v-for="req in unassignedRequirements"
              :key="req.id"
              :label="`#${req.id} [${requirementTypeLabel(req.requirement_type)}] ${req.title}`"
              :value="req.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="需求平台链接">
          <ExternalLinksEditor
            v-model="versionForm.requirement_links"
            add-label="添加需求链接"
            label-placeholder="单号或标题，如 REL-240"
            empty-text="暂未关联需求平台链接"
          />
        </el-form-item>

        <el-form-item label="缺陷平台链接">
          <ExternalLinksEditor
            v-model="versionForm.defect_links"
            add-label="添加缺陷链接"
            label-placeholder="单号或标题，如 BUG-LIST-240"
            empty-text="暂未关联缺陷平台链接"
          />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button :disabled="savingVersion" @click="versionDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingVersion" @click="handleSaveVersion">
          {{ editingVersion ? '保存修改' : '创建版本' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="bindDialogVisible"
      title="关联已有需求到当前版本"
      width="580px"
      :close-on-click-modal="!bindingSubmitting"
    >
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="选择要关联的需求" required>
          <el-select
            v-model="bindSelectedIds"
            multiple
            filterable
            :loading="loadingBindCandidates"
            placeholder="搜索并选择项目下的需求"
            style="width: 100%"
          >
            <el-option
              v-for="req in bindCandidates"
              :key="req.id"
              :label="`#${req.id} [${requirementTypeLabel(req.requirement_type)}] ${req.title}${req.version_name ? `（当前：${req.version_name}）` : '（未绑定）'}`"
              :value="req.id"
            />
          </el-select>
          <div class="bind-hint">
            若所选需求当前绑定在其他版本，关联后将自动迁移到本版本。
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button :disabled="bindingSubmitting" @click="bindDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="bindingSubmitting"
          :disabled="!bindSelectedIds.length"
          @click="handleBindSubmit"
        >
          确认关联
        </el-button>
      </template>
    </el-dialog>

    <VersionWorkflowDrawer
      ref="versionDrawerRef"
      v-model="workflowDrawerVisible"
      :version-id="activeVersionId"
      @create-requirement="openCreateChildRequirement"
      @bind-requirements="openBindDialog"
      @edit-requirement="openEditChildRequirement"
      @open-requirement="openChildRequirementWorkflow"
      @changed="load"
    />

    <RequirementFormDialog
      v-model="reqFormVisible"
      :requirement="editingRequirement"
      :versions="allVersions.length ? allVersions : versions"
      :default-version-id="reqDefaultVersionId"
      :lock-version="reqLockVersion"
      @saved="onRequirementSaved"
    />

    <RequirementWorkflowDrawer
      ref="reqDrawerRef"
      v-model="reqDrawerVisible"
      :requirement-id="activeRequirementId"
      @edit="openEditChildRequirement"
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

.versions-table :deep(.el-table__row) {
  cursor: pointer;
}

.version-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.version-name {
  font-weight: 700;
  color: var(--cg-text);
  font-size: 13.5px;
}

.version-desc-snippet {
  margin: 0;
  font-size: 12px;
  color: var(--cg-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 280px;
}

.muted-date {
  font-size: 12.5px;
  color: var(--cg-text-secondary);
}

.breakdown-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.breakdown-total {
  font-weight: 600;
  font-size: 13px;
  color: var(--cg-text);
}

.breakdown-sub {
  font-size: 11.5px;
  color: var(--cg-text-muted);
}

.downstream-metrics {
  display: flex;
  gap: 10px;
  font-size: 12.5px;
  color: var(--cg-text-secondary);
}

.downstream-metrics strong {
  color: var(--cg-text);
}

.form-row-two {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}

.bind-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.font-mono {
  font-family: var(--cg-font-mono);
}

@media (max-width: 640px) {
  .form-row-two {
    grid-template-columns: 1fr;
  }
}
</style>
