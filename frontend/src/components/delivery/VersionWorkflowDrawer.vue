<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Download,
  Link,
  List,
  Plus,
  Refresh,
  Tickets,
} from '@element-plus/icons-vue'
import { apiBlob } from '../../api/client'
import type { RequirementItem } from '../../api/requirements'
import {
  getVersionWorkflow,
  unbindVersionRequirement,
  versionCasesExportUrl,
  type VersionWorkflow,
} from '../../api/versions'
import { useAuthStore } from '../../authStore'
import {
  caseStatusLabel,
  caseStatusTagType,
  priorityTagType,
  requirementStatusLabel,
  requirementStatusTagType,
  requirementTypeLabel,
  requirementTypeTagType,
  taskStatusLabel,
  taskStatusTagType,
  versionStatusLabel,
  versionStatusTagType,
} from '../../utils/caseDictionaries'
import { formatDateTime as formatTime } from '../../utils/datetime'
import ExternalLinkPills from './ExternalLinkPills.vue'

const props = defineProps<{
  modelValue: boolean
  versionId: number | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  'create-requirement': [versionId: number]
  'bind-requirements': [versionId: number]
  'edit-requirement': [item: RequirementItem]
  'open-requirement': [requirementId: number]
  changed: []
}>()

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const loading = ref(false)
const exporting = ref(false)
const unbindingId = ref<number | null>(null)
const activeTab = ref('requirements')
const workflow = ref<VersionWorkflow | null>(null)
const errorText = ref('')
let loadSeq = 0

function baseProjectQuery(): Record<string, string> {
  const query: Record<string, string> = {}
  const pid = Array.isArray(route.query.project_id) ? route.query.project_id[0] : route.query.project_id
  if (pid) query.project_id = String(pid)
  return query
}

