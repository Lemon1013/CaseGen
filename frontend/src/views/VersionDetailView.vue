<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, Download, Plus, Refresh } from '@element-plus/icons-vue'
import { apiBlob } from '../api/client'
import {
  createRequirementFromUnclaimed,
  getDocumentMarkdown,
  getVersionMonitorOverview,
  ignoreUnclaimedChange,
  listMonitorDeliveries,
  resynthesizeSnapshot,
  switchDeliveryBase,
  updateSnapshotSections,
  type MonitorChangeUnitItem,
  type MonitorDeliveryItem,
  type MonitorSectionItem,
  type MonitorSnapshotItem,
  type VersionMonitorOverview,
} from '../api/reqMonitor'
import {
  getVersionWorkflow,
  versionCasesExportUrl,
  type VersionWorkflow,
} from '../api/versions'
import {
  getDeliveryImChat,
  triggerDeliveryImNotify,
  type MonitorImChatItem,
} from '../api/im'
import { useAuthStore } from '../authStore'
import DocDiffViewer from '../components/delivery/DocDiffViewer.vue'
import ExternalLinkPills from '../components/delivery/ExternalLinkPills.vue'
import RequirementWorkflowDrawer from '../components/delivery/RequirementWorkflowDrawer.vue'
import {
  caseStatusLabel,
  caseStatusTagType,
  changeClassLabel,
  changeClassTagType,
  priorityTagType,
  requirementTypeLabel,
  requirementTypeTagType,
  taskStatusLabel,
  taskStatusTagType,
  versionStatusLabel,
  versionStatusTagType,
} from '../utils/caseDictionaries'
import { formatDateTime as formatTime } from '../utils/datetime'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const loading = ref(false)
const exporting = ref(false)
const activeTab = ref('overview')
const versionWorkflow = ref<VersionWorkflow | null>(null)
const overview = ref<VersionMonitorOverview | null>(null)
const allDeliveries = ref<MonitorDeliveryItem[]>([])
const imChat = ref<MonitorImChatItem | null>(null)
const sendingImNotify = ref(false)

// Filters inside Requirement Changes tab
const changeFilter = ref('')
const onlyAiPending = ref(false)
const reqKeyword = ref('')

// Target doc/section deep-link
const targetDocId = ref<number | null>(null)
const targetSectionLineage = ref<string | null>(null)

// Evidence & Manual Section Link Correction Dialog
const evidenceDialogVisible = ref(false)
const activeSnapshot = ref<MonitorSnapshotItem | null>(null)
const allSections = ref<MonitorSectionItem[]>([])
const selectedSectionIds = ref<number[]>([])
const savingSections = ref(false)

// Unclaimed -> Create Requirement Dialog
const unclaimedDialogVisible = ref(false)
const activeUnclaimedUnit = ref<MonitorChangeUnitItem | null>(null)
const unclaimedForm = reactive({
  title: '',
  requirement_type: 'feature' as 'feature' | 'bugfix',
  external_key: '',
})
const creatingFromUnclaimed = ref(false)

// Requirement workflow drawer
const reqDrawerVisible = ref(false)
const activeReqId = ref<number | null>(null)

const versionId = computed(() => Number(route.params.id))

function baseProjectQuery(): Record<string, string> {
  const query: Record<string, string> = {}
  const pid = Array.isArray(route.query.project_id) ? route.query.project_id[0] : route.query.project_id
  if (pid) query.project_id = String(pid)
  return query
}

const version = computed(() => versionWorkflow.value?.version ?? null)
const delivery = computed(() => overview.value?.delivery ?? null)
const snapshots = computed(() => overview.value?.snapshots ?? [])

