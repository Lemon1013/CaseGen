<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { listModels, MODELS_UPDATED_EVENT, type ModelConfig } from '../api/models'
import { listPrompts, type PromptTemplate } from '../api/prompts'
import { createTask, generateTask, optimizeRequirement } from '../api/tasks'
import { listCases, type TestCaseItem } from '../api/cases'
import { importRequirementDoc, listRequirements, type RequirementItem } from '../api/requirements'
import { listVersions, type VersionItem } from '../api/versions'
import { useProjectStore } from '../projectStore'
import {
  REQUIREMENT_TYPE_OPTIONS,
  requirementTypeLabel,
  requirementTypeTagType,
  versionStatusLabel,
  type RequirementType,
} from '../utils/caseDictionaries'

const route = useRoute()
const router = useRouter()
const projects = useProjectStore()
const submitting = ref(false)
const optimizing = ref(false)
const loadingReferences = ref(false)
const models = ref<ModelConfig[]>([])
const prompts = ref<PromptTemplate[]>([])
const requirements = ref<RequirementItem[]>([])
const versions = ref<VersionItem[]>([])
const referenceCases = ref<TestCaseItem[]>([])
const selectedReferenceIds = ref<number[]>([])
const referenceSearch = ref('')
const referenceTab = ref('library')
const questions = ref<string[]>([])
const showQuestions = ref(false)
const knowledgeSourceCount = computed(() => projects.current.value?.knowledge_source_count ?? 0)

type GenerationGranularity = 'compact' | 'standard' | 'detailed'

const granularityOptions: Array<{
  value: GenerationGranularity
  label: string
  badge: string
  amount: string
  coverage: string
  suitable: string
  recommended?: boolean
}> = [
  {
    value: 'compact',
    label: '精简',
    badge: '[ 3-5 / TP ]',
    amount: '拆 3–5 个测试点 · 每点 1 条用例',
    coverage: '只展开最高优先级流程和阻断性异常',
    suitable: '适合快速评审、需求早期',
  },
  {
    value: 'standard',
    label: '标准',
    badge: '[ 5-8 / TP ]',
    amount: '拆 5–8 个测试点 · 每点 2–3 条用例',
    coverage: '主要流程、常见异常和关键边界',
    suitable: '适合日常需求、常规回归',
    recommended: true,
  },
  {
    value: 'detailed',
    label: '全面',
    badge: '[ 8-12+ / TP ]',
    amount: '拆 8–12+ 个测试点 · 每点 3–5 条用例',
    coverage: '状态组合、异常链路和深层边界',
    suitable: '适合核心链路、高风险发布',
  },
]

const dimensionOptions: Array<[string, string]> = [
  ['positive', '正向'], ['negative', '反向'], ['boundary', '边界'],
  ['permission', '权限'], ['security', '安全'], ['compatibility', '兼容性'],
  ['performance', '性能'], ['recovery', '恢复'], ['usability', '可用性'],
]
const dimensionLabelMap = new Map(dimensionOptions)
const form = reactive({
  title: '', description: '', focusText: '', model_id: null as number | null,
  prompt_template_id: null as number | null, auto_review: false,
  requirement_id: null as number | null,
  version_id: null as number | null,
  requirement_type: 'feature' as RequirementType,
  generation_granularity: 'standard' as GenerationGranularity,
  test_dimensions: ['positive', 'negative', 'boundary'] as string[], reference_text: '',
  source_filename: null as string | null,
})
const selectedRequirementObj = computed(
  () => requirements.value.find((item) => item.id === form.requirement_id) ?? null,
)
const importingDoc = ref(false)
const docDragOver = ref(false)
const docFileInput = ref<HTMLInputElement | null>(null)
const importedAutoTitle = ref<string | null>(null)
const MAX_IMPORT_CHARS = 20000
const selectedCases = computed(() => referenceCases.value.filter((row) => selectedReferenceIds.value.includes(row.id)))
const referenceChars = computed(() => selectedCases.value.reduce((n, row) => n + row.content_md.length, 0) + form.reference_text.length)
const selectedGranularity = computed(() => granularityOptions.find((item) => item.value === form.generation_granularity) || granularityOptions[1])
const dimensionSummary = computed(() => form.test_dimensions.map((value) => dimensionLabelMap.get(value) || value).join('、') || '未选择')
const promptGroups = computed(() => {
  const groups: Array<{ key: string; label: string; items: PromptTemplate[] }> = [
    {
      key: 'system',
      label: '系统预置',
      items: prompts.value.filter((row) => row.visibility === 'system' || !row.visibility),
    },
    {
      key: 'private',
      label: '我的模板',
      items: prompts.value.filter((row) => row.visibility === 'private'),
    },
    {
      key: 'shared',
      label: '团队共享',
      items: prompts.value.filter((row) => row.visibility === 'shared'),
    },
  ]
  return groups.filter((group) => group.items.length > 0)
})

