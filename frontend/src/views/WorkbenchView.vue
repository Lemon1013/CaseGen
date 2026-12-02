<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { listModels, MODELS_UPDATED_EVENT, type ModelConfig } from '../api/models'
import { listPrompts, type PromptTemplate } from '../api/prompts'
import { createTask, generateTask, optimizeRequirement } from '../api/tasks'
import { importRequirementDoc, listRequirements, type RequirementItem } from '../api/requirements'
import { useProjectStore } from '../projectStore'

const route = useRoute()
const router = useRouter()
const projects = useProjectStore()
const submitting = ref(false)
const optimizing = ref(false)
const models = ref<ModelConfig[]>([])
const prompts = ref<PromptTemplate[]>([])
const requirements = ref<RequirementItem[]>([])
type RequirementVersion = { title: string; description: string }
const analysisDraft = ref<{
  original: RequirementVersion
  optimized: RequirementVersion
  questions: Array<{ text: string; answer: string }>
} | null>(null)
const analysisDialogVisible = ref(false)
const analysisInput = ref<RequirementVersion | null>(null)
const knowledgeSourceCount = computed(() => projects.current.value?.knowledge_source_count ?? 0)
const knowledgeSources = computed(() => projects.current.value?.knowledge_sources ?? [])

function formatKnowledgeSourceName(item: { name: string; external_project_name?: string | null }) {
  const name = item.name?.trim() || '外部知识库'
  const extName = item.external_project_name?.trim()
  if (extName && extName !== name) {
    return `${name}（${extName}）`
  }
  return extName || name
}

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
    amount: '拆 3–5 个测试点 · 每点 1 个场景',
    coverage: '只展开最高优先级流程和阻断性异常',
    suitable: '适合快速评审、需求早期',
  },
  {
    value: 'standard',
    label: '标准',
    badge: '[ 5-8 / TP ]',
    amount: '拆 5–8 个测试点 · 每点 2–3 个场景',
    coverage: '主要流程、常见异常和关键边界',
    suitable: '适合日常需求、常规回归',
    recommended: true,
  },
  {
    value: 'detailed',
    label: '全面',
    badge: '[ 8-12+ / TP ]',
    amount: '拆 8–12+ 个测试点 · 每点 3–5 个场景',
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
  generation_granularity: 'standard' as GenerationGranularity,
  test_dimensions: ['positive', 'negative', 'boundary'] as string[],
  source_filename: null as string | null,
})
const importingDoc = ref(false)
const docDragOver = ref(false)
const docFileInput = ref<HTMLInputElement | null>(null)
const importedAutoTitle = ref<string | null>(null)
const MAX_IMPORT_CHARS = 20000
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