const filteredRequirements = computed(() => {
  const rows = versionWorkflow.value?.requirements ?? []
  const kw = reqKeyword.value.trim().toLowerCase()
  return rows.filter((r) => {
    if (changeFilter.value && r.change_class !== changeFilter.value) return false
    if (onlyAiPending.value && !r.focus_tags.includes('AI待确认') && (r.confidence ?? 1) >= 0.6) {
      return false
    }
    if (kw) {
      const hay = `${r.title} ${r.external_key || ''} ${r.description}`.toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
})

const snapshotByReqId = computed(() => {
  const map = new Map<number, MonitorSnapshotItem>()
  for (const s of snapshots.value) {
    if (s.platform_req_id) map.set(s.platform_req_id, s)
  }
  return map
})

const doneDeliveries = computed(() =>
  allDeliveries.value.filter(
    (d) => d.status === 'DONE' && d.id !== delivery.value?.id,
  ),
)

async function loadAll() {
  if (!Number.isInteger(versionId.value) || versionId.value <= 0) return
  loading.value = true
  try {
    const [wf, ov, dels] = await Promise.all([
      getVersionWorkflow(versionId.value),
      auth.canAccessPage('req-monitor') ? getVersionMonitorOverview(versionId.value).catch(() => null) : null,
      auth.canAccessPage('req-monitor') ? listMonitorDeliveries().catch(() => []) : [],
    ])
    versionWorkflow.value = wf
    overview.value = ov
    allDeliveries.value = dels
    if (ov?.delivery?.id) {
      imChat.value = await getDeliveryImChat(ov.delivery.id).catch(() => null)
    } else {
      imChat.value = null
    }
  } catch (e) {
    ElMessage.error((e as Error).message || '加载版本详情失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [route.params.id, route.query.tab, route.query.doc, route.query.section] as const,
  () => {
    const qTab = typeof route.query.tab === 'string' ? route.query.tab : ''
    if (['overview', 'requirements', 'docs', 'diff', 'unclaimed', 'downstream'].includes(qTab)) {
      activeTab.value = qTab
    }
    const qDoc = Number(route.query.doc)
    targetDocId.value = Number.isInteger(qDoc) && qDoc > 0 ? qDoc : null
    targetSectionLineage.value = typeof route.query.section === 'string' ? route.query.section : null
  },
  { immediate: true },
)

onMounted(() => {
  void loadAll()
})

async function handleBaseChange(newBaseId: number | null) {
  if (!delivery.value) return
  try {
    await switchDeliveryBase(delivery.value.id, newBaseId || null, true, true)
    ElMessage.success('已切换对比基线并重新计算版本差异')
    await loadAll()
  } catch (e) {
    ElMessage.error((e as Error).message || '切换基线失败')
  }
}

async function handleResynthesize(snap: MonitorSnapshotItem) {
  if (!delivery.value) return
  try {
    await resynthesizeSnapshot(delivery.value.id, snap.id, true)
    ElMessage.success('需求重新匹配与汇总完成')
    await loadAll()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function openEvidenceDialog(reqId: number) {
  const snap = snapshotByReqId.value.get(reqId)
  if (!snap || !delivery.value) {
    ElMessage.info('该需求为手工创建，暂无监控证据链')
    return
  }
  activeSnapshot.value = snap
  selectedSectionIds.value = [...snap.linked_section_ids]
  evidenceDialogVisible.value = true

  // Load sections from non-manifest documents for manual correction
  const docs = (overview.value?.documents ?? []).filter((d) => d.doc_type !== 'MANIFEST')
  const loaded: MonitorSectionItem[] = []
  for (const doc of docs) {
    try {
      const md = await getDocumentMarkdown(delivery.value.id, doc.id)
      loaded.push(...md.sections)
    } catch {
      // ignore individual doc load errors
    }
  }
  allSections.value = loaded
}

async function saveManualSections() {
  if (!delivery.value || !activeSnapshot.value) return
  savingSections.value = true
  try {
    await updateSnapshotSections(delivery.value.id, activeSnapshot.value.id, selectedSectionIds.value)
    ElMessage.success('人工章节关联已写回需求基线')
    evidenceDialogVisible.value = false
    await loadAll()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    savingSections.value = false
  }
}

function openUnclaimedCreate(unit: MonitorChangeUnitItem) {
  activeUnclaimedUnit.value = unit
  unclaimedForm.title = unit.heading_path.split('>').pop()?.trim() || unit.heading_path
  unclaimedForm.requirement_type = 'feature'
  unclaimedForm.external_key = ''
  unclaimedDialogVisible.value = true
}

async function submitUnclaimedCreate() {
  if (!delivery.value || !activeUnclaimedUnit.value) return
  if (!unclaimedForm.title.trim()) {
    ElMessage.warning('请填写需求标题')
    return
  }
  creatingFromUnclaimed.value = true
  try {
    await createRequirementFromUnclaimed(delivery.value.id, activeUnclaimedUnit.value.id, {
      title: unclaimedForm.title.trim(),
      requirement_type: unclaimedForm.requirement_type,
      external_key: unclaimedForm.external_key.trim() || null,
    })
    ElMessage.success('已补充创建为版本需求')
    unclaimedDialogVisible.value = false
    await loadAll()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    creatingFromUnclaimed.value = false
  }
}

async function toggleIgnoreUnclaimed(unit: MonitorChangeUnitItem) {
  if (!delivery.value) return
  try {
    await ignoreUnclaimedChange(delivery.value.id, unit.id, !unit.ignored)
    await loadAll()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function exportVersionCases() {
  if (!version.value) return
  exporting.value = true
  try {
    const blob = await apiBlob(versionCasesExportUrl(version.value.id))
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `version-${version.value.name}-cases.md`
    link.click()
    URL.revokeObjectURL(url)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    exporting.value = false
  }
}

function goReqGenerate(reqId: number) {
  void router.push({
    path: '/tasks/new',
    query: { ...baseProjectQuery(), requirement_id: String(reqId) },
  })
}

function openReqWorkflow(reqId: number) {
  activeReqId.value = reqId
  reqDrawerVisible.value = true
}

function goDiffWithFilter(cls: string) {
  changeFilter.value = cls
  activeTab.value = 'requirements'
}

const imChatStatusLabel = computed(() => {
  if (!imChat.value) return ''
  if (imChat.value.status === 'failed' || imChat.value.last_error) return '群通知失败'
  if (imChat.value.notified_done_at) return '群聊已推送分析链接'
  if (imChat.value.chat_id) return '已建群等待分析完成'
  return '群聊初始化中'
})

const imChatStatusType = computed<'success' | 'warning' | 'danger' | 'info'>(() => {
  if (!imChat.value) return 'info'
  if (imChat.value.status === 'failed' || imChat.value.last_error) return 'danger'
  if (imChat.value.notified_done_at) return 'success'
  return 'warning'
})

async function handleResendImNotify() {
  if (!delivery.value?.id) return
  sendingImNotify.value = true
  try {
    const res = await triggerDeliveryImNotify(delivery.value.id, { stage: 'auto', force: true })
    imChat.value = res.chat ?? imChat.value
    if (res.ok) ElMessage.success(res.message)
    else ElMessage.warning(res.message)
  } catch (e) {
    ElMessage.error((e as Error).message || '发送群通知失败')
  } finally {
    sendingImNotify.value = false
  }
}
</script>

<template>
  <div v-loading="loading" class="page">
    <div class="page-header">
      <div>
        <div class="vd-head-row">
          <el-button
            size="small"
            :icon="ArrowLeft"
            @click="router.push({ path: '/versions', query: baseProjectQuery() })"
          >
            返回版本列表
          </el-button>
          <h1 class="page-title font-mono">{{ version?.name || `版本 #${versionId}` }}</h1>
          <el-tag v-if="version" :type="versionStatusTagType(version.status)" size="small">
            {{ versionStatusLabel(version.status) }}
          </el-tag>
          <el-tag v-if="version?.source && version.source !== 'manual'" size="small" effect="plain">
            {{ version.source === 'artifactory' ? 'Artifactory 监控' : '交付包上传' }}
          </el-tag>
          <el-tooltip
            v-if="imChat"
            :content="imChat.last_error || `${imChat.chat_name || imChat.chat_id}（已邀 ${imChat.invited_members.length} 人）`"
            placement="top"
          >
            <el-tag :type="imChatStatusType" size="small" effect="light">
              IM · {{ imChatStatusLabel }}
            </el-tag>
          </el-tooltip>
        </div>
        <p class="page-subtitle">{{ version?.description || '版本交付与需求变更全景视图' }}</p>
      </div>
      <div class="page-actions">
        <template v-if="delivery">
          <span class="base-label">对比基线：</span>
          <el-select
            :model-value="delivery.base_delivery_id"
            clearable
            placeholder="首个基线（全文模式）"
            style="width: 170px"
            @change="handleBaseChange"
          >
            <el-option
              v-for="item in doneDeliveries"
              :key="item.id"
              :label="item.version"
              :value="item.id"
            />
          </el-select>
        </template>
        <el-button
          v-if="delivery"
          :loading="sendingImNotify"
          @click="handleResendImNotify"
        >
          {{ imChat ? '补发群通知' : '拉群并通知' }}
        </el-button>
        <el-button :icon="Download" :loading="exporting" @click="exportVersionCases">
          导出版本用例
        </el-button>
        <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      </div>
    </div>

    <div v-if="version && (version.requirement_links.length || version.defect_links.length)" class="vd-links">
      <ExternalLinkPills
        :requirement-links="version.requirement_links"
        :defect-links="version.defect_links"
        copyable
      />
    </div>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="1. 版本概览与变更统计" name="overview">
        <div v-if="delivery" class="stats-grid">
          <el-card shadow="never" class="stat-card" @click="goDiffWithFilter('first_import')">
            <div class="stat-label">首次接入</div>
            <div class="stat-val font-mono">{{ delivery.summary_counts?.first_import ?? 0 }}</div>
          </el-card>
          <el-card shadow="never" class="stat-card" @click="goDiffWithFilter('added')">
            <div class="stat-label">新增需求</div>
            <div class="stat-val font-mono">{{ delivery.summary_counts?.added ?? 0 }}</div>
          </el-card>
          <el-card shadow="never" class="stat-card" @click="goDiffWithFilter('modified')">
            <div class="stat-label">变更需求</div>
            <div class="stat-val font-mono">{{ delivery.summary_counts?.modified ?? 0 }}</div>
          </el-card>
          <el-card shadow="never" class="stat-card" @click="goDiffWithFilter('continued')">
            <div class="stat-label">延续 / 文档变动</div>
            <div class="stat-val font-mono">
              {{ delivery.summary_counts?.continued ?? 0 }} / {{ delivery.summary_counts?.continued_doc_changed ?? 0 }}
            </div>
          </el-card>
          <el-card shadow="never" class="stat-card" @click="activeTab = 'unclaimed'">
            <div class="stat-label">移除 / 未关联变更</div>
            <div class="stat-val font-mono">
              {{ delivery.summary_counts?.removed ?? 0 }} / {{ delivery.summary_counts?.unclaimed ?? 0 }}
            </div>
          </el-card>
        </div>

        <el-card shadow="never" style="margin-bottom: 14px">
          <template #header>交付物清单与修订一致性校验</template>
          <el-table :data="overview?.documents ?? []" stripe size="small" empty-text="当前版本未绑定监控交付包，可直接在下方页签管理子需求或前往「需求监控」上传交付包">
            <el-table-column prop="doc_identity" label="文档路径" min-width="220" />
            <el-table-column prop="doc_type" label="分类" width="120" />
            <el-table-column prop="diff_status" label="变化" width="100" />
            <el-table-column prop="section_count" label="章节数" width="85" />
            <el-table-column label="新增修订记录" width="110">
              <template #default="{ row }">{{ row.added_revisions.length }} 条</template>
            </el-table-column>
            <el-table-column label="校验告警" min-width="220">
              <template #default="{ row }">
                <span v-if="row.audit_warnings.length" class="warn-text">{{ row.audit_warnings.join('；') }}</span>
                <span v-else class="meta-muted">正常</span>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card v-if="delivery?.parse_logs?.length" shadow="never">
          <template #header>流水线解析与执行日志</template>
          <ul class="log-list font-mono">
            <li v-for="(lg, idx) in delivery.parse_logs" :key="idx">{{ lg }}</li>
          </ul>
        </el-card>
      </el-tab-pane>

      <el-tab-pane :label="`2. 需求变更列表 (${filteredRequirements.length})`" name="requirements">
        <div class="tab-toolbar">
          <el-select v-model="changeFilter" clearable placeholder="变更分类" style="width: 150px">
            <el-option label="首次接入" value="first_import" />
            <el-option label="新增" value="added" />
            <el-option label="变更" value="modified" />
            <el-option label="延续" value="continued" />
            <el-option label="延续(文档有改动)" value="continued_doc_changed" />
            <el-option label="移除" value="removed" />
          </el-select>
          <el-checkbox v-model="onlyAiPending">仅看 AI待确认</el-checkbox>
          <el-input v-model="reqKeyword" clearable placeholder="搜索单号 / 标题" style="width: 220px" />
        </div>

        <el-table :data="filteredRequirements" stripe size="small" empty-text="暂无匹配需求">
          <el-table-column label="单号" width="120">
            <template #default="{ row }">
              <span class="font-mono">{{ row.external_key || `#${row.id}` }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="title" label="需求标题" min-width="210" show-overflow-tooltip />
          <el-table-column label="类型 / 标签" min-width="170">
            <template #default="{ row }">
              <el-tag size="small" :type="requirementTypeTagType(row.requirement_type)">
                {{ requirementTypeLabel(row.requirement_type) }}
              </el-tag>
              <el-tag
                v-for="tag in row.focus_tags"
                :key="tag"
                size="small"
                :type="tag === 'AI待确认' ? 'warning' : tag === '缺陷' ? 'danger' : 'info'"
                effect="plain"
                style="margin-left: 4px"
              >
                {{ tag }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="变更分类" width="135">
            <template #default="{ row }">
              <el-tag v-if="row.change_class" size="small" :type="changeClassTagType(row.change_class)">
                {{ changeClassLabel(row.change_class) }}
              </el-tag>
              <span v-else class="meta-muted">-</span>
            </template>
          </el-table-column>
          <el-table-column label="置信度" width="110">
            <template #default="{ row }">
              <span v-if="row.confidence != null" class="font-mono">
                {{ Math.round(row.confidence * 100) }}% ({{ row.evidence_mode || '-' }})
              </span>
              <span v-else class="meta-muted">-</span>
            </template>
          </el-table-column>
          <el-table-column label="下游任务 / 用例" width="120">
            <template #default="{ row }">
              <span class="font-mono">
                {{ row.workflow_summary?.task_count ?? 0 }} / {{ row.workflow_summary?.active_case_count ?? 0 }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="270" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" @click="openReqWorkflow(row.id)">流程详情</el-button>
              <el-button
                v-if="snapshotByReqId.has(row.id)"
                link
                type="primary"
                @click="openEvidenceDialog(row.id)"
              >
                证据与纠偏
              </el-button>
              <el-button
                v-if="snapshotByReqId.has(row.id)"
                link
                @click="handleResynthesize(snapshotByReqId.get(row.id)!)"
              >
                重新汇总
              </el-button>
              <el-button
                link
                type="primary"
                :disabled="row.status === 'archived'"
                v-if="auth.canAccessPage('tasks') && auth.canAccessPage('requirements')"
                @click="goReqGenerate(row.id)"
              >
                去生成用例
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="3. 交付物与文档预览" name="docs">
        <DocDiffViewer
          v-if="delivery"
          :delivery-id="delivery.id"
          mode="preview"
          :documents="overview?.documents ?? []"
          :target-doc-id="targetDocId"
          :target-section-lineage="targetSectionLineage"
        />
        <el-empty v-else description="当前版本尚未关联交付包文档" :image-size="64" />
      </el-tab-pane>

      <el-tab-pane label="4. 文档章节 Diff 对比" name="diff">
        <DocDiffViewer
          v-if="delivery"
          :delivery-id="delivery.id"
          mode="diff"
          :documents="overview?.documents ?? []"
          :target-doc-id="targetDocId"
          :target-section-lineage="targetSectionLineage"
        />
        <el-empty v-else description="当前版本尚未关联交付包文档" :image-size="64" />
      </el-tab-pane>

      <el-tab-pane :label="`5. 未关联变更 (${overview?.unclaimed_changes.length ?? 0})`" name="unclaimed">
        <el-table
          :data="overview?.unclaimed_changes ?? []"
          stripe
          size="small"
          empty-text="暂无未被 Jira 认领的实质性文档变更"
        >
          <el-table-column prop="doc_identity" label="文档" min-width="160" />
          <el-table-column prop="heading_path" label="变更章节" min-width="220" />
          <el-table-column prop="change_type" label="变更类型" width="100" />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.ignored ? 'info' : 'warning'">
                {{ row.ignored ? '已忽略' : '待排查' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="240" fixed="right">
            <template #default="{ row }">
              <el-button
                link
                type="primary"
                @click="targetDocId = row.document_id ?? null; targetSectionLineage = row.section_lineage_id; activeTab = 'diff'"
              >
                查看 Diff
              </el-button>
              <el-button link type="primary" :icon="Plus" @click="openUnclaimedCreate(row)">
                补建需求
              </el-button>
              <el-button link @click="toggleIgnoreUnclaimed(row)">
                {{ row.ignored ? '恢复' : '忽略' }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="6. 下游流程与产物" name="downstream">
        <el-row :gutter="14">
          <el-col :span="12">
            <el-card shadow="never">
              <template #header>关联生成任务 ({{ versionWorkflow?.tasks.length ?? 0 }})</template>
              <el-table :data="versionWorkflow?.tasks ?? []" stripe size="small" empty-text="暂无生成任务">
                <el-table-column label="任务" width="80">
                  <template #default="{ row }">
                    <router-link :to="{ path: `/tasks/${row.id}`, query: baseProjectQuery() }" class="font-mono">
                      #{{ row.id }}
                    </router-link>
                  </template>
                </el-table-column>
                <el-table-column label="状态" width="130">
                  <template #default="{ row }">
                    <el-tag size="small" :type="taskStatusTagType(row.status)">{{ taskStatusLabel(row.status) }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="评审分" width="90">
                  <template #default="{ row }">{{ row.latest_review_score ?? '-' }}</template>
                </el-table-column>
                <el-table-column label="更新时间" width="160">
                  <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
                </el-table-column>
              </el-table>
            </el-card>
          </el-col>
          <el-col :span="12">
            <el-card shadow="never">
              <template #header>
                <div style="display: flex; justify-content: space-between; align-items: center">
                  <span>平台渲染产物 ({{ versionWorkflow?.platform_artifacts.length ?? 0 }})</span>
                  <el-button
                    v-if="auth.isAdmin"
                    link
                    type="primary"
                    size="small"
                    @click="router.push({ path: '/platform-cases', query: baseProjectQuery() })"
                  >
                    平台用例管理
                  </el-button>
                </div>
              </template>
              <el-table :data="versionWorkflow?.platform_artifacts ?? []" stripe size="small" empty-text="暂无平台产物">
                <el-table-column prop="filename" label="产物文件" min-width="180">
                  <template #default="{ row }"><span class="font-mono">{{ row.filename }}</span></template>
                </el-table-column>
                <el-table-column prop="kind" label="类型" width="100" />
                <el-table-column prop="media_type" label="格式" width="120" />
              </el-table>
            </el-card>
          </el-col>
        </el-row>

        <el-card shadow="never" style="margin-top: 14px">
          <template #header>入库用例 ({{ versionWorkflow?.cases.length ?? 0 }})</template>
          <el-table :data="versionWorkflow?.cases ?? []" stripe size="small" empty-text="暂无入库用例">
            <el-table-column prop="case_key" label="编号" width="120">
              <template #default="{ row }"><span class="font-mono">{{ row.case_key }}</span></template>
            </el-table-column>
            <el-table-column prop="title" label="标题" min-width="220" show-overflow-tooltip />
            <el-table-column label="优先级" width="80">
              <template #default="{ row }">
                <el-tag size="small" :type="priorityTagType(row.priority)">{{ row.priority }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="85">
              <template #default="{ row }">
                <el-tag size="small" :type="caseStatusTagType(row.status)">{{ caseStatusLabel(row.status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="更新时间" width="160">
              <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="evidenceDialogVisible" title="需求证据链与人工章节纠偏" width="680px" destroy-on-close>
      <template v-if="activeSnapshot">
        <p class="meta-muted" style="margin-bottom: 10px">
          调整关联章节并保存后，将把最新章节谱系写回项目需求基线（RequirementBaseline），提升后续版本自动对比准确率。
        </p>
        <el-form label-position="top">
          <el-form-item label="关联文档章节（可多选）">
            <el-select v-model="selectedSectionIds" multiple filterable style="width: 100%" placeholder="选择匹配的章节">
              <el-option
                v-for="sec in allSections"
                :key="sec.id"
                :label="`${sec.heading_path} (${sec.section_lineage_id})`"
                :value="sec.id"
              />
            </el-select>
          </el-form-item>
        </el-form>
      </template>
      <template #footer>
        <el-button @click="evidenceDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingSections" @click="saveManualSections">保存并写回基线</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="unclaimedDialogVisible" title="从末关联变更补建需求" width="520px" destroy-on-close>
      <el-form label-position="top">
        <el-form-item label="需求标题" required>
          <el-input v-model="unclaimedForm.title" maxlength="200" />
        </el-form-item>
        <el-form-item label="需求类型">
          <el-radio-group v-model="unclaimedForm.requirement_type">
            <el-radio-button value="feature">新功能</el-radio-button>
            <el-radio-button value="bugfix">问题修复</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="关联 Jira 单号（可选）">
          <el-input v-model="unclaimedForm.external_key" placeholder="如 PRJ-456" class="font-mono" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="unclaimedDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="creatingFromUnclaimed" @click="submitUnclaimedCreate">创建需求</el-button>
      </template>
    </el-dialog>

    <RequirementWorkflowDrawer v-model="reqDrawerVisible" :requirement-id="activeReqId" />
  </div>
</template>

<style scoped>
.vd-head-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.vd-links {
  margin-bottom: 12px;
}

.base-label {
  font-size: 13px;
  color: var(--cg-text-muted);
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.stat-card {
  cursor: pointer;
}

.stat-label {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.stat-val {
  font-size: 22px;
  font-weight: 700;
  margin-top: 4px;
}

.tab-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.warn-text {
  color: var(--cg-warning);
  font-size: 12px;
}

.meta-muted {
  color: var(--cg-text-muted);
  font-size: 12px;
}

.log-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.6;
}
</style>