function formatPromptOptionLabel(row: PromptTemplate) {
  const base = `${row.name} (v${row.version})`
  if (row.visibility === 'shared' && row.owner_username) {
    return `${base} · @${row.owner_username}`
  }
  return base
}

function tags(text: string) { return text.split(/[,，\s]+/).map((x) => x.trim()).filter(Boolean).slice(0, 30) }

async function searchReferences() {
  loadingReferences.value = true
  try {
    referenceCases.value = await listCases({ keyword: referenceSearch.value, status: 'active' })
  } catch (e) { ElMessage.error(`加载参考用例失败：${(e as Error).message}`) }
  finally { loadingReferences.value = false }
}

function parsePositiveQuery(name: string): number | null {
  const raw = Array.isArray(route.query[name]) ? route.query[name][0] : route.query[name]
  const parsed = Number(raw)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

function applyRouteQueryPrefill() {
  const qReqId = parsePositiveQuery('requirement_id')
  if (qReqId != null && requirements.value.some((item) => item.id === qReqId)) {
    form.requirement_id = qReqId
    selectRequirement(qReqId)
    return
  }
  const qVerId = parsePositiveQuery('version_id')
  if (qVerId != null && !form.requirement_id && versions.value.some((item) => item.id === qVerId)) {
    form.version_id = qVerId
  }
}

async function loadOptions() {
  try {
    const [modelsRows, promptRows, reqRows, verRows] = await Promise.all([
      listModels(),
      listPrompts('generate'),
      listRequirements().catch(() => [] as RequirementItem[]),
      listVersions({ include_archived: false }).catch(() => [] as VersionItem[]),
    ])
    models.value = modelsRows
    prompts.value = promptRows.filter((row) => row.is_active)
    form.model_id = modelsRows.find((row) => row.is_default)?.id ?? null
    const defaultPrompt =
      prompts.value.find((row) => row.visibility === 'system' || !row.visibility) ??
      prompts.value[0] ??
      null
    form.prompt_template_id = defaultPrompt?.id ?? null
    requirements.value = reqRows
    versions.value = verRows
    applyRouteQueryPrefill()
    await searchReferences()
  } catch (e) { ElMessage.error(`加载选项失败：${(e as Error).message}`) }
}

function selectRequirement(id: number | null) {
  const row = requirements.value.find((item) => item.id === id)
  if (!row) return
  form.title = row.title
  form.description = row.description
  form.focusText = row.focus_tags.join(', ')
  form.version_id = row.version_id ?? null
  form.requirement_type = (row.requirement_type === 'bugfix' ? 'bugfix' : 'feature') as RequirementType
}

function pickImportFile() { docFileInput.value?.click() }

function onImportFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void importDoc(file)
}

function onDropImport(event: DragEvent) {
  docDragOver.value = false
  const file = event.dataTransfer?.files?.[0]
  if (file) void importDoc(file)
}

async function importDoc(file: File) {
  importingDoc.value = true
  try {
    const result = await importRequirementDoc(file)
    let text = result.text
    if (text.length > MAX_IMPORT_CHARS) {
      text = text.slice(0, MAX_IMPORT_CHARS)
      ElMessage.warning(`已截断至 20000 字，原文共 ${result.char_count} 字，请人工补齐关键内容`)
    }
    if (!form.description.trim()) {
      form.description = text
    } else {
      let merged: string | null = text
      try {
        await ElMessageBox.confirm('当前需求描述已有内容：「覆盖」替换原文，「追加」拼接在原文之后。', '描述非空', {
          confirmButtonText: '覆盖',
          cancelButtonText: '追加',
          distinguishCancelAndClose: true,
          type: 'warning',
        })
      } catch (action) {
        if (action === 'cancel') merged = `${form.description}\n\n${text}`.slice(0, MAX_IMPORT_CHARS)
        else merged = null
      }
      if (merged === null) return
      form.description = merged
    }
    if (!form.title.trim()) {
      const nextTitle = result.title.slice(0, 200)
      form.title = nextTitle
      importedAutoTitle.value = nextTitle || null
    } else {
      importedAutoTitle.value = null
    }
    form.source_filename = file.name
    ElMessage.success(`已导入 ${result.char_count} 字，请检查并手动编辑`)
  } catch (e) { ElMessage.error(`导入需求文档失败：${(e as Error).message}`) }
  finally { importingDoc.value = false }
}