async function load() {
  if (!props.modelValue || !props.versionId) return
  const seq = ++loadSeq
  loading.value = true
  errorText.value = ''
  try {
    const data = await getVersionWorkflow(props.versionId)
    if (seq !== loadSeq) return
    workflow.value = data
  } catch (e) {
    if (seq !== loadSeq) return
    workflow.value = null
    errorText.value = (e as Error).message || '加载版本交付进展失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

watch(
  () => [props.modelValue, props.versionId] as const,
  ([visible, vid]) => {
    if (visible && vid) {
      activeTab.value = 'requirements'
      void load()
    } else if (!visible) {
      workflow.value = null
      errorText.value = ''
    }
  },
  { immediate: true },
)

const version = computed(() => workflow.value?.version ?? null)
const summary = computed(() => version.value?.summary ?? null)

const requirementTitleMap = computed(() => {
  const map = new Map<number, string>()
  for (const req of workflow.value?.requirements ?? []) {
    map.set(req.id, req.title)
  }
  return map
})

const coveragePercent = computed(() => {
  const s = summary.value
  if (!s || !s.requirement_count) return 0
  return Math.round((s.covered_requirement_count / s.requirement_count) * 100)
})

function reqTitle(reqId: number): string {
  return requirementTitleMap.value.get(reqId) || `需求 #${reqId}`
}

function goGenerate(reqId: number) {
  emit('update:modelValue', false)
  void router.push({
    path: '/tasks/new',
    query: { ...baseProjectQuery(), requirement_id: String(reqId) },
  })
}

function goVersionTasks() {
  if (!version.value) return
  emit('update:modelValue', false)
  void router.push({
    path: '/tasks',
    query: { ...baseProjectQuery(), version_id: String(version.value.id) },
  })
}

function goVersionCases() {
  if (!version.value) return
  emit('update:modelValue', false)
  void router.push({
    path: '/cases',
    query: { ...baseProjectQuery(), version_id: String(version.value.id) },
  })
}

function goTask(taskId: number) {
  if (!auth.canAccessPage('tasks')) return
  emit('update:modelValue', false)
  void router.push({
    path: `/tasks/${taskId}`,
    query: baseProjectQuery(),
  })
}

function goPlatform(path: string) {
  emit('update:modelValue', false)
  void router.push({ path, query: baseProjectQuery() })
}

async function handleUnbind(req: RequirementItem) {
  if (!version.value) return
  try {
    await ElMessageBox.confirm(
      `确认将需求 #${req.id}「${req.title}」从版本「${version.value.name}」解绑？需求本身及其任务、用例会被保留。`,
      '解绑确认',
      { type: 'warning', confirmButtonText: '解绑', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  unbindingId.value = req.id
  try {
    await unbindVersionRequirement(version.value.id, req.id)
    ElMessage.success('已解绑子需求')
    await load()
    emit('changed')
  } catch (e) {
    ElMessage.error(`解绑失败：${(e as Error).message}`)
  } finally {
    unbindingId.value = null
  }
}

async function handleExportVersionCases() {
  if (!version.value) return
  exporting.value = true
  try {
    const blob = await apiBlob(versionCasesExportUrl(version.value.id))
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `version-${version.value.name}-cases.md`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success('已导出版本用例 Markdown')
  } catch (e) {
    ElMessage.error(`导出失败：${(e as Error).message}`)
  } finally {
    exporting.value = false
  }
}

defineExpose({ reload: load })
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    size="min(1080px, 92vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #header>
      <div class="drawer-head">
        <div class="drawer-head-title-row">
          <span class="version-name font-mono">{{ version?.name || `版本 #${versionId}` }}</span>
          <el-tag
            v-if="version"
            :type="versionStatusTagType(version.status)"
            size="small"
            effect="light"
          >
            {{ versionStatusLabel(version.status) }}
          </el-tag>
          <span v-if="version?.target_date" class="target-date font-mono">
            目标日期：{{ version.target_date }}
          </span>
        </div>
        <div class="drawer-head-actions">
          <el-button size="small" :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
          <el-button
            v-if="auth.canAccessPage('requirements') && version"
            size="small"
            type="primary"
            :icon="Plus"
            @click="emit('create-requirement', version.id)"
          >
            新建子需求
          </el-button>
          <el-button
            v-if="auth.canAccessPage('requirements') && version"
            size="small"
            :icon="Link"
            @click="emit('bind-requirements', version.id)"
          >
            关联已有需求
          </el-button>
          <el-button
            v-if="version"
            size="small"
            :icon="Download"
            :loading="exporting"
            :disabled="!summary?.active_case_count"
            @click="handleExportVersionCases"
          >
            导出版本用例
          </el-button>
          <el-button v-if="auth.canAccessPage('tasks') && version" size="small" :icon="List" @click="goVersionTasks">
            查看版本任务
          </el-button>
          <el-button v-if="auth.canAccessPage('cases') && version" size="small" :icon="Tickets" @click="goVersionCases">
            查看版本用例
          </el-button>
        </div>
      </div>
    </template>

    <div v-loading="loading" class="workflow-body">
      <el-alert
        v-if="errorText"
        type="error"
        show-icon
        :closable="false"
        :title="errorText"
        style="margin-bottom: 16px"
      />

      <template v-if="workflow && version && summary">
        <div v-if="version.description || version.requirement_links.length || version.defect_links.length" class="version-intro">
          <p v-if="version.description" class="version-desc">{{ version.description }}</p>
          <div v-if="version.requirement_links.length || version.defect_links.length" class="links-strip">
            <span class="meta-label">版本双平台链接</span>
            <ExternalLinkPills
              :requirement-links="version.requirement_links"
              :defect-links="version.defect_links"
              copyable
            />
          </div>
        </div>

        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-label">子需求总数</div>
            <div class="kpi-value font-mono">{{ summary.requirement_count }}</div>
            <div class="kpi-sub">新功能 {{ summary.feature_count }} · 问题修复 {{ summary.bugfix_count }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">需求用例覆盖率</div>
            <div class="kpi-value font-mono" :class="{ good: coveragePercent >= 80 }">{{ coveragePercent }}%</div>
            <div class="kpi-sub">{{ summary.covered_requirement_count }} / {{ summary.requirement_count }} 已沉淀用例</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">生成任务数</div>
            <div class="kpi-value font-mono">{{ summary.task_count }}</div>
            <div class="kpi-sub">进行中 {{ summary.running_task_count }} · 已终版 {{ summary.finalized_task_count }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">有效用例总数</div>
            <div class="kpi-value font-mono">{{ summary.active_case_count }}</div>
            <div class="kpi-sub">P0 {{ summary.p0_case_count }} / P1 {{ summary.p1_case_count }} / P2 {{ summary.p2_case_count }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">平台产物总数</div>
            <div class="kpi-value font-mono">{{ summary.platform_artifact_count }}</div>
            <div class="kpi-sub">渲染批次 {{ summary.platform_render_count }}</div>
          </div>
        </div>

        <el-tabs v-model="activeTab" class="workflow-tabs">
          <el-tab-pane :label="`子需求进展矩阵 (${workflow.requirements.length})`" name="requirements">
            <el-table
              :data="workflow.requirements"
              stripe
              size="small"
              empty-text="该版本暂未关联子需求，可点击上方「新建子需求」或「关联已有需求」"
            >
              <el-table-column label="需求" min-width="210" show-overflow-tooltip>
                <template #default="{ row }">
                  <div class="req-cell">
                    <span class="req-id font-mono">#{{ row.id }}</span>
                    <span class="req-title-text">{{ row.title }}</span>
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
              <el-table-column label="类型" width="90">
                <template #default="{ row }">
                  <el-tag :type="requirementTypeTagType(row.requirement_type)" size="small" effect="light">
                    {{ requirementTypeLabel(row.requirement_type) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="双平台链接" min-width="170">
                <template #default="{ row }">
                  <ExternalLinkPills
                    :requirement-links="row.requirement_links"
                    :defect-links="row.defect_links"
                    compact
                    :max-visible="2"
                  />
                </template>
              </el-table-column>
              <el-table-column label="最新任务 / 评分" width="150">
                <template #default="{ row }">
                  <template v-if="row.workflow_summary?.latest_task_status">
                    <el-tag :type="taskStatusTagType(row.workflow_summary.latest_task_status)" size="small" effect="light">
                      {{ taskStatusLabel(row.workflow_summary.latest_task_status) }}
                    </el-tag>
                    <span
                      v-if="row.workflow_summary.latest_review_score != null"
                      class="score-inline"
                      :class="{ good: row.workflow_summary.latest_review_score >= 80 }"
                    >
                      {{ row.workflow_summary.latest_review_score }}分
                    </span>
                  </template>
                  <span v-else class="meta-muted">未开始</span>
                </template>
              </el-table-column>
              <el-table-column label="有效用例" width="85">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.workflow_summary?.active_case_count ?? 0 }}</span>
                </template>
              </el-table-column>
              <el-table-column label="平台产物" width="85">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.workflow_summary?.platform_artifact_count ?? 0 }}</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="230" fixed="right">
                <template #default="{ row }">
                  <el-button v-if="auth.canAccessPage('requirements')" link type="primary" size="small" @click.stop="emit('open-requirement', row.id)">
                    流程进展
                  </el-button>
                  <el-button v-if="auth.canAccessPage('tasks') && auth.canAccessPage('requirements')"
                    link
                    type="primary"
                    size="small"
                    :disabled="row.status === 'archived'"
                    :title="row.status === 'archived' ? '已归档需求请先恢复后再生成用例' : ''"
                    @click.stop="goGenerate(row.id)"
                  >
                    去生成用例
                  </el-button>
                  <el-button v-if="auth.canAccessPage('requirements')" link size="small" @click.stop="emit('edit-requirement', row)">
                    编辑
                  </el-button>
                  <el-button
                    link
                    type="danger"
                    size="small"
                    :loading="unbindingId === row.id"
                    @click.stop="handleUnbind(row)"
                  >
                    解绑
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`版本生成任务 (${workflow.tasks.length})`" name="tasks">
            <el-table
              :data="workflow.tasks"
              stripe
              size="small"
              empty-text="该版本下暂无生成任务"
              class="clickable-table"
              @row-click="(row: { id: number }) => goTask(row.id)"
            >
              <el-table-column prop="id" label="任务 ID" width="85">
                <template #default="{ row }">
                  <span class="font-mono">#{{ row.id }}</span>
                </template>
              </el-table-column>
              <el-table-column label="所属需求" min-width="200" show-overflow-tooltip>
                <template #default="{ row }">
                  #{{ row.requirement_id }} · {{ reqTitle(row.requirement_id) }}
                </template>
              </el-table-column>
              <el-table-column label="状态" width="120">
                <template #default="{ row }">
                  <el-tag :type="taskStatusTagType(row.status)" size="small" effect="light">
                    {{ taskStatusLabel(row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="草稿" width="80">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.latest_draft_version != null ? `v${row.latest_draft_version}` : '-' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="评审分" width="90">
                <template #default="{ row }">
                  <span
                    v-if="row.latest_review_score != null"
                    :class="{ good: row.latest_review_score >= 80 }"
                  >
                    {{ row.latest_review_score }}
                  </span>
                  <span v-else class="meta-muted">-</span>
                </template>
              </el-table-column>
              <el-table-column label="更新时间" width="160">
                <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="75" fixed="right">
                <template #default="{ row }">
                  <el-button v-if="auth.canAccessPage('tasks')" link type="primary" size="small" @click.stop="goTask(row.id)">详情</el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`版本用例产物 (${workflow.cases.length})`" name="cases">
            <el-table
              :data="workflow.cases"
              stripe
              size="small"
              empty-text="该版本下暂无入库测试用例"
            >
              <el-table-column label="所属需求" min-width="180" show-overflow-tooltip>
                <template #default="{ row }">
                  #{{ row.requirement_id }} · {{ reqTitle(row.requirement_id) }}
                </template>
              </el-table-column>
              <el-table-column prop="case_key" label="编号" width="120">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.case_key }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="title" label="用例标题" min-width="200" show-overflow-tooltip />
              <el-table-column label="优先级" width="80">
                <template #default="{ row }">
                  <el-tag :type="priorityTagType(row.priority)" size="small" effect="light">
                    {{ row.priority }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="85">
                <template #default="{ row }">
                  <el-tag :type="caseStatusTagType(row.status)" size="small" effect="plain">
                    {{ caseStatusLabel(row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="来源" width="115">
                <template #default="{ row }">
                  <el-tag size="small" effect="plain" :type="row.source_type === 'pipeline' ? 'primary' : 'info'">
                    {{ row.source_type === 'pipeline' ? '流水线' : 'Agent / 手工' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="更新时间" width="160">
                <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`版本平台产物 (${workflow.platform_artifacts.length})`" name="platform">
            <div class="tab-toolbar">
              <span class="meta-muted">
                渲染批次 {{ workflow.platform_renders.length }} 次 · 产物文件 {{ workflow.platform_artifacts.length }} 份（全员只读可见）
              </span>
              <div v-if="auth.isAdmin" class="tab-toolbar-actions">
                <el-button size="small" @click="goPlatform('/platform-case-generate')">生成平台用例</el-button>
                <el-button size="small" type="primary" plain @click="goPlatform('/platform-cases')">平台用例管理</el-button>
              </div>
            </div>

            <div class="sub-section-title">平台渲染记录</div>
            <el-table
              :data="workflow.platform_renders"
              stripe
              size="small"
              empty-text="该版本暂无关联平台渲染记录"
              style="margin-bottom: 16px"
            >
              <el-table-column prop="id" label="批次" width="80">
                <template #default="{ row }">
                  <span class="font-mono">#{{ row.id }}</span>
                </template>
              </el-table-column>
              <el-table-column label="平台 / 示例类型" min-width="180">
                <template #default="{ row }">
                  <span>{{ row.platform_name || `平台 #${row.platform_id}` }}</span>
                  <span class="meta-muted"> / {{ row.variant_name || `示例 #${row.variant_id}` }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="status" label="状态" width="110">
                <template #default="{ row }">
                  <el-tag size="small" :type="row.status === 'succeeded' || row.status === 'completed' ? 'success' : 'info'">
                    {{ row.status }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="命中用例" width="95">
                <template #default="{ row }">{{ row.matched_case_ids.length }} 条</template>
              </el-table-column>
              <el-table-column prop="artifact_count" label="产物数" width="80" />
              <el-table-column label="更新时间" width="160">
                <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
              </el-table-column>
            </el-table>

            <div class="sub-section-title">平台产物文件</div>
            <el-table
              :data="workflow.platform_artifacts"
              stripe
              size="small"
              empty-text="该版本暂无平台产物文件"
            >
              <el-table-column prop="id" label="ID" width="75">
                <template #default="{ row }">
                  <span class="font-mono">#{{ row.id }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="run_id" label="批次" width="80">
                <template #default="{ row }">
                  <span class="font-mono">#{{ row.run_id }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="filename" label="文件名" min-width="200" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="font-mono">{{ row.filename }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="kind" label="类型" width="110" />
              <el-table-column prop="media_type" label="格式" min-width="130" show-overflow-tooltip />
              <el-table-column label="创建时间" width="160">
                <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
              </el-table-column>
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </template>
    </div>
  </el-drawer>
</template>

<style scoped>
.drawer-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
}

.drawer-head-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.version-name {
  font-size: 18px;
  font-weight: 700;
  color: var(--cg-text);
}

.target-date {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.drawer-head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.workflow-body {
  min-height: 260px;
}

.version-intro {
  padding: 12px 14px;
  border-radius: var(--cg-radius);
  background: var(--cg-surface-muted);
  border: 1px solid var(--cg-border);
  margin-bottom: 16px;
}

.version-desc {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--cg-text-secondary);
  white-space: pre-wrap;
}

.version-desc:last-child {
  margin-bottom: 0;
}

.links-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.meta-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--cg-text-muted);
}

.meta-muted {
  color: var(--cg-text-muted);
  font-size: 12.5px;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 18px;
}

.kpi-card {
  padding: 12px 14px;
  border-radius: var(--cg-radius);
  border: 1px solid var(--cg-border);
  background: var(--cg-surface);
}

.kpi-label {
  font-size: 12px;
  color: var(--cg-text-muted);
  font-weight: 500;
}

.kpi-value {
  margin-top: 6px;
  font-size: 22px;
  font-weight: 700;
  color: var(--cg-text);
  line-height: 1.2;
}

.kpi-sub {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--cg-text-muted);
}

.req-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.req-id {
  color: var(--cg-accent-brand-deep);
  font-weight: 600;
  font-size: 12px;
  flex-shrink: 0;
}

.req-title-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.score-inline {
  margin-left: 6px;
  font-size: 12px;
  font-family: var(--cg-font-mono);
}

.tab-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.tab-toolbar-actions {
  display: flex;
  gap: 8px;
}

.sub-section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--cg-text);
  margin-bottom: 8px;
}

.clickable-table :deep(.el-table__row) {
  cursor: pointer;
}

.font-mono {
  font-family: var(--cg-font-mono);
}

@media (max-width: 960px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
