<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  batchCreateModels,
  createModel,
  deleteModel,
  discoverModels,
  listModels,
  MODELS_UPDATED_EVENT,
  notifyModelsUpdated,
  pingModel,
  updateModel,
  type DiscoveredModelItem,
  type ModelConfig,
} from '../api/models'

interface AutocompleteSuggestion {
  value: string
  owned_by: string
}

interface BatchModelRow {
  id: string
  owned_by: string
  checked: boolean
  name: string
  is_default: boolean
}

const loading = ref(false)
const models = ref<ModelConfig[]>([])
const dialogVisible = ref(false)
const saving = ref(false)
const discovering = ref(false)
const pingingId = ref<number | null>(null)
const editingId = ref<number | null>(null)
const formDiscoveredModels = ref<DiscoveredModelItem[]>([])

const form = reactive({
  name: '',
  base_url: '',
  api_key: '',
  model_name: '',
  protocol: 'chat_completions' as 'chat_completions' | 'responses',
  is_default: false,
})

const batchDialogVisible = ref(false)
const batchDiscovering = ref(false)
const batchSubmitting = ref(false)
const batchRows = ref<BatchModelRow[]>([])
const batchForm = reactive({
  sourceModelId: null as number | null,
  base_url: '',
  api_key: '',
  protocol: 'chat_completions' as 'chat_completions' | 'responses',
  filterText: '',
  skipExisting: true,
})

function normalizeGatewayUrl(url: string): string {
  return (url || '').trim().replace(/\/+$/, '').toLowerCase()
}

const existingModelKeysForBatch = computed(() => {
  const normBase = normalizeGatewayUrl(batchForm.base_url)
  const keys = new Set<string>()
  if (!normBase) return keys
  for (const m of models.value) {
    if (normalizeGatewayUrl(m.base_url) === normBase) {
      keys.add(m.model_name.trim())
    }
  }
  return keys
})

function isRowExisting(modelId: string): boolean {
  return existingModelKeysForBatch.value.has(modelId.trim())
}

const filteredBatchRows = computed(() => {
  const q = batchForm.filterText.trim().toLowerCase()
  if (!q) return batchRows.value
  return batchRows.value.filter(
    (row) => row.id.toLowerCase().includes(q) || row.owned_by.toLowerCase().includes(q),
  )
})

const selectedBatchRows = computed(() =>
  batchRows.value.filter(
    (row) => row.checked && !(batchForm.skipExisting && isRowExisting(row.id)),
  ),
)

const importableFilteredRows = computed(() =>
  filteredBatchRows.value.filter((row) => !(batchForm.skipExisting && isRowExisting(row.id))),
)

function resetForm() {
  form.name = ''
  form.base_url = ''
  form.api_key = ''
  form.model_name = ''
  form.protocol = 'chat_completions'
  form.is_default = false
  editingId.value = null
  formDiscoveredModels.value = []
}