function clearImportedDoc() {
  form.source_filename = null
  form.description = ''
  if (!form.requirement_id && importedAutoTitle.value && form.title === importedAutoTitle.value) {
    form.title = ''
  }
  importedAutoTitle.value = null
  if (docFileInput.value) {
    docFileInput.value.value = ''
  }
  ElMessage.info('已清除导入的文档内容')
}

async function optimize() {
  if (!form.title.trim() || !form.description.trim()) return ElMessage.warning('请先填写标题和需求描述')
  optimizing.value = true
  try {
    const result = await optimizeRequirement({ title: form.title, description: form.description, focus_tags: tags(form.focusText), model_id: form.model_id })
    form.title = result.title; form.description = result.description; questions.value = result.questions; showQuestions.value = true
    ElMessage.success('已返回可编辑的需求优化建议')
  } catch (e) { ElMessage.error(`需求优化失败：${(e as Error).message}`) }
  finally { optimizing.value = false }
}

async function submit() {
  if (!form.title.trim() || !form.description.trim()) return ElMessage.warning('请填写标题和需求描述')
  if (!form.test_dimensions.length) return ElMessage.warning('至少选择一个测试维度')
  if (referenceChars.value > 30000) return ElMessage.warning('参考用例快照总长度不能超过 30000 字符')
  submitting.value = true
  try {
    const task = await createTask({
      requirement_id: form.requirement_id, title: form.title.trim(), description: form.description.trim(),
      // Imported source file only applies to a brand-new requirement.
      source_filename: form.requirement_id ? null : (form.source_filename || null),
      version_id: form.requirement_id ? undefined : form.version_id,
      requirement_type: form.requirement_id ? undefined : form.requirement_type,
      focus_tags: tags(form.focusText), model_id: form.model_id, prompt_template_id: form.prompt_template_id,
      auto_review: form.auto_review, wiki_space_id: projects.defaultWikiSpaceId.value ?? undefined, generation_granularity: form.generation_granularity,
      test_dimensions: form.test_dimensions, reference_case_ids: selectedReferenceIds.value, reference_text: form.reference_text.trim(),
    })
    await generateTask(task.id, { auto_review: form.auto_review }).catch((e) => ElMessage.warning(`启动生成失败：${(e as Error).message}`))
    await router.push(`/tasks/${task.id}`)
  } catch (e) { ElMessage.error(`创建任务失败：${(e as Error).message}`) }
  finally { submitting.value = false }
}

async function syncModelsAfterSwitch() {
  try {
    const modelsRows = await listModels()
    models.value = modelsRows
    const nextDefault = modelsRows.find((row) => row.is_default)?.id ?? null
    if (nextDefault != null) {
      form.model_id = nextDefault
    } else if (form.model_id != null && !modelsRows.some((row) => row.id === form.model_id)) {
      form.model_id = modelsRows[0]?.id ?? null
    }
  } catch {
    // 忽略后台刷新失败，保留当前表单选择
  }
}

watch(
  () => [route.query.requirement_id, route.query.version_id],
  () => {
    if (requirements.value.length || versions.value.length) {
      applyRouteQueryPrefill()
    }
  },
)

onMounted(() => {
  window.addEventListener(MODELS_UPDATED_EVENT, syncModelsAfterSwitch)
  void loadOptions()
})

onUnmounted(() => {
  window.removeEventListener(MODELS_UPDATED_EVENT, syncModelsAfterSwitch)
})
</script>