async function loadOptions() {
  try {
    const [modelsRows, promptRows, reqRows] = await Promise.all([
      listModels(),
      listPrompts('generate'),
      listRequirements().catch(() => [] as RequirementItem[]),
      projects.refresh().catch(() => undefined),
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
  } catch (e) { ElMessage.error(`加载选项失败：${(e as Error).message}`) }
}

function selectRequirement(id: number | null) {
  const row = requirements.value.find((item) => item.id === id)
  if (!row) return
  form.title = row.title; form.description = row.description; form.focusText = row.focus_tags.join(', ')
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
      const nextTitle = result.title.slice(0, 120)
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
  if (optimizing.value) return
  const original = { title: form.title, description: form.description }
  optimizing.value = true
  try {
    const result = await optimizeRequirement({ ...original, focus_tags: tags(form.focusText), model_id: form.model_id })
    analysisInput.value = original
    analysisDraft.value = {
      original: { ...original },
      optimized: { title: result.title, description: result.description },
      questions: result.questions.map((text) => ({ text, answer: '' })),
    }
    analysisDialogVisible.value = true
  } catch (e) { ElMessage.error(`需求优化失败：${(e as Error).message}`) }
  finally { optimizing.value = false }
}

const analysisVersions = [
  { key: 'original', label: '原始需求', hint: '分析前的输入快照，可继续编辑。' },
  { key: 'optimized', label: '优化后需求', hint: '请核对业务含义，按需修改后采用。' },
] as const

const analysisInputChanged = computed(() => analysisInput.value && (
  form.title !== analysisInput.value.title || form.description !== analysisInput.value.description
))

function canAdopt(version: RequirementVersion) {
  return Boolean(version.title.trim() && version.description.trim()) && version.title.length <= 120 && version.description.length <= MAX_IMPORT_CHARS
}

function adoptAnalysis(key: 'original' | 'optimized') {
  const version = analysisDraft.value?.[key]
  if (!version || !canAdopt(version)) return
  form.title = version.title
  form.description = version.description
  analysisDialogVisible.value = false
  ElMessage.success(key === 'original' ? '已采用原版，可继续编辑需求' : '已采用优化版，可继续编辑需求')
}

function goBackToTasks() {
  router.push({ path: '/tasks', query: { ...route.query } })
}

async function submit() {
  if (!form.title.trim() || !form.description.trim()) return ElMessage.warning('请填写标题和需求描述')
  if (!form.test_dimensions.length) return ElMessage.warning('至少选择一个测试维度')
  submitting.value = true
  try {
    const task = await createTask({
      requirement_id: form.requirement_id, title: form.title.trim(), description: form.description.trim(),
      // Imported source file only applies to a brand-new requirement.
      source_filename: form.requirement_id ? null : (form.source_filename || null),
      focus_tags: tags(form.focusText), model_id: form.model_id, prompt_template_id: form.prompt_template_id,
      auto_review: form.auto_review, wiki_space_id: projects.defaultWikiSpaceId.value ?? undefined, generation_granularity: form.generation_granularity,
      test_dimensions: form.test_dimensions,
    })
    await generateTask(task.id, { auto_review: form.auto_review }).catch((e) => ElMessage.warning(`启动生成失败：${(e as Error).message}`))
    await router.push({ path: `/tasks/${task.id}`, query: { ...route.query } })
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
    <div class="back">
      <el-button link type="primary" @click="goBackToTasks">← 返回场景生成</el-button>
    </div>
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
        <div class="step-index">03 // 测试场景矩阵与覆盖</div>
        <small class="step-desc">生成、评审、终版和追溯</small>
      </div>
    </div>
    <div class="workbench-grid">
      <el-card shadow="never" class="block requirement-card"><template #header>需求输入与优化</template>
        <el-form class="requirement-form" label-position="top" @submit.prevent>
          <el-form-item label="已有需求">
            <div class="requirement-field">
              <el-select v-model="form.requirement_id" clearable filterable style="width:100%" placeholder="可选" @change="selectRequirement"><el-option v-for="row in requirements" :key="row.id" :label="`#${row.id} · ${row.title}`" :value="row.id" /></el-select>
              <el-alert
                v-if="form.requirement_id"
                class="requirement-overwrite-alert"
                type="warning"
                :closable="false"
                show-icon
                title="选择已有需求会覆盖已生成场景"
                description="终版时会按 case_key 更新该需求下已存在的测试场景，并记录操作日志。"
              />
            </div>
          </el-form-item>
          <el-form-item label="标题" required><el-input v-model="form.title" maxlength="120" show-word-limit /></el-form-item>
          <el-form-item class="description-item" label="需求描述" required>
            <div class="description-field">
              <div class="description-toolbar">
                <span class="hint">支持 .md / .txt / .pdf / .docx，≤ 20MB</span>
                <el-button size="small" plain :loading="importingDoc" @click="pickImportFile">📄 从文档导入</el-button>
              </div>
              <div class="description-dropzone" :class="{ 'drag-over': docDragOver }" @dragover.prevent="docDragOver = true" @dragleave.prevent="docDragOver = false" @drop.prevent="onDropImport">
                <el-input v-model="form.description" type="textarea" :rows="10" maxlength="20000" show-word-limit />
                <div v-if="form.source_filename" class="source-file-row">
                  <span class="hint">来源文件：{{ form.source_filename }}</span>
                  <el-button link size="small" title="清除导入的文档及需求内容" @click="clearImportedDoc">清除</el-button>
                </div>
              </div>
            </div>
            <input ref="docFileInput" class="import-file-input" type="file" accept=".md,.txt,.pdf,.docx" @change="onImportFileChange" />
          </el-form-item>
          <el-form-item label="关注标签"><el-input v-model="form.focusText" placeholder="多个标签用逗号或空格分隔" /></el-form-item>
          <div class="optimize-actions">
            <el-button type="primary" plain :loading="optimizing" @click="optimize">✦ 智能需求分析</el-button>
            <el-button v-if="analysisDraft" link type="primary" :disabled="optimizing" @click="analysisDialogVisible = true">查看上次分析</el-button>
            <span class="hint">对比并编辑建议，确认采用后再替换需求。</span>
          </div>
        </el-form>
      </el-card>
      <el-card shadow="never" class="block strategy-card"><template #header>生成策略</template><el-form label-position="top">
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
              </button>
            </div>
            <p class="granularity-guidance" aria-live="polite">
              {{ selectedGranularity.coverage }}；{{ selectedGranularity.suitable }}。
            </p>
          </div>
        </el-form-item>
        <el-form-item label="通用测试维度"><el-checkbox-group v-model="form.test_dimensions" class="dimensions"><el-checkbox v-for="item in dimensionOptions" :key="item[0]" :value="item[0]">{{ item[1] }}</el-checkbox></el-checkbox-group></el-form-item>
        <el-form-item label="外部知识库">
          <div v-if="knowledgeSourceCount > 0" class="knowledge-status-box knowledge-status-box--ready">
            <span>当前项目已配置 <strong>{{ knowledgeSourceCount }}</strong> 个外部知识库，检索阶段将自动命中并注入引用：</span>
            <div v-if="knowledgeSources.length" class="knowledge-source-tags">
              <el-tag
                v-for="item in knowledgeSources"
                :key="item.id"
                size="small"
                type="success"
                effect="light"
              >
                {{ formatKnowledgeSourceName(item) }}
              </el-tag>
            </div>
          </div>
          <el-alert
            v-else
            type="info"
            :closable="false"
            show-icon
            title="当前项目尚未配置外部知识库，可联系管理员在项目管理中添加；仍可纯需求继续生成"
          />
        </el-form-item>
        <div class="strategy-model-fields">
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
        </div>
        <div class="auto-review-row">
          <label for="auto-review">生成后自动评审</label>
          <el-switch id="auto-review" v-model="form.auto_review" />
        </div>
      </el-form></el-card>
    </div>
    <div class="submit-bar">
      <div class="submit-summary">
        <div class="summary-selection">
          <strong>提交摘要</strong>
          <span>{{ selectedGranularity.label }}粒度</span>
          <span>{{ dimensionSummary }}</span>
        </div>
        <p>检索确认 → 测试点确认 → 测试场景</p>
      </div>
      <el-button class="submit" type="primary" size="large" :loading="submitting" @click="submit">创建场景设计任务并启动检索 →</el-button>
    </div>
    <el-dialog
      v-model="analysisDialogVisible"
      title="智能需求分析 · 对比与确认"
      width="min(1200px, 94vw)"
      top="5vh"
      class="requirement-analysis-dialog"
      :close-on-click-modal="false"
    >
      <template v-if="analysisDraft">
        <p class="analysis-intro">原版和优化版均可编辑。采用后将替换标题和需求描述，可继续编辑。</p>
        <el-alert v-if="analysisInputChanged" class="analysis-change-alert" type="warning" :closable="false" show-icon title="页面需求已与本次分析前的输入不同，采用时将替换为下方选定版本，请先核对。" />
        <div class="analysis-comparison">
          <section v-for="version in analysisVersions" :key="version.key" class="analysis-version" :class="{ 'analysis-version--optimized': version.key === 'optimized' }" :aria-label="version.label">
            <h3>{{ version.label }}</h3>
            <p class="hint">{{ version.hint }}</p>
            <el-form label-position="top" @submit.prevent>
              <el-form-item label="标题" required>
                <el-input v-model="analysisDraft[version.key].title" :aria-label="`${version.label}标题`" maxlength="120" show-word-limit />
              </el-form-item>
              <el-form-item label="需求描述" required>
                <el-input v-model="analysisDraft[version.key].description" :aria-label="`${version.label}描述`" type="textarea" :rows="12" maxlength="20000" show-word-limit />
              </el-form-item>
            </el-form>
            <p v-if="!canAdopt(analysisDraft[version.key])" class="analysis-validation" role="status">标题和需求描述不能为空，标题限 120 字，描述限 20000 字。</p>
          </section>
        </div>
        <section class="analysis-questions" aria-label="待确认问题">
          <h3>待确认问题 <span class="hint">{{ analysisDraft.questions.length }} 项</span></h3>
          <p class="hint">问题与补充说明均可编辑。请将确认的信息补充到上方需采用的需求中；此处问答不会自动写入需求，未确认内容也不会被当作业务规则。</p>
          <div v-for="(question, index) in analysisDraft.questions" :key="index" class="analysis-question">
            <label :for="`analysis-question-${index}`">问题 {{ index + 1 }}</label>
            <el-input :id="`analysis-question-${index}`" v-model="question.text" type="textarea" :rows="2" :aria-label="`待确认问题 ${index + 1}`" />
            <el-input v-model="question.answer" type="textarea" :rows="2" :aria-label="`问题 ${index + 1} 的补充说明`" placeholder="填写已确认的信息或补充说明（可选）" />
          </div>
          <p v-if="!analysisDraft.questions.length" class="hint">本次分析没有提出待确认问题，仍请核对需求内容。</p>
        </section>
      </template>
      <template #footer>
        <div class="analysis-footer">
          <span class="hint">关闭后可通过“查看上次分析”继续编辑；离开页面后不保留。</span>
          <div class="analysis-footer-actions">
            <el-button @click="analysisDialogVisible = false">取消</el-button>
            <el-button :disabled="!analysisDraft || !canAdopt(analysisDraft.original)" @click="adoptAnalysis('original')">采用原版</el-button>
            <el-button type="primary" :disabled="!analysisDraft || !canAdopt(analysisDraft.optimized)" @click="adoptAnalysis('optimized')">采用优化版</el-button>
          </div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.back {
  margin-bottom: 14px;
}

.workbench-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  align-items: stretch;
  gap: 16px;
}

.step-rail {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 16px;
}

.step-item {
  padding: 10px 14px;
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
  min-width: 0;
  border-radius: var(--cg-radius) !important;
}

.requirement-card {
  display: flex;
  flex-direction: column;
}

.requirement-card :deep(.el-card__body) {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.requirement-form {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.description-item {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.description-item :deep(.el-form-item__content) {
  align-items: stretch;
  flex: 1;
}

.optimize-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.strategy-card :deep(.el-form-item) {
  margin-bottom: 16px;
}

.strategy-model-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.auto-review-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border-radius: var(--cg-radius-sm);
  background: var(--cg-surface-muted);
  font-size: 14px;
  color: var(--cg-text-secondary);
}

.requirement-field {
  width: 100%;
}

.requirement-overwrite-alert {
  margin-top: 8px;
}

.analysis-intro {
  margin: 0 0 16px;
  color: var(--cg-text-secondary);
}

.analysis-change-alert {
  margin-bottom: 16px;
}

.analysis-comparison {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.analysis-version {
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--cg-border);
  border-radius: var(--cg-radius-sm);
}

.analysis-version--optimized {
  border-color: #a7f3d0;
  background: #f0fdf9;
}

.analysis-version h3,
.analysis-questions h3 {
  margin: 0 0 8px;
  color: var(--cg-text);
  font-size: 15px;
}

.analysis-version > .hint {
  margin: 0 0 16px;
}

.analysis-version :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}

.analysis-validation {
  margin: 10px 0 0;
  color: var(--el-color-danger);
  font-size: 12px;
}

.analysis-questions {
  margin-top: 20px;
  padding: 16px;
  border: 1px solid #fed7aa;
  border-radius: var(--cg-radius-sm);
  background: #fffbeb;
}

.analysis-questions > .hint {
  line-height: 1.6;
}

.analysis-question {
  display: grid;
  gap: 8px;
  margin-top: 16px;
}

.analysis-question label {
  font-size: 13px;
  color: var(--cg-text-secondary);
}

.analysis-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.analysis-footer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.analysis-footer-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

:global(.requirement-analysis-dialog .el-dialog__body) {
  max-height: 70vh;
  overflow-y: auto;
}

@media (max-width: 800px) {
  .analysis-comparison {
    grid-template-columns: 1fr;
  }
}

.analysis-questions h3 .hint {
  margin-left: 8px;
}

.description-field {
  display: flex;
  flex: 1;
  flex-direction: column;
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
  display: flex;
  flex: 1;
  flex-direction: column;
  width: 100%;
  border: 1px dashed transparent;
  border-radius: var(--cg-radius-sm);
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.description-dropzone :deep(.el-textarea) {
  flex: 1;
}

.description-dropzone :deep(.el-textarea__inner) {
  height: 100%;
  min-height: 220px;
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
  min-height: 150px;
  padding: 12px;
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

.granularity-coverage {
  margin-top: 8px;
  color: var(--el-text-color-regular);
  font-size: 12px;
  line-height: 1.55;
}

.granularity-guidance {
  margin: 10px 0 0;
  color: var(--cg-text-muted);
  font-size: 12px;
  line-height: 1.6;
}

.dimensions {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  width: 100%;
}

.dimensions :deep(.el-checkbox) {
  min-width: 0;
  margin-right: 0;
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

.knowledge-source-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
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

.submit-bar {
  position: sticky;
  z-index: 5;
  bottom: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-top: 16px;
  padding: 14px 20px;
  border: 1px solid var(--cg-border);
  border-radius: var(--cg-radius);
  background: var(--cg-surface);
  box-shadow: 0 -4px 16px rgba(24, 24, 27, 0.04);
}

.summary-selection {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  font-size: 13px;
  color: var(--cg-text-secondary);
}

.summary-selection strong {
  color: var(--cg-text);
}

.submit-summary p {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.submit {
  flex-shrink: 0;
}

@media (max-width: 1200px) {
  .workbench-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .step-rail {
    grid-template-columns: 1fr;
    gap: 8px;
  }

  .step-desc {
    display: none;
  }

  .step-item {
    padding: 8px 12px;
  }

  .strategy-model-fields {
    grid-template-columns: 1fr;
    gap: 0;
  }

  .granularity-options {
    gap: 6px;
  }

  .granularity-card {
    min-height: auto;
    padding: 8px;
  }

  .granularity-pt-code,
  .granularity-coverage,
  .recommended-badge {
    display: none;
  }

  .granularity-badge-row {
    margin-bottom: 0;
  }

  .granularity-title-row {
    font-size: 14px;
  }

  .granularity-amount {
    font-size: 12px;
  }

  .submit-bar {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
    padding: 12px;
  }

  .submit {
    width: 100%;
  }
}
</style>