async function load() {
  loading.value = true
  try {
    models.value = await listModels()
  } catch (e) {
    ElMessage.error(`加载模型失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

function openCreate() {
  resetForm()
  dialogVisible.value = true
}

function openEdit(row: ModelConfig) {
  editingId.value = row.id
  form.name = row.name
  form.base_url = row.base_url
  form.api_key = ''
  form.model_name = row.model_name
  form.protocol = row.protocol || 'chat_completions'
  form.is_default = row.is_default
  formDiscoveredModels.value = []
  dialogVisible.value = true
}

async function handleDiscoverInForm() {
  if (!form.base_url.trim()) {
    ElMessage.warning('请先填写 Base URL')
    return
  }
  if (!editingId.value && !form.api_key.trim()) {
    ElMessage.warning('请先填写 API Key')
    return
  }

  discovering.value = true
  try {
    const res = await discoverModels({
      base_url: form.base_url.trim(),
      api_key: form.api_key.trim() || undefined,
      model_id: editingId.value ?? undefined,
    })
    formDiscoveredModels.value = res.models
    if (res.models.length === 0) {
      ElMessage.warning('网关未返回可用模型，请手动输入模型名')
      return
    }
    if (res.models.length === 1 && !form.model_name.trim()) {
      const onlyId = res.models[0].id
      form.model_name = onlyId
      if (!form.name.trim()) {
        form.name = onlyId
      }
    }
    ElMessage.success(`已获取 ${res.models.length} 个可用模型`)
  } catch (e) {
    ElMessage.error(`获取模型失败：${(e as Error).message}`)
  } finally {
    discovering.value = false
  }
}

function queryFormModels(
  queryString: string,
  cb: (results: AutocompleteSuggestion[]) => void,
) {
  const q = (queryString || '').trim().toLowerCase()
  const suggestions = formDiscoveredModels.value
    .filter((m) => !q || m.id.toLowerCase().includes(q) || m.owned_by.toLowerCase().includes(q))
    .slice(0, 100)
    .map((m) => ({ value: m.id, owned_by: m.owned_by }))
  cb(suggestions)
}

function handleSelectFormModel(item: Record<string, unknown>) {
  const selected = String(item.value || '').trim()
  if (selected && !form.name.trim()) {
    form.name = selected
  }
}

function applyDiscoveredToBatch(items: DiscoveredModelItem[]) {
  batchRows.value = items.map((item) => ({
    id: item.id,
    owned_by: item.owned_by,
    checked: false,
    name: item.id,
    is_default: false,
  }))
}

function openBatchDialog(preload?: {
  base_url: string
  api_key: string
  protocol: 'chat_completions' | 'responses'
  discovered: DiscoveredModelItem[]
}) {
  batchForm.sourceModelId = null
  batchForm.base_url = preload?.base_url ?? ''
  batchForm.api_key = preload?.api_key ?? ''
  batchForm.protocol = preload?.protocol ?? 'chat_completions'
  batchForm.filterText = ''
  batchForm.skipExisting = true
  applyDiscoveredToBatch(preload?.discovered ?? [])
  batchDialogVisible.value = true
}

function switchToBatchFromForm() {
  const snapshot = [...formDiscoveredModels.value]
  const baseUrl = form.base_url.trim()
  const apiKey = form.api_key.trim()
  const protocol = form.protocol
  dialogVisible.value = false
  openBatchDialog({
    base_url: baseUrl,
    api_key: apiKey,
    protocol,
    discovered: snapshot,
  })
}

function handleBatchSourceChange(modelId: number | null) {
  if (!modelId) {
    return
  }
  const target = models.value.find((m) => m.id === modelId)
  if (!target) return
  batchForm.base_url = target.base_url
  batchForm.protocol = target.protocol || 'chat_completions'
  batchForm.api_key = ''
  batchRows.value = []
}

async function handleBatchDiscover() {
  if (!batchForm.base_url.trim() && !batchForm.sourceModelId) {
    ElMessage.warning('请先填写 Base URL 或选择已有网关')
    return
  }
  if (!batchForm.sourceModelId && !batchForm.api_key.trim()) {
    ElMessage.warning('请先填写 API Key')
    return
  }

  batchDiscovering.value = true
  try {
    const res = await discoverModels({
      base_url: batchForm.base_url.trim() || undefined,
      api_key: batchForm.api_key.trim() || undefined,
      model_id: batchForm.sourceModelId ?? undefined,
    })
    applyDiscoveredToBatch(res.models)
    if (res.models.length === 0) {
      ElMessage.warning('网关未返回可用模型')
    } else {
      ElMessage.success(`已获取 ${res.models.length} 个可用模型`)
    }
  } catch (e) {
    ElMessage.error(`获取模型列表失败：${(e as Error).message}`)
  } finally {
    batchDiscovering.value = false
  }
}

function selectAllImportable() {
  for (const row of importableFilteredRows.value) {
    row.checked = true
  }
}

function clearBatchSelection() {
  for (const row of batchRows.value) {
    row.checked = false
    row.is_default = false
  }
}

function onToggleBatchRowChecked(row: BatchModelRow, checked: boolean) {
  row.checked = checked
  if (!checked) {
    row.is_default = false
  }
}

function onToggleBatchDefault(targetId: string, checked: boolean) {
  for (const row of batchRows.value) {
    row.is_default = checked && row.id === targetId
  }
}

async function submitBatchImport() {
  const chosen = selectedBatchRows.value
  if (chosen.length === 0) {
    ElMessage.warning('请至少勾选一个待导入模型')
    return
  }
  if (!batchForm.base_url.trim() && !batchForm.sourceModelId) {
    ElMessage.warning('请填写 Base URL')
    return
  }
  if (!batchForm.sourceModelId && !batchForm.api_key.trim()) {
    ElMessage.warning('请填写 API Key')
    return
  }

  batchSubmitting.value = true
  try {
    const res = await batchCreateModels({
      base_url: batchForm.base_url.trim() || undefined,
      api_key: batchForm.api_key.trim() || undefined,
      source_model_id: batchForm.sourceModelId ?? undefined,
      protocol: batchForm.protocol,
      skip_existing: batchForm.skipExisting,
      items: chosen.map((row) => ({
        name: row.name.trim() || row.id,
        model_name: row.id,
        is_default: row.is_default,
      })),
    })
    notifyModelsUpdated()
    batchDialogVisible.value = false
    await load()
    const skippedMsg = res.skipped.length ? `，跳过已存在 ${res.skipped.length} 个` : ''
    ElMessage.success(`成功导入 ${res.created.length} 个模型${skippedMsg}`)
  } catch (e) {
    ElMessage.error(`批量导入失败：${(e as Error).message}`)
  } finally {
    batchSubmitting.value = false
  }
}

async function submit() {
  if (!form.name.trim() || !form.base_url.trim() || !form.model_name.trim()) {
    ElMessage.warning('请填写名称、Base URL 和模型名')
    return
  }
  if (!editingId.value && !form.api_key.trim()) {
    ElMessage.warning('新建时请填写 API Key')
    return
  }

  saving.value = true
  try {
    if (editingId.value) {
      const body: Record<string, unknown> = {
        name: form.name.trim(),
        base_url: form.base_url.trim(),
        model_name: form.model_name.trim(),
        protocol: form.protocol,
        is_default: form.is_default,
      }
      if (form.api_key.trim()) {
        body.api_key = form.api_key.trim()
      }
      await updateModel(editingId.value, body)
      ElMessage.success('已更新模型')
    } else {
      await createModel({
        name: form.name.trim(),
        base_url: form.base_url.trim(),
        api_key: form.api_key.trim(),
        model_name: form.model_name.trim(),
        protocol: form.protocol,
        is_default: form.is_default,
      })
      ElMessage.success('已创建模型')
    }
    notifyModelsUpdated()
    dialogVisible.value = false
    await load()
  } catch (e) {
    ElMessage.error(`保存失败：${(e as Error).message}`)
  } finally {
    saving.value = false
  }
}

async function handlePing(row: ModelConfig) {
  pingingId.value = row.id
  try {
    const res = await pingModel(row.id)
    ElMessage.success(res.ok ? `连接成功：${res.content || 'ok'}` : '连接失败')
  } catch (e) {
    ElMessage.error(`测试连接失败：${(e as Error).message}`)
  } finally {
    pingingId.value = null
  }
}

async function handleDelete(row: ModelConfig) {
  try {
    await ElMessageBox.confirm(`确认删除模型「${row.name}」？`, '删除确认', {
      type: 'warning',
    })
    await deleteModel(row.id)
    notifyModelsUpdated()
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(`删除失败：${(e as Error).message}`)
  }
}

function onModelsUpdated() {
  void load()
}

onMounted(() => {
  window.addEventListener(MODELS_UPDATED_EVENT, onModelsUpdated)
  void load()
})

onUnmounted(() => {
  window.removeEventListener(MODELS_UPDATED_EVENT, onModelsUpdated)
})
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1 class="page-title">模型配置</h1>
        <p class="page-subtitle">管理 OpenAI 兼容网关与默认推理模型；系统只允许一个默认模型</p>
      </div>
      <div class="page-actions">
        <el-button @click="openBatchDialog()">批量获取模型</el-button>
        <el-button type="primary" @click="openCreate">新建模型</el-button>
      </div>
    </div>

    <el-table v-loading="loading" :data="models" stripe empty-text="暂无模型，先添加一个网关">
      <el-table-column prop="id" label="ID" width="70" />
      <el-table-column prop="name" label="名称" min-width="120" />
      <el-table-column prop="model_name" label="模型名" min-width="140" />
      <el-table-column prop="base_url" label="Base URL" min-width="200" show-overflow-tooltip />
      <el-table-column prop="api_key" label="API Key" width="120" />
      <el-table-column label="协议" width="135">
        <template #default="{ row }">
          <el-tag v-if="row.protocol === 'responses'" type="warning" size="small">Responses</el-tag>
          <el-tag v-else type="info" size="small">Chat Completions</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="默认" width="90">
        <template #default="{ row }">
          <el-tag v-if="row.is_default" type="success" size="small" effect="dark">默认</el-tag>
          <span v-else class="muted">否</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="260" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button
            link
            type="success"
            :loading="pingingId === row.id"
            @click="handlePing(row)"
          >
            测试连接
          </el-button>
          <el-button link type="danger" @click="handleDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑模型' : '新建模型'"
      width="560px"
      destroy-on-close
    >
      <el-form label-width="100px">
        <el-form-item label="名称" required>
          <el-input v-model="form.name" placeholder="如：DeepSeek / GPT（选择模型时留空将自动回填）" />
        </el-form-item>
        <el-form-item label="接口协议" required>
          <el-radio-group v-model="form.protocol">
            <el-radio value="chat_completions">Chat Completions (/v1/chat/completions)</el-radio>
            <el-radio value="responses">Responses API (/v1/responses)</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="Base URL" required>
          <el-input v-model="form.base_url" placeholder="https://api.example.com/v1" />
        </el-form-item>
        <el-form-item label="API Key" :required="!editingId">
          <el-input
            v-model="form.api_key"
            type="password"
            show-password
            :placeholder="editingId ? '留空则复用已保存密钥（支持直接获取模型）' : '请输入 API Key'"
          />
        </el-form-item>
        <el-form-item label="模型名" required>
          <div class="model-fetch-row">
            <el-autocomplete
              v-model="form.model_name"
              :fetch-suggestions="queryFormModels"
              clearable
              placeholder="如：deepseek-chat（可点击右侧自动获取）"
              class="model-autocomplete"
              @select="handleSelectFormModel"
            >
              <template #default="{ item }">
                <div class="suggestion-row">
                  <span class="suggestion-id">{{ item.value }}</span>
                  <span v-if="item.owned_by" class="suggestion-owner">{{ item.owned_by }}</span>
                </div>
              </template>
            </el-autocomplete>
            <el-button :loading="discovering" @click="handleDiscoverInForm">获取模型</el-button>
          </div>
          <div v-if="formDiscoveredModels.length > 0" class="discover-hint">
            <span>已获取 {{ formDiscoveredModels.length }} 个可用模型，点击输入框可搜索选择</span>
            <el-button
              v-if="!editingId && formDiscoveredModels.length > 1"
              link
              type="primary"
              size="small"
              @click="switchToBatchFromForm"
            >
              去批量勾选导入 →
            </el-button>
          </div>
        </el-form-item>
        <el-form-item label="设为默认">
          <el-switch v-model="form.is_default" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="batchDialogVisible"
      title="批量获取并导入模型"
      width="760px"
      destroy-on-close
    >
      <el-form label-width="105px" class="batch-form">
        <el-form-item v-if="models.length > 0" label="复用已有网关">
          <el-select
            v-model="batchForm.sourceModelId"
            clearable
            placeholder="可选：选择一个已有模型复用其地址与密钥"
            style="width: 100%"
            @change="handleBatchSourceChange"
          >
            <el-option
              v-for="item in models"
              :key="item.id"
              :label="`${item.name} (${item.base_url})`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="Base URL" required>
          <el-input v-model="batchForm.base_url" placeholder="https://api.example.com/v1" />
        </el-form-item>
        <el-form-item label="API Key" :required="!batchForm.sourceModelId">
          <el-input
            v-model="batchForm.api_key"
            type="password"
            show-password
            :placeholder="batchForm.sourceModelId ? '留空则复用所选网关已保存的 API Key' : '请输入 API Key'"
          />
        </el-form-item>
        <el-form-item label="接口协议" required>
          <div class="batch-protocol-row">
            <el-radio-group v-model="batchForm.protocol">
              <el-radio value="chat_completions">Chat Completions</el-radio>
              <el-radio value="responses">Responses API</el-radio>
            </el-radio-group>
            <el-button type="primary" plain :loading="batchDiscovering" @click="handleBatchDiscover">
              获取可用模型列表
            </el-button>
          </div>
        </el-form-item>
      </el-form>

      <div v-if="batchRows.length > 0" class="batch-results">
        <div class="batch-toolbar">
          <el-input
            v-model="batchForm.filterText"
            clearable
            placeholder="按模型 ID 或提供方筛选..."
            size="small"
            style="width: 240px"
          />
          <div class="batch-toolbar-actions">
            <el-checkbox v-model="batchForm.skipExisting" size="small">跳过已存在模型</el-checkbox>
            <el-button size="small" @click="selectAllImportable">全选筛选结果</el-button>
            <el-button size="small" @click="clearBatchSelection">清空选择</el-button>
            <span class="batch-count">
              共 {{ batchRows.length }} 个，已选 {{ selectedBatchRows.length }} 个
            </span>
          </div>
        </div>

        <el-table :data="filteredBatchRows" max-height="320" size="small" border>
          <el-table-column label="选择" width="56" align="center">
            <template #default="{ row }">
              <el-checkbox
                :model-value="row.checked"
                :disabled="batchForm.skipExisting && isRowExisting(row.id)"
                @change="(val: unknown) => onToggleBatchRowChecked(row, Boolean(val))"
              />
            </template>
          </el-table-column>
          <el-table-column label="模型 ID" min-width="230">
            <template #default="{ row }">
              <div class="batch-model-cell">
                <span class="batch-model-id">{{ row.id }}</span>
                <el-tag v-if="isRowExisting(row.id)" type="info" size="small">已存在</el-tag>
                <el-tag v-if="row.owned_by" size="small" effect="plain">{{ row.owned_by }}</el-tag>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="显示名称" min-width="180">
            <template #default="{ row }">
              <el-input
                v-model="row.name"
                size="small"
                :disabled="!row.checked || (batchForm.skipExisting && isRowExisting(row.id))"
                placeholder="显示名称"
              />
            </template>
          </el-table-column>
          <el-table-column label="设为默认" width="84" align="center">
            <template #default="{ row }">
              <el-checkbox
                :model-value="row.is_default"
                :disabled="!row.checked || (batchForm.skipExisting && isRowExisting(row.id))"
                @change="(val: unknown) => onToggleBatchDefault(row.id, Boolean(val))"
              />
            </template>
          </el-table-column>
        </el-table>
      </div>
      <el-empty
        v-else
        description="填写网关信息后点击「获取可用模型列表」，即可批量勾选导入"
        :image-size="64"
      />

      <template #footer>
        <el-button @click="batchDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="batchSubmitting"
          :disabled="selectedBatchRows.length === 0"
          @click="submitBatchImport"
        >
          批量导入（{{ selectedBatchRows.length }}）
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.muted {
  color: var(--cg-text-muted);
}

.page-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}

.model-fetch-row {
  display: flex;
  gap: 8px;
  width: 100%;
  align-items: center;
}

.model-autocomplete {
  flex: 1;
}

.suggestion-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.suggestion-id {
  overflow: hidden;
  text-overflow: ellipsis;
}

.suggestion-owner {
  color: var(--cg-text-muted);
  font-size: 12px;
  flex-shrink: 0;
}

.discover-hint {
  margin-top: 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.batch-form {
  margin-bottom: 12px;
}

.batch-protocol-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
  gap: 12px;
}

.batch-results {
  margin-top: 8px;
}

.batch-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.batch-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.batch-count {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.batch-model-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.batch-model-id {
  font-family: monospace;
  font-size: 12px;
}
</style>