<template>
  <div class="page workbench-page">
    <div class="page-header"><div><h1 class="page-title">测试设计工作台</h1><p class="page-subtitle">需求 → 策略 → 参考用例 → 证据与测试点 → 完整用例</p></div><el-button @click="router.push('/tasks')">查看任务</el-button></div>
    <div class="step-rail">
      <div class="step-item active">
        <div class="step-index">01 // 需求输入与优化</div>
        <small class="step-desc">标题、描述和待确认问题</small>
      </div>
      <div class="step-item">
        <div class="step-index">02 // 知识检索与测试点</div>
        <small class="step-desc">检索确认后的结构化检查点</small>
      </div>
      <div class="step-item">
        <div class="step-index">03 // 用例矩阵与覆盖</div>
        <small class="step-desc">生成、评审、终版和追溯</small>
      </div>
    </div>
    <el-row :gutter="16">
      <el-col :xs="24" :lg="15">
        <el-card shadow="never" class="block"><template #header>需求输入与优化</template>
          <el-form label-position="top" @submit.prevent>
            <el-form-item label="已有需求">
              <div class="requirement-field">
                <el-select v-model="form.requirement_id" clearable filterable style="width:100%" placeholder="可选（可按需求单号或标题搜索）" @change="selectRequirement">
                  <el-option
                    v-for="row in requirements"
                    :key="row.id"
                    :label="`${row.external_key ? `${row.external_key} · ` : ''}#${row.id} · ${row.title}`"
                    :value="row.id"
                  />
                </el-select>
                <div v-if="selectedRequirementObj" class="selected-req-badges">
                  <el-tag
                    v-if="selectedRequirementObj.external_key"
                    type="primary"
                    size="small"
                    effect="light"
                    class="font-mono"
                  >
                    需求单号：{{ selectedRequirementObj.external_key }}
                  </el-tag>
                  <el-tag v-else size="small" effect="plain" class="font-mono">
                    需求编号：#{{ selectedRequirementObj.id }}
                  </el-tag>
                  <el-tag :type="requirementTypeTagType(selectedRequirementObj.requirement_type)" size="small" effect="light">
                    {{ requirementTypeLabel(selectedRequirementObj.requirement_type) }}
                  </el-tag>
                  <el-tag v-if="selectedRequirementObj.version_name" size="small" effect="plain">
                    版本：{{ selectedRequirementObj.version_name }}
                  </el-tag>
                  <el-button
                    link
                    type="primary"
                    size="small"
                    @click="router.push({ path: `/requirements/${selectedRequirementObj.id}`, query: route.query.project_id ? { project_id: String(route.query.project_id) } : {} })"
                  >
                    查看需求详情 →
                  </el-button>
                </div>
                <el-alert
                  v-if="form.requirement_id"
                  class="requirement-overwrite-alert"
                  type="warning"
                  :closable="false"
                  show-icon
                  title="选择已有需求会覆盖已生成用例"
                  description="终版时会按 case_key 更新该需求下已存在的用例，并记录操作日志。"
                />
              </div>
            </el-form-item>
            <div v-if="!form.requirement_id" class="new-req-meta-row">
              <el-form-item label="需求类型">
                <el-radio-group v-model="form.requirement_type">
                  <el-radio-button
                    v-for="opt in REQUIREMENT_TYPE_OPTIONS"
                    :key="opt.value"
                    :value="opt.value"
                  >
                    {{ opt.label }}
                  </el-radio-button>
                </el-radio-group>
              </el-form-item>
              <el-form-item label="所属版本（可选）">
                <el-select v-model="form.version_id" clearable filterable placeholder="可选：绑定交付版本" style="width: 100%">
                  <el-option
                    v-for="ver in versions"
                    :key="ver.id"
                    :label="`${ver.name}（${versionStatusLabel(ver.status)}）`"
                    :value="ver.id"
                  />
                </el-select>
              </el-form-item>
            </div>
            <el-form-item label="标题" required><el-input v-model="form.title" maxlength="200" show-word-limit /></el-form-item>
            <el-form-item label="需求描述" required>
              <div class="description-field">
                <div class="description-toolbar">
                  <span class="hint">支持 .md / .txt / .pdf / .docx，≤ 20MB</span>
                  <el-button size="small" plain :loading="importingDoc" @click="pickImportFile">📄 从文档导入</el-button>
                </div>
                <div class="description-dropzone" :class="{ 'drag-over': docDragOver }" @dragover.prevent="docDragOver = true" @dragleave.prevent="docDragOver = false" @drop.prevent="onDropImport">
                  <el-input v-model="form.description" type="textarea" :rows="8" maxlength="20000" show-word-limit />
                  <div v-if="form.source_filename" class="source-file-row">
                    <span class="hint">来源文件：{{ form.source_filename }}</span>
                    <el-button link size="small" title="清除导入的文档及需求内容" @click="clearImportedDoc">清除</el-button>
                  </div>
                </div>
              </div>
              <input ref="docFileInput" class="import-file-input" type="file" accept=".md,.txt,.pdf,.docx" @change="onImportFileChange" />
            </el-form-item>
            <el-form-item label="关注标签"><el-input v-model="form.focusText" placeholder="多个标签用逗号或空格分隔" /></el-form-item>
            <el-button type="primary" plain :loading="optimizing" @click="optimize">✦ 智能需求分析</el-button><span class="hint"> 返回结果可继续手动编辑，提交时才持久化。</span>
          </el-form>
          <el-alert v-if="showQuestions" class="questions" type="warning" :closable="false" title="待确认问题"><ul><li v-for="item in questions" :key="item">{{ item }}</li><li v-if="!questions.length">暂无</li></ul></el-alert>
        </el-card>
        <el-card shadow="never" class="block"><template #header>参考用例（可选）</template><p class="hint">仅参考格式、拆分粒度和表达风格，不作为业务事实。</p>
          <el-tabs v-model="referenceTab"><el-tab-pane label="从用例库选择" name="library"><div class="reference-search"><el-input v-model="referenceSearch" placeholder="搜索用例" @keyup.enter="searchReferences" /><el-button :loading="loadingReferences" @click="searchReferences">搜索</el-button></div><el-checkbox-group v-model="selectedReferenceIds" class="reference-list"><el-checkbox v-for="row in referenceCases" :key="row.id" :value="row.id" class="reference-row"><span>{{ row.case_key }} · {{ row.title }}</span><small>{{ row.priority || 'P1' }} · {{ row.content_md.length }} 字符</small></el-checkbox></el-checkbox-group><el-empty v-if="!referenceCases.length && !loadingReferences" description="暂无可选用例" :image-size="50" /></el-tab-pane><el-tab-pane label="手动输入" name="manual"><el-input v-model="form.reference_text" type="textarea" :rows="8" maxlength="16000" show-word-limit /></el-tab-pane></el-tabs>
          <div class="hint reference-total">已选 {{ selectedCases.length }} 条，快照 {{ referenceChars }} / 30000 字符</div>
          <div class="tags"><el-tag v-for="row in selectedCases" :key="row.id" closable @close="selectedReferenceIds = selectedReferenceIds.filter((id) => id !== row.id)">{{ row.case_key }}</el-tag></div>
        </el-card>
      </el-col>
      <el-col :xs="24" :lg="9">
        <el-card shadow="never" class="block"><template #header>生成策略</template><el-form label-position="top">
          <el-form-item label="生成粒度">
            <div class="granularity-field">
              <div class="granularity-options" role="group" aria-label="生成粒度">
                <button
                  v-for="item in granularityOptions"
                  :key="item.value"
                  type="button"
                  class="granularity-card"
                  :class="{ selected: form.generation_granularity === item.value }"
                  :aria-pressed="form.generation_granularity === item.value"
                  @click="form.generation_granularity = item.value"
                >
                  <div class="granularity-badge-row">
                    <span class="granularity-pt-code">{{ item.badge }}</span>
                    <span v-if="item.recommended" class="recommended-badge">推荐</span>
                  </div>
                  <div class="granularity-title-row">
                    <strong>{{ item.label }}</strong>
                  </div>
                  <span class="granularity-amount">{{ item.amount }}</span>
                  <span class="granularity-coverage">{{ item.coverage }}</span>
                  <span class="granularity-suitable">{{ item.suitable }}</span>
                </button>
              </div>
              <p class="granularity-guidance" aria-live="polite">
                当前选择：{{ selectedGranularity.label }}（{{ selectedGranularity.amount }}）。{{ selectedGranularity.coverage }}；{{ selectedGranularity.suitable }}。覆盖方向仍由下方测试维度决定。
              </p>
            </div>
          </el-form-item>
          <el-form-item label="通用测试维度"><el-checkbox-group v-model="form.test_dimensions" class="dimensions"><el-checkbox v-for="item in dimensionOptions" :key="item[0]" :value="item[0]">{{ item[1] }}</el-checkbox></el-checkbox-group></el-form-item>
          <el-form-item label="外部知识库">
            <div v-if="knowledgeSourceCount > 0" class="knowledge-status-box knowledge-status-box--ready">
              <span>当前项目已配置 <strong>{{ knowledgeSourceCount }}</strong> 个外部知识库，检索阶段将自动命中并注入引用。</span>
            </div>
            <el-alert
              v-else
              type="info"
              :closable="false"
              show-icon
              title="当前项目尚未配置外部知识库，可联系管理员在项目管理中添加；仍可纯需求继续生成"
            />
          </el-form-item>
          <el-form-item label="模型"><el-select v-model="form.model_id" clearable style="width:100%"><el-option v-for="row in models" :key="row.id" :label="`${row.name} (${row.model_name})`" :value="row.id" /></el-select></el-form-item>
          <el-form-item label="生成 Prompt">
            <el-select v-model="form.prompt_template_id" clearable placeholder="请选择生成提示词" style="width:100%">
              <el-option-group
                v-for="group in promptGroups"
                :key="group.key"
                :label="group.label"
              >
                <el-option
                  v-for="row in group.items"
                  :key="row.id"
                  :label="formatPromptOptionLabel(row)"
                  :value="row.id"
                >
                  <div class="prompt-option-row">
                    <span class="prompt-option-name">
                      {{ row.name }} <small class="prompt-option-ver">v{{ row.version }}</small>
                    </span>
                    <span v-if="row.visibility === 'shared' && row.owner_username" class="prompt-option-author">
                      @{{ row.owner_username }}
                    </span>
                  </div>
                </el-option>
              </el-option-group>
            </el-select>
          </el-form-item>
          <el-form-item label="生成后自动评审"><el-switch v-model="form.auto_review" /></el-form-item>
        </el-form></el-card>
        <el-card shadow="never" class="block"><template #header>提交摘要</template><el-descriptions :column="1" border size="small"><el-descriptions-item label="粒度">{{ selectedGranularity.label }}</el-descriptions-item><el-descriptions-item label="维度">{{ dimensionSummary }}</el-descriptions-item><el-descriptions-item label="参考">{{ selectedCases.length }} 条库内 + {{ form.reference_text.trim() ? '手动输入' : '无手动输入' }}</el-descriptions-item><el-descriptions-item label="流程">检索确认 → 测试点确认 → 完整用例</el-descriptions-item></el-descriptions><el-button class="submit" type="primary" size="large" :loading="submitting" @click="submit">创建任务并启动检索流水线 →</el-button></el-card>
      </el-col>
    </el-row>
  </div>
