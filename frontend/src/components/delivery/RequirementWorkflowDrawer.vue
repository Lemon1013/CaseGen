<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Download, Edit, Promotion, Refresh, Tickets } from '@element-plus/icons-vue'
import { apiBlob } from '../../api/client'
import { casesExportUrl } from '../../api/cases'
import {
  getRequirementTimeline,
  getRequirementWorkflow,
  updateRequirement,
  type RequirementItem,
  type RequirementSourceBlocks,
  type RequirementTimeline,
  type RequirementWorkflow,
} from '../../api/requirements'
import { resynthesizeSnapshot } from '../../api/reqMonitor'
import { useAuthStore } from '../../authStore'
import {
  caseStatusLabel,
  caseStatusTagType,
  changeClassLabel,
  changeClassTagType,
  priorityTagType,
  requirementStatusLabel,
  requirementStatusTagType,
  requirementTypeLabel,
  requirementTypeTagType,
  taskStatusLabel,
  taskStatusTagType,
  workflowStageLabel,
} from '../../utils/caseDictionaries'
import { formatDateTime as formatTime } from '../../utils/datetime'
import ExternalLinkPills from './ExternalLinkPills.vue'

const props = defineProps<{
  modelValue: boolean
  requirementId: number | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  edit: [item: RequirementItem]
}>()

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const loading = ref(false)
const exporting = ref(false)
const savingSupplement = ref(false)
const resynthesizing = ref(false)
const activeTab = ref('tasks')
const activeSourcePanels = ref<string[]>([])
const supplementDraft = ref('')
const workflow = ref<RequirementWorkflow | null>(null)
const timeline = ref<RequirementTimeline | null>(null)
const errorText = ref('')
let loadSeq = 0

function baseProjectQuery(): Record<string, string> {
  const query: Record<string, string> = {}
  const pid = Array.isArray(route.query.project_id) ? route.query.project_id[0] : route.query.project_id
  if (pid) query.project_id = String(pid)
  return query
}