</template>

<style scoped>
.step-rail {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 16px;
}

.selected-req-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.new-req-meta-row {
  display: grid;
  grid-template-columns: 220px 1fr;
  gap: 12px;
}

@media (max-width: 640px) {
  .new-req-meta-row {
    grid-template-columns: 1fr;
  }
}

.step-item {
  padding: 14px 16px;
  border: 1px solid #e4e4e7;
  border-left: 3px solid #e4e4e7;
  border-radius: var(--cg-radius-sm);
  background: #ffffff;
  transition: all 0.2s ease;
}

.step-item.active {
  border-color: #18181b;
  border-left: 3px solid #10b981;
  background: #f8fafc;
}

.step-index {
  font-family: var(--cg-font-mono);
  font-size: 13px;
  font-weight: 700;
  color: var(--cg-text);
  letter-spacing: 0.02em;
}

.step-desc {
  display: block;
  margin-top: 4px;
  font-family: var(--cg-font-mono);
  color: var(--cg-text-muted);
  font-size: 11.5px;
}

small,
.hint {
  color: var(--cg-text-muted);
  font-size: 12px;
  font-weight: 400;
}

.block {
  margin-bottom: 16px;
  border-radius: var(--cg-radius) !important;
}

.requirement-field {
  width: 100%;
}

.requirement-overwrite-alert {
  margin-top: 8px;
}

.questions {
  margin-top: 14px;
}

.questions ul {
  margin: 0;
  padding-left: 18px;
}

.description-field {
  width: 100%;
}

.description-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.description-dropzone {
  width: 100%;
  border: 1px dashed transparent;
  border-radius: var(--cg-radius-sm);
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.description-dropzone.drag-over {
  border-color: #10b981;
  background: #ecfdf5;
}

.source-file-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 6px;
}

.import-file-input {
  display: none;
}

.reference-search {
  display: flex;
  gap: 8px;
}

.reference-search .el-input {
  flex: 1;
}

.reference-list {
  display: grid;
  gap: 10px;
  max-height: 300px;
  overflow: auto;
  margin-top: 12px;
}

.reference-row {
  height: auto;
  padding: 10px 12px;
  border: 1px solid var(--cg-border);
  border-radius: var(--cg-radius-sm);
  white-space: normal;
}

.reference-row :deep(.el-checkbox__label) {
  display: flex;
  flex-direction: column;
  gap: 4px;
  white-space: normal;
}

.reference-row :deep(.el-checkbox__label span) {
  line-height: 1.5;
}

.reference-row :deep(.el-checkbox__label small) {
  line-height: 1.4;
}