async function load() {
  if (!props.modelValue || !props.requirementId) return
  const seq = ++loadSeq
  loading.value = true
  errorText.value = ''
  try {
    const [data, tl] = await Promise.all([
      getRequirementWorkflow(props.requirementId),
      getRequirementTimeline(props.requirementId).catch(() => null),
    ])
    if (seq !== loadSeq) return
    workflow.value = data
    timeline.value = tl
    supplementDraft.value = data.requirement.source_blocks?.user_supplement || ''
  } catch (e) {
    if (seq !== loadSeq) return
    workflow.value = null
    timeline.value = null
    errorText.value = (e as Error).message || '加载需求全流程失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

watch(
  () => [props.modelValue, props.requirementId] as const,
  ([visible, reqId]) => {
    if (visible && reqId) {
      activeTab.value = 'tasks'
      void load()
    } else if (!visible) {
      workflow.value = null
      timeline.value = null
      errorText.value = ''
    }
  },
  { immediate: true },
)

const req = computed(() => workflow.value?.requirement ?? null)
const summary = computed(() => workflow.value?.summary ?? null)

const sourceBlocks = computed<RequirementSourceBlocks>(() => ({
  jira_content: req.value?.source_blocks?.jira_content ?? null,
  diff_items: req.value?.source_blocks?.diff_items ?? [],
  kb_items: req.value?.source_blocks?.kb_items ?? [],
  user_supplement: req.value?.source_blocks?.user_supplement ?? '',
  user_supplement_updated_at: req.value?.source_blocks?.user_supplement_updated_at ?? null,
  summary_stale: Boolean(req.value?.source_blocks?.summary_stale),
}))

const acceptanceCriteria = computed<string[]>(() => {
  const raw = req.value?.extra?.acceptance_criteria
  return Array.isArray(raw) ? raw.map((x) => String(x)).filter(Boolean) : []
})

const testFocusList = computed<string[]>(() => {
  const raw = req.value?.extra?.test_focus
  return Array.isArray(raw) ? raw.map((x) => String(x)).filter(Boolean) : []
})

const monitorLinkIds = computed<{ deliveryId: number; snapshotId: number } | null>(() => {
  const extra = req.value?.extra
  if (!extra) return null
  const did = Number(extra.delivery_id || 0)
  const sid = Number(extra.snapshot_id || 0)
  return did > 0 && sid > 0 ? { deliveryId: did, snapshotId: sid } : null
})

const supplementDirty = computed(
  () => supplementDraft.value.trim() !== (sourceBlocks.value.user_supplement || '').trim(),
)

async function handleSaveSupplement() {
  if (!req.value) return
  savingSupplement.value = true
  try {
    const updated = await updateRequirement(req.value.id, {
      user_supplement: supplementDraft.value.trim(),
    })
    if (workflow.value) {
      workflow.value = { ...workflow.value, requirement: updated }
    }
    supplementDraft.value = updated.source_blocks?.user_supplement || ''
    ElMessage.success('已保存用户补充内容（未锁定整体需求描述）')
  } catch (e) {
    ElMessage.error(`保存补充失败：${(e as Error).message}`)
  } finally {
    savingSupplement.value = false
  }
}

async function handleResynthesizeWithLlm() {
  if (!monitorLinkIds.value) return
  resynthesizing.value = true
  try {
    await resynthesizeSnapshot(
      monitorLinkIds.value.deliveryId,
      monitorLinkIds.value.snapshotId,
      true,
      true,
    )
    ElMessage.success('已基于四块来源内容完成重新汇总')
    await load()
  } catch (e) {
    ElMessage.error(`重新汇总失败：${(e as Error).message}`)
  } finally {
    resynthesizing.value = false
  }
}

const stageIndex = computed(() => {
  const s = summary.value
  if (!s) return 1
  if (s.platform_artifact_count > 0 || s.platform_render_count > 0) return 4
  if (s.active_case_count > 0) return 3
  if (s.task_count > 0) return 2
  return 1
})

function goGenerate() {
  if (!req.value || req.value.status === 'archived') return
  emit('update:modelValue', false)
  void router.push({
    path: '/tasks/new',
    query: { ...baseProjectQuery(), requirement_id: String(req.value.id) },
  })
}

function goCases() {
  if (!req.value) return
  emit('update:modelValue', false)
  void router.push({
    path: '/cases',
    query: { ...baseProjectQuery(), requirement_id: String(req.value.id) },
  })
}

function goVersion(versionId: number) {
  emit('update:modelValue', false)
  void router.push({
    path: `/versions/${versionId}`,
    query: baseProjectQuery(),
  })
}

function goCitation(docId?: number | null, sectionLineageId?: string | null) {
  if (!req.value?.version_id) return
  emit('update:modelValue', false)
  const query: Record<string, string> = {
    ...baseProjectQuery(),
    tab: 'diff',
  }
  if (docId) query.doc = String(docId)
  if (sectionLineageId) query.section = sectionLineageId
  void router.push({
    path: `/versions/${req.value.version_id}`,
    query,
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

async function handleExportCases() {
  if (!req.value) return
  exporting.value = true
  try {
    const blob = await apiBlob(casesExportUrl({ requirement_id: req.value.id }))
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `requirement-${req.value.id}-cases.md`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success('已导出需求用例 Markdown')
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
    size="min(960px, 86vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #header>
      <div class="drawer-head">
        <div class="drawer-head-title-row">
          <span class="req-id font-mono">#{{ req?.id ?? requirementId }}</span>
          <span class="drawer-title">{{ req?.title || '需求流程进展' }}</span>
          <el-tag
            v-if="req"
            :type="requirementTypeTagType(req.requirement_type)"
            size="small"
            effect="light"
          >
            {{ requirementTypeLabel(req.requirement_type) }}
          </el-tag>
          <el-tag
            v-if="req"
            :type="requirementStatusTagType(req.status)"
            size="small"
            effect="plain"
          >
            {{ requirementStatusLabel(req.status) }}
          </el-tag>
          <el-tag
            v-if="req?.external_key"
            size="small"
            effect="plain"
            class="font-mono"
          >
            {{ req.external_key }}
          </el-tag>
          <el-tag
            v-if="req?.change_class"
            :type="changeClassTagType(req.change_class)"
            size="small"
            effect="light"
          >
            {{ changeClassLabel(req.change_class) }}
          </el-tag>
          <el-tag
            v-if="req?.confidence != null"
            :type="req.confidence < 0.6 ? 'warning' : 'success'"
            size="small"
            effect="plain"
          >
            置信度 {{ Math.round(req.confidence * 100) }}%
          </el-tag>
          <el-tag
            v-if="req?.manual_edited_fields?.length"
            type="warning"
            size="small"
            effect="plain"
            :title="`已开启防覆盖保护字段：${req.manual_edited_fields.join(', ')}`"
          >
            人工保护 ({{ req.manual_edited_fields.length }})
          </el-tag>
          <el-tag
            v-if="summary"
            type="info"
            size="small"
            effect="plain"
          >
            {{ workflowStageLabel(summary.stage) }}
          </el-tag>
        </div>
        <div class="drawer-head-actions">
          <el-button size="small" :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
          <el-button v-if="req" size="small" :icon="Edit" @click="emit('edit', req)">编辑需求</el-button>
          <el-button v-if="auth.canAccessPage('cases') && req" size="small" :icon="Tickets" @click="goCases">查看用例库</el-button>
          <el-button
            v-if="auth.canAccessPage('tasks') && req"
            size="small"
            type="primary"
            :icon="Promotion"
            :disabled="req.status === 'archived'"
            :title="req.status === 'archived' ? '已归档需求请先恢复后再生成用例' : ''"
            @click="goGenerate"
          >
            去生成用例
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

      <template v-if="workflow && req && summary">
        <div class="meta-bar">
          <div class="meta-item">
            <span class="meta-label">所属版本</span>
            <button
              v-if="req.version_id"
              type="button"
              class="version-pill font-mono"
              :disabled="!auth.canAccessPage('versions')"
              @click="goVersion(req.version_id)"
            >
              {{ req.version_name || `版本 #${req.version_id}` }}
            </button>
            <span v-else class="meta-muted">未绑定版本</span>
          </div>
          <div class="meta-item">
            <span class="meta-label">更新时间</span>
            <span class="meta-val">{{ formatTime(req.updated_at) }}</span>
          </div>
          <div v-if="req.focus_tags.length" class="meta-item meta-item--tags">
            <span class="meta-label">关注标签</span>
            <div class="tag-list">
              <el-tag v-for="tag in req.focus_tags" :key="tag" size="small" effect="plain">
                {{ tag }}
              </el-tag>
            </div>
          </div>
        </div>

        <div v-if="req.requirement_links.length || req.defect_links.length" class="links-strip">
          <span class="meta-label">双平台链接</span>
          <ExternalLinkPills
            :requirement-links="req.requirement_links"
            :defect-links="req.defect_links"
            copyable
          />
        </div>

        <div class="step-rail step-rail--four">
          <div class="step-item" :class="{ active: stageIndex >= 1 }">
            <div class="step-index">01 // 需求就绪</div>
            <div class="step-label">{{ requirementTypeLabel(req.requirement_type) }}</div>
            <div class="step-desc">{{ req.version_name ? `版本 ${req.version_name}` : '未绑定版本' }}</div>
          </div>
          <div class="step-item" :class="{ active: stageIndex >= 2 }">
            <div class="step-index">02 // 生成任务与评审</div>
            <div class="step-label">{{ summary.task_count }} 个任务</div>
            <div class="step-desc">
              <template v-if="summary.latest_task_status">
                最新：{{ taskStatusLabel(summary.latest_task_status) }}
                <template v-if="summary.latest_review_score != null">
                  · {{ summary.latest_review_score }} 分
                </template>
              </template>
              <template v-else>尚未发起生成任务</template>
            </div>
          </div>
          <div class="step-item" :class="{ active: stageIndex >= 3 }">
            <div class="step-index">03 // 用例库沉淀</div>
            <div class="step-label">{{ summary.active_case_count }} 条有效用例</div>
            <div class="step-desc">
              {{ summary.archived_case_count ? `另有 ${summary.archived_case_count} 条已归档` : '可直接导出或进入平台渲染' }}
            </div>
          </div>
          <div class="step-item" :class="{ active: stageIndex >= 4 }">
            <div class="step-index">04 // 平台渲染产物</div>
            <div class="step-label">{{ summary.platform_artifact_count }} 份产物</div>
            <div class="step-desc">
              {{ summary.platform_render_count ? `关联 ${summary.platform_render_count} 次平台渲染` : '暂未生成平台产物' }}
            </div>
          </div>
        </div>

        <el-card shadow="never" class="desc-card">
          <template #header>
            <div class="desc-card-head">
              <div style="display: flex; align-items: center; gap: 8px">
                <span>整体需求汇总</span>
                <el-tag v-if="sourceBlocks.summary_stale" type="warning" size="small" effect="light">
                  来源已更新
                </el-tag>
              </div>
              <div style="display: flex; align-items: center; gap: 8px">
                <span v-if="req.source_filename" class="meta-muted">来源文件：{{ req.source_filename }}</span>
                <el-button
                  v-if="auth.canAccessPage('req-monitor') && monitorLinkIds"
                  size="small"
                  type="primary"
                  plain
                  :loading="resynthesizing"
                  @click="handleResynthesizeWithLlm"
                >
                  基于 4 块来源重新汇总
                </el-button>
              </div>
            </div>
          </template>
          <el-alert
            v-if="sourceBlocks.summary_stale && monitorLinkIds"
            type="warning"
            show-icon
            :closable="false"
            title="用户补充或上游来源已更新，可点击右上角「基于 4 块来源重新汇总」刷新整体描述。"
            style="margin-bottom: 10px"
          />
          <div class="desc-content">{{ req.description || '（无描述）' }}</div>

          <div v-if="acceptanceCriteria.length || testFocusList.length || req.gaps?.length" class="summary-insights">
            <div v-if="acceptanceCriteria.length" class="insight-box">
              <div class="insight-title">验收标准</div>
              <ul class="insight-list">
                <li v-for="(item, idx) in acceptanceCriteria" :key="idx">{{ item }}</li>
              </ul>
            </div>
            <div v-if="testFocusList.length" class="insight-box">
              <div class="insight-title">测试重点</div>
              <ul class="insight-list">
                <li v-for="(item, idx) in testFocusList" :key="idx">{{ item }}</li>
              </ul>
            </div>
            <div v-if="req.gaps?.length" class="insight-box insight-box--warn">
              <div class="insight-title">待确认缺口 ({{ req.gaps.length }})</div>
              <ul class="insight-list">
                <li v-for="(item, idx) in req.gaps" :key="idx">{{ item }}</li>
              </ul>
            </div>
          </div>

          <div v-if="req.citations?.length" style="margin-top: 10px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center">
            <span class="meta-muted">引用出处：</span>
            <el-button
              v-for="(cite, idx) in req.citations"
              :key="idx"
              size="small"
              type="primary"
              plain
              :disabled="!req.version_id || !auth.canAccessPage('versions')"
              @click="goCitation(cite.doc_id, cite.section_lineage_id)"
            >
              {{ cite.doc }} &gt; {{ cite.heading_path }}
              <template v-if="cite.pages?.length"> · P{{ cite.pages.join('-') }}</template>
            </el-button>
          </div>
        </el-card>

        <el-card shadow="never" class="source-blocks-card">
          <template #header>
            <div class="desc-card-head">
              <span>需求来源明细（4 块独立属性，按需展开查看）</span>
              <span class="meta-muted">系统刷新 1~3 块不会覆盖第 4 块人工补充</span>
            </div>
          </template>
          <el-collapse v-model="activeSourcePanels">
            <el-collapse-item name="jira">
              <template #title>
                <div class="collapse-head">
                  <span>1. Jira / 交付清单抓取内容</span>
                  <el-tag v-if="sourceBlocks.jira_content" size="small" type="info" effect="plain">
                    {{ sourceBlocks.jira_content.jira_key || '已关联' }}
                  </el-tag>
                  <span v-else class="meta-muted">（无）</span>
                </div>
              </template>
              <div v-if="sourceBlocks.jira_content" class="source-detail-box">
                <div class="source-kv-row">
                  <span class="meta-muted">单号：</span>
                  <span class="font-mono">{{ sourceBlocks.jira_content.jira_key || '-' }}</span>
                  <el-tag v-if="sourceBlocks.jira_content.issuetype" size="small" effect="plain">
                    {{ sourceBlocks.jira_content.issuetype }}
                  </el-tag>
                  <el-tag v-if="sourceBlocks.jira_content.status" size="small" type="info" effect="plain">
                    {{ sourceBlocks.jira_content.status }}
                  </el-tag>
                </div>
                <div v-if="sourceBlocks.jira_content.summary" class="source-kv-block">
                  <strong>Jira 标题：</strong>{{ sourceBlocks.jira_content.summary }}
                </div>
                <div v-if="sourceBlocks.jira_content.remark" class="source-kv-block">
                  <strong>交付清单备注：</strong>{{ sourceBlocks.jira_content.remark }}
                </div>
                <div v-if="sourceBlocks.jira_content.description" class="source-kv-block source-pre">
                  <strong>原始描述：</strong>
                  <div>{{ sourceBlocks.jira_content.description }}</div>
                </div>
                <div v-if="sourceBlocks.jira_content.acceptance_criteria" class="source-kv-block source-pre">
                  <strong>原始验收标准：</strong>
                  <div>{{ sourceBlocks.jira_content.acceptance_criteria }}</div>
                </div>
              </div>
              <div v-else class="meta-muted">当前需求为手工录入或未抓取到 Jira 原始字段。</div>
            </el-collapse-item>

            <el-collapse-item name="diff">
              <template #title>
                <div class="collapse-head">
                  <span>2. 文档 Diff 关联内容</span>
                  <el-tag size="small" :type="sourceBlocks.diff_items.length ? 'primary' : 'info'" effect="plain">
                    {{ sourceBlocks.diff_items.length }} 处
                  </el-tag>
                </div>
              </template>
              <div v-if="sourceBlocks.diff_items.length" class="source-list">
                <div v-for="(item, idx) in sourceBlocks.diff_items" :key="idx" class="source-item-card">
                  <div class="source-item-head">
                    <div class="source-item-title">
                      <el-tag size="small" effect="plain">{{ item.change_type || 'DIFF' }}</el-tag>
                      <el-tag v-if="item.doc_type" size="small" type="info" effect="plain">{{ item.doc_type }}</el-tag>
                      <span>{{ item.doc }} &gt; {{ item.heading_path }}</span>
                    </div>
                    <el-button
                      v-if="auth.canAccessPage('versions') && req.version_id && (item.doc_id || item.section_lineage_id)"
                      link
                      type="primary"
                      size="small"
                      @click="goCitation(item.doc_id, item.section_lineage_id)"
                    >
                      定位到版本 Diff →
                    </el-button>
                  </div>
                  <div v-if="item.content_snippet" class="source-pre">{{ item.content_snippet }}</div>
                  <pre v-if="item.diff_text" class="source-diff-pre">{{ item.diff_text }}</pre>
                </div>
              </div>
              <div v-else class="meta-muted">暂无关联的文档 Diff 变更片段。</div>
            </el-collapse-item>

            <el-collapse-item name="kb">
              <template #title>
                <div class="collapse-head">
                  <span>3. 知识库关联内容</span>
                  <el-tag size="small" :type="sourceBlocks.kb_items.length ? 'success' : 'info'" effect="plain">
                    {{ sourceBlocks.kb_items.length }} 条
                  </el-tag>
                </div>
              </template>
              <div v-if="sourceBlocks.kb_items.length" class="source-list">
                <div v-for="(kb, idx) in sourceBlocks.kb_items" :key="idx" class="source-item-card">
                  <div class="source-item-head">
                    <div class="source-item-title">
                      <el-tag size="small" type="success" effect="plain">{{ kb.source_name || '外部知识库' }}</el-tag>
                      <strong>{{ kb.title || kb.path || '知识条目' }}</strong>
                    </div>
                    <span v-if="kb.score != null" class="meta-muted font-mono">score {{ kb.score }}</span>
                  </div>
                  <div class="source-pre">{{ kb.snippet }}</div>
                </div>
              </div>
              <div v-else class="meta-muted">暂未命中关联的外部知识库规则片段。</div>
            </el-collapse-item>

            <el-collapse-item name="supplement">
              <template #title>
                <div class="collapse-head">
                  <span>4. 用户额外补充内容</span>
                  <el-tag v-if="sourceBlocks.user_supplement" size="small" type="warning" effect="light">
                    已填写
                  </el-tag>
                  <span v-else class="meta-muted">（可随时补充评审口径与测试约定）</span>
                </div>
              </template>
              <div class="supplement-editor">
                <el-input
                  v-model="supplementDraft"
                  type="textarea"
                  :rows="4"
                  maxlength="20000"
                  show-word-limit
                  placeholder="补充口头评审结论、特殊环境约束、边界测试约定等；此处内容独立保存，永不被自动流水线覆盖。"
                />
                <div class="supplement-actions">
                  <span v-if="sourceBlocks.user_supplement_updated_at" class="meta-muted">
                    上次保存：{{ sourceBlocks.user_supplement_updated_at }}
                  </span>
                  <span v-else class="meta-muted">独立字段：保存后不会锁定顶部需求描述</span>
                  <el-button
                    size="small"
                    type="primary"
                    :loading="savingSupplement"
                    :disabled="!supplementDirty"
                    @click="handleSaveSupplement"
                  >
                    保存补充内容
                  </el-button>
                </div>
              </div>
            </el-collapse-item>
          </el-collapse>
        </el-card>

        <el-tabs v-model="activeTab" class="workflow-tabs">
          <el-tab-pane :label="`生成任务 (${workflow.tasks.length})`" name="tasks">
            <el-table
              :data="workflow.tasks"
              stripe
              size="small"
              empty-text="该需求暂未发起生成任务"
              class="clickable-table"
              @row-click="(row: { id: number }) => goTask(row.id)"
            >
              <el-table-column prop="id" label="任务 ID" width="90">
                <template #default="{ row }">
                  <span class="font-mono">#{{ row.id }}</span>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="120">
                <template #default="{ row }">
                  <el-tag :type="taskStatusTagType(row.status)" size="small" effect="light">
                    {{ taskStatusLabel(row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="最新草稿" width="95">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.latest_draft_version != null ? `v${row.latest_draft_version}` : '-' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="评审结果" min-width="140">
                <template #default="{ row }">
                  <template v-if="row.latest_review_score != null">
                    <span :class="{ good: row.latest_review_score >= 80 }">{{ row.latest_review_score }} 分</span>
                    <span v-if="row.latest_review_verdict" class="meta-muted"> · {{ row.latest_review_verdict }}</span>
                  </template>
                  <span v-else class="meta-muted">-</span>
                </template>
              </el-table-column>
              <el-table-column label="定稿时间" width="160">
                <template #default="{ row }">
                  {{ row.finalized_at ? formatTime(row.finalized_at) : '-' }}
                </template>
              </el-table-column>
              <el-table-column label="更新时间" width="160">
                <template #default="{ row }">
                  {{ formatTime(row.updated_at) }}
                </template>
              </el-table-column>
              <el-table-column label="操作" width="80" fixed="right">
                <template #default="{ row }">
                  <el-button v-if="auth.canAccessPage('tasks')" link type="primary" size="small" @click.stop="goTask(row.id)">详情</el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`入库用例 (${workflow.cases.length})`" name="cases">
            <div class="tab-toolbar">
              <span class="meta-muted">
                有效 {{ summary.active_case_count }} 条 · 归档 {{ summary.archived_case_count }} 条
              </span>
              <div class="tab-toolbar-actions">
                <el-button v-if="auth.canAccessPage('cases')"
                  size="small"
                  :icon="Download"
                  :loading="exporting"
                  :disabled="!summary.active_case_count"
                  @click="handleExportCases"
                >
                  导出 Markdown
                </el-button>
                <el-button v-if="auth.canAccessPage('cases')" size="small" type="primary" plain @click="goCases">前往用例库</el-button>
              </div>
            </div>
            <el-table
              :data="workflow.cases"
              stripe
              size="small"
              empty-text="该需求暂无入库用例"
            >
              <el-table-column prop="case_key" label="编号" width="120">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.case_key }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="title" label="标题" min-width="200" show-overflow-tooltip />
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
                <template #default="{ row }">
                  {{ formatTime(row.updated_at) }}
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane
            :label="`平台渲染与产物 (${workflow.platform_artifacts.length})`"
            name="platform"
          >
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
              empty-text="暂无关联的平台渲染记录"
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
              empty-text="暂无平台产物文件"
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

          <el-tab-pane
            :label="`历史版本时间线 (${timeline?.items.length ?? 0})`"
            name="timeline"
          >
            <el-table
              :data="timeline?.items ?? []"
              stripe
              size="small"
              empty-text="暂无跨版本历史记录"
            >
              <el-table-column label="版本" width="140">
                <template #default="{ row }">
                  <button
                    v-if="row.version_id"
                    type="button"
                    class="version-pill font-mono"
                    :disabled="!auth.canAccessPage('versions')"
                    @click="goVersion(row.version_id)"
                  >
                    {{ row.version_name || `版本 #${row.version_id}` }}
                  </button>
                  <span v-else class="meta-muted">未绑定版本</span>
                </template>
              </el-table-column>
              <el-table-column label="变更分类" width="130">
                <template #default="{ row }">
                  <el-tag
                    v-if="row.change_class"
                    :type="changeClassTagType(row.change_class)"
                    size="small"
                    effect="light"
                  >
                    {{ changeClassLabel(row.change_class) }}
                  </el-tag>
                  <span v-else class="meta-muted">-</span>
                </template>
              </el-table-column>
              <el-table-column prop="title" label="需求标题" min-width="200" show-overflow-tooltip />
              <el-table-column label="任务 / 用例" width="110">
                <template #default="{ row }">
                  <span class="font-mono">{{ row.task_count }} / {{ row.active_case_count }}</span>
                </template>
              </el-table-column>
              <el-table-column label="更新时间" width="160">
                <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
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
  gap: 8px;
}

.req-id {
  font-size: 13px;
  font-weight: 700;
  color: var(--cg-accent-brand-deep);
}

.drawer-title {
  font-size: 17px;
  font-weight: 700;
  color: var(--cg-text);
}

.drawer-head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.workflow-body {
  min-height: 240px;
}

.meta-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  padding: 12px 14px;
  border-radius: var(--cg-radius);
  background: var(--cg-surface-muted);
  border: 1px solid var(--cg-border);
  margin-bottom: 14px;
}

.meta-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.meta-item--tags {
  flex-wrap: wrap;
}

.meta-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--cg-text-muted);
  white-space: nowrap;
}

.meta-val {
  color: var(--cg-text);
}

.meta-muted {
  color: var(--cg-text-muted);
  font-size: 12.5px;
}

.tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.version-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--cg-border-strong);
  background: var(--cg-surface);
  color: var(--cg-text);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.version-pill:hover {
  border-color: var(--cg-accent-brand);
  color: var(--cg-accent-brand-deep);
  background: var(--cg-accent-brand-soft);
}

.links-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}

.step-rail--four {
  grid-template-columns: repeat(4, 1fr);
  margin-bottom: 16px;
}

.desc-card {
  margin-bottom: 14px;
}

.source-blocks-card {
  margin-bottom: 16px;
}

.summary-insights {
  margin-top: 12px;
  display: grid;
  gap: 10px;
}

.insight-box {
  background: var(--cg-surface-subtle, #f8fafc);
  border: 1px solid var(--cg-border, #e2e8f0);
  border-radius: 6px;
  padding: 8px 12px;
}

.insight-box--warn {
  border-color: #f3d19e;
  background: #fdf6ec;
}

.insight-title {
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 4px;
}

.insight-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}

.collapse-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 500;
}

.source-detail-box,
.source-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.source-kv-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.source-kv-block {
  font-size: 13px;
  line-height: 1.6;
}

.source-item-card {
  border: 1px solid var(--cg-border, #e2e8f0);
  border-radius: 6px;
  padding: 10px 12px;
  background: var(--cg-surface-subtle, #f8fafc);
}

.source-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.source-item-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 13px;
  font-weight: 500;
}

.source-pre {
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13px;
  line-height: 1.6;
}

.source-diff-pre {
  margin: 8px 0 0;
  padding: 8px 10px;
  background: #1e293b;
  color: #e2e8f0;
  border-radius: 4px;
  font-size: 12px;
  overflow-x: auto;
  max-height: 220px;
}

.supplement-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.supplement-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.desc-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13.5px;
  font-weight: 600;
}

.desc-content {
  white-space: pre-wrap;
  font-size: 13px;
  line-height: 1.65;
  color: var(--cg-text-secondary);
  max-height: 180px;
  overflow-y: auto;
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

@media (max-width: 900px) {
  .step-rail--four {
    grid-template-columns: repeat(2, 1fr);
  }
}

@media (max-width: 600px) {
  .step-rail--four {
    grid-template-columns: 1fr;
  }
}
</style>