.reference-total {
  margin-top: 10px;
}

.tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.granularity-field {
  width: 100%;
}

.granularity-options {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  width: 100%;
}

.granularity-card {
  display: flex;
  min-width: 0;
  min-height: 198px;
  padding: 14px;
  flex-direction: column;
  appearance: none;
  border: 1px solid #e4e4e7;
  border-radius: var(--cg-radius-sm);
  background: var(--cg-surface);
  color: var(--el-text-color-primary);
  cursor: pointer;
  font: inherit;
  text-align: left;
  transition: border-color 0.2s ease, background-color 0.2s ease, box-shadow 0.2s ease;
}

.granularity-card:hover {
  border-color: #10b981;
}

.granularity-card:focus-visible {
  outline: 2px solid #10b981;
  outline-offset: 2px;
}

.granularity-card.selected {
  border: 1px solid #10b981;
  background: #ecfdf5;
  box-shadow: inset 0 0 0 1px #10b981, 0 1px 3px rgba(16, 185, 129, 0.08);
}

.granularity-badge-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 8px;
}

.granularity-pt-code {
  font-family: var(--cg-font-mono);
  font-size: 11px;
  font-weight: 600;
  color: #71717a;
  letter-spacing: 0.04em;
}

.granularity-card.selected .granularity-pt-code {
  color: #059669;
}

.recommended-badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: #10b981;
  color: #ffffff;
  font-size: 10.5px;
  font-weight: 700;
  line-height: 16px;
}

.granularity-title-row {
  font-size: 16px;
  font-weight: 700;
  color: var(--cg-text);
}

.granularity-amount {
  margin-top: 8px;
  color: #059669;
  font-size: 13px;
  font-weight: 700;
  font-family: var(--cg-font-mono);
  line-height: 1.5;
}

.granularity-coverage,
.granularity-suitable {
  margin-top: 8px;
  color: var(--el-text-color-regular);
  font-size: 12px;
  line-height: 1.55;
}

.granularity-suitable {
  margin-top: auto;
  padding-top: 10px;
  color: var(--cg-text-muted);
}

.granularity-guidance {
  margin: 10px 0 0;
  color: var(--cg-text-muted);
  font-size: 12px;
  line-height: 1.6;
}

.dimensions {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
}

.knowledge-status-box {
  width: 100%;
  padding: 10px 12px;
  border-radius: var(--cg-radius-sm);
  border: 1px solid var(--cg-border);
  background: var(--cg-surface-muted);
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--cg-text-secondary);
}

.knowledge-status-box--ready {
  border-color: rgba(16, 185, 129, 0.35);
  background: #ecfdf5;
  color: #065f46;
}

.prompt-option-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
}

.prompt-option-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.prompt-option-ver {
  margin-left: 4px;
  font-family: var(--cg-font-mono);
  font-size: 11px;
  color: var(--cg-text-muted);
}

.prompt-option-author {
  flex-shrink: 0;
  font-family: var(--cg-font-mono);
  font-size: 11.5px;
  color: var(--cg-text-muted);
}

.submit {
  width: 100%;
  margin-top: 16px;
}

@media (max-width: 900px) {
  .step-rail {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .granularity-options {
    grid-template-columns: 1fr;
  }

  .granularity-card {
    min-height: auto;
  }

  .granularity-suitable {
    margin-top: 8px;
    padding-top: 0;
  }
}
</style>
