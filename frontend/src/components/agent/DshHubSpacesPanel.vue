<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument, Plus, Refresh } from '@element-plus/icons-vue'
import {
  bindDshHubSpace,
  createDshHubSpace,
  createDshHubSpaceKey,
  deleteDshHubSpace,
  getDshHubSettings,
  getDshHubSpaceModels,
  listDshHubSpaceKeys,
  listDshHubSpaces,
  refreshDshHubSpace,
  retryDshHubSpace,
  revokeDshHubSpaceKey,
  setDshHubSpaceDefaultModel,
  testDshHubSettings,
  updateDshHubSettings,
  type DshHubKeyItem,
  type DshHubSettings,
  type DshHubSpaceItem,
  type DshHubSpaceModels,
} from '../../api/dshhub'
import { listModels, type ModelConfig } from '../../api/models'
import { useProjectStore } from '../../projectStore'
import { copyText } from '../../utils/clipboard'

const emit = defineEmits<{
  bound: []
}>()

const projectStore = useProjectStore()

const MODULE_OPTIONS = [
  { key: 'global', label: '默认全局 Agent (global)' },
  { key: 'requirement_analysis', label: '需求分析 Agent (requirement_analysis)' },
  { key: 'case_generation', label: '方案用例生成 Agent (case_generation)' },
]

// Global DshHub connection settings
const settings = ref<DshHubSettings | null>(null)
const settingsForm = reactive({
  console_url: '',
  management_token: '',
  default_image: '',
})
const savingSettings = ref(false)
const testingSettings = ref(false)

// Spaces list & auto polling
const loading = ref(false)
const syncing = ref(false)
const spaces = ref<DshHubSpaceItem[]>([])
const casegenModels = ref<ModelConfig[]>([])
let pollTimer: number | null = null

// Create space drawer
const createDrawer = ref(false)
const creating = ref(false)
const showAdvanced = ref(false)
const createForm = reactive({
  name: '',
  slug: '',
  image: '',
  key_label: 'casegen',
  cpus: undefined as number | undefined,
  memory_mb: undefined as number | undefined,
  disk_mb: undefined as number | undefined,
  model_mode: 'default' as 'default' | 'model_config' | 'custom',
  model_config_id: null as number | null,
  custom_provider: 'custom' as 'deepseek' | 'custom',
  custom_protocol: 'openai' as 'anthropic' | 'openai',
  custom_base_url: '',
  custom_model: '',
  custom_credential_ref: 'CASEGEN_MODEL_KEY',
  custom_api_key: '',
  auto_bind: false,
  bind_scope: 'global',
  bind_module_key: 'requirement_analysis',
})

// Bind dialog
const bindDialog = ref(false)
const binding = ref(false)
const activeBindSpace = ref<DshHubSpaceItem | null>(null)
const bindForm = reactive({
  scope: 'global',
  module_key: 'requirement_analysis',
})

// Data keys drawer
const keysDrawer = ref(false)
const keysLoading = ref(false)
const creatingKey = ref(false)
const activeKeySpace = ref<DshHubSpaceItem | null>(null)
const spaceKeys = ref<DshHubKeyItem[]>([])
const newKeyLabel = ref('extra')
const newKeySetDefault = ref(true)
const latestPlainToken = ref('')

// Instance model config dialog (via dsh-webapi GET /models & PUT /models/default)
const modelDialog = ref(false)
const modelLoading = ref(false)
const modelSaving = ref(false)
const activeModelSpace = ref<DshHubSpaceItem | null>(null)
const spaceModelsInfo = ref<DshHubSpaceModels | null>(null)
const modelForm = reactive({
  selectedModelRef: '',
  syncBoundConfigs: true,
})

function statusTagType(status: string): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'ready') return 'success'
  if (status === 'pending' || status === 'provisioning') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    pending: '排队中 (pending)',
    provisioning: '创建中 (provisioning)',
    ready: '已就绪 (ready)',
    failed: '创建失败 (failed)',
    deleting: '删除中',
  }
  return map[status] || status
}

function modelSummaryText(row: DshHubSpaceItem): string {
  const m = row.model_summary || {}
  const modelName = String(m.model || '').trim()
  const proto = String(m.protocol || '').trim()
  if (modelName) return proto ? `${modelName} (${proto})` : modelName
  if (row.model_source) return row.model_source
  return '镜像默认模型'
}

function schedulePolling() {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
  const active = spaces.value.filter((s) => s.status === 'pending' || s.status === 'provisioning')
  if (!active.length) return
  pollTimer = window.setTimeout(async () => {
    for (const item of active) {
      try {
        const updated = await refreshDshHubSpace(item.id)
        const idx = spaces.value.findIndex((s) => s.id === item.id)
        if (idx !== -1) spaces.value[idx] = updated
      } catch {
        // Silent retry on next tick
      }
    }
    schedulePolling()
  }, 3000)
}

async function loadSettings() {
  const data = await getDshHubSettings()
  settings.value = data
  settingsForm.console_url = data.console_url
  settingsForm.management_token = ''
  settingsForm.default_image = data.default_image
}

async function loadSpaces(sync = false) {
  if (sync) syncing.value = true
  else loading.value = true
  try {
    spaces.value = await listDshHubSpaces(sync)
    schedulePolling()
    if (sync) ElMessage.success('已与 DshHub 远端同步状态')
  } catch (e) {
    ElMessage.error((e as Error).message || '加载 DshHub 实例列表失败')
  } finally {
    loading.value = false
    syncing.value = false
  }
}

async function saveSettings() {
  savingSettings.value = true
  try {
    const saved = await updateDshHubSettings({
      console_url: settingsForm.console_url.trim(),
      management_token: settingsForm.management_token.trim() || undefined,
      default_image: settingsForm.default_image.trim(),
    })
    settings.value = saved
    settingsForm.management_token = ''
    ElMessage.success('DshHub 连接配置已保存')
  } catch (e) {
    ElMessage.error((e as Error).message || '保存配置失败')
  } finally {
    savingSettings.value = false
  }
}

async function testConnection() {
  testingSettings.value = true
  try {
    const res = await testDshHubSettings()
    if (res.ok) ElMessage.success(res.message)
    else ElMessage.warning(res.message)
  } catch (e) {
    ElMessage.error((e as Error).message || '连接测试失败')
  } finally {
    testingSettings.value = false
  }
}

async function openCreateDrawer() {
  createForm.name = ''
  createForm.slug = ''
  createForm.image = ''
  createForm.key_label = 'casegen'
  createForm.cpus = undefined
  createForm.memory_mb = undefined
  createForm.disk_mb = undefined
  createForm.model_mode = 'default'
  createForm.model_config_id = null
  createForm.custom_provider = 'custom'
  createForm.custom_protocol = 'openai'
  createForm.custom_base_url = ''
  createForm.custom_model = ''
  createForm.custom_credential_ref = 'CASEGEN_MODEL_KEY'
  createForm.custom_api_key = ''
  createForm.auto_bind = false
  createForm.bind_scope = 'global'
  createForm.bind_module_key = 'requirement_analysis'
  showAdvanced.value = false
  createDrawer.value = true
  if (!casegenModels.value.length) {
    casegenModels.value = await listModels().catch(() => [])
  }
}

async function submitCreate() {
  if (!createForm.name.trim()) {
    ElMessage.warning('请填写实例名称')
    return
  }
  creating.value = true
  try {
    const limits =
      createForm.cpus || createForm.memory_mb || createForm.disk_mb
        ? {
            cpus: createForm.cpus,
            memory_mb: createForm.memory_mb,
            disk_mb: createForm.disk_mb,
          }
        : undefined
    const bindProjectId =
      createForm.auto_bind && createForm.bind_scope !== 'global'
        ? Number(createForm.bind_scope)
        : null

    await createDshHubSpace({
      name: createForm.name.trim(),
      slug: createForm.slug.trim() || undefined,
      image: createForm.image.trim() || undefined,
      key_label: createForm.key_label.trim() || 'casegen',
      limits,
      model_mode: createForm.model_mode,
      model_config_id: createForm.model_mode === 'model_config' ? createForm.model_config_id : null,
      custom_model:
        createForm.model_mode === 'custom'
          ? {
              provider: createForm.custom_provider,
              protocol: createForm.custom_protocol,
              base_url: createForm.custom_base_url.trim() || undefined,
              model: createForm.custom_model.trim(),
              credential_ref: createForm.custom_credential_ref.trim() || 'CASEGEN_MODEL_KEY',
              api_key: createForm.custom_api_key.trim(),
            }
          : undefined,
      bind_project_id: bindProjectId,
      bind_module_key: createForm.auto_bind ? createForm.bind_module_key : null,
    })
    ElMessage.success('已提交创建请求（202），正在自动轮询容器就绪状态')
    createDrawer.value = false
    await loadSpaces(false)
    if (createForm.auto_bind) emit('bound')
  } catch (e) {
    ElMessage.error((e as Error).message || '创建 DshHub 实例失败')
  } finally {
    creating.value = false
  }
}

async function handleRefreshOne(row: DshHubSpaceItem) {
  try {
    const updated = await refreshDshHubSpace(row.id)
    const idx = spaces.value.findIndex((s) => s.id === row.id)
    if (idx !== -1) spaces.value[idx] = updated
    schedulePolling()
    ElMessage.success(`当前状态：${statusLabel(updated.status)}`)
  } catch (e) {
    ElMessage.error((e as Error).message || '刷新失败')
  }
}

async function handleRetry(row: DshHubSpaceItem) {
  try {
    const updated = await retryDshHubSpace(row.id)
    const idx = spaces.value.findIndex((s) => s.id === row.id)
    if (idx !== -1) spaces.value[idx] = updated
    schedulePolling()
    ElMessage.success('已提交重试，正在重新创建容器')
  } catch (e) {
    ElMessage.error((e as Error).message || '重试失败')
  }
}

async function handleDelete(row: DshHubSpaceItem) {
  const bindHint = row.bindings.length
    ? `该实例当前绑定了 ${row.bindings.length} 个 Agent 配置，删除后将同步解绑并恢复上级继承。`
    : ''
  try {
    await ElMessageBox.confirm(
      `确认删除 DshHub 实例「${row.name}（${row.slug}）」？将同步销毁容器与数据卷，不可撤销。${bindHint}`,
      '删除 DshHub 实例',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteDshHubSpace(row.id)
    ElMessage.success('实例已删除')
    await loadSpaces(false)
    emit('bound')
  } catch (e) {
    ElMessage.error((e as Error).message || '删除失败')
  }
}

function openBindDialog(row: DshHubSpaceItem) {
  activeBindSpace.value = row
  bindForm.scope = 'global'
  bindForm.module_key = 'requirement_analysis'
  bindDialog.value = true
}

async function submitBind() {
  if (!activeBindSpace.value) return
  binding.value = true
  try {
    const pid = bindForm.scope === 'global' ? null : Number(bindForm.scope)
    const res = await bindDshHubSpace(activeBindSpace.value.id, {
      project_id: pid,
      module_key: bindForm.module_key,
    })
    ElMessage.success(res.message)
    bindDialog.value = false
    const idx = spaces.value.findIndex((s) => s.id === res.space.id)
    if (idx !== -1) spaces.value[idx] = res.space
    emit('bound')
  } catch (e) {
    ElMessage.error((e as Error).message || '绑定失败')
  } finally {
    binding.value = false
  }
}

async function openKeysDrawer(row: DshHubSpaceItem) {
  activeKeySpace.value = row
  latestPlainToken.value = ''
  newKeyLabel.value = 'extra'
  newKeySetDefault.value = !row.has_data_token
  keysDrawer.value = true
  await loadKeys(row.id)
}

async function loadKeys(spaceId: number) {
  keysLoading.value = true
  try {
    spaceKeys.value = await listDshHubSpaceKeys(spaceId)
  } catch (e) {
    ElMessage.error((e as Error).message || '加载数据令牌失败')
  } finally {
    keysLoading.value = false
  }
}

async function handleCreateKey() {
  if (!activeKeySpace.value) return
  creatingKey.value = true
  try {
    const res = await createDshHubSpaceKey(activeKeySpace.value.id, {
      label: newKeyLabel.value.trim() || 'extra',
      set_as_default: newKeySetDefault.value,
    })
    latestPlainToken.value = res.token
    ElMessage.success(
      res.updated_bindings > 0
        ? `新令牌已签发，并已同步更新 ${res.updated_bindings} 个已绑定的 Agent 配置`
        : '新数据令牌已签发（明文仅展示本次，请及时保存）',
    )
    await loadKeys(activeKeySpace.value.id)
    await loadSpaces(false)
  } catch (e) {
    ElMessage.error((e as Error).message || '追加令牌失败')
  } finally {
    creatingKey.value = false
  }
}

async function handleRevokeKey(keyItem: DshHubKeyItem) {
  if (!activeKeySpace.value) return
  try {
    await ElMessageBox.confirm(`确认吊销数据令牌「${keyItem.label || keyItem.prefix}」？`, '吊销令牌', {
      type: 'warning',
      confirmButtonText: '确认吊销',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await revokeDshHubSpaceKey(activeKeySpace.value.id, keyItem.id)
    ElMessage.success('令牌已吊销（网关租约缓存最多 8 秒后彻底失效）')
    await loadKeys(activeKeySpace.value.id)
  } catch (e) {
    ElMessage.error((e as Error).message || '吊销失败')
  }
}

async function copyEndpoint(text: string) {
  await copyText(text)
  ElMessage.success('已复制')
}

async function openModelDialog(row: DshHubSpaceItem) {
  activeModelSpace.value = row
  spaceModelsInfo.value = null
  modelForm.selectedModelRef = ''
  modelForm.syncBoundConfigs = true
  modelDialog.value = true
  await loadSpaceModels(row.id)
}

async function loadSpaceModels(spaceId: number) {
  modelLoading.value = true
  try {
    const info = await getDshHubSpaceModels(spaceId)
    spaceModelsInfo.value = info
    modelForm.selectedModelRef = info.default_model || info.models[0]?.model_ref || ''
  } catch (e) {
    ElMessage.error((e as Error).message || '拉取实例模型列表失败')
  } finally {
    modelLoading.value = false
  }
}

async function submitDefaultModel() {
  if (!activeModelSpace.value) return
  const chosen = modelForm.selectedModelRef.trim()
  if (!chosen) {
    ElMessage.warning('请选择或输入要切换的默认模型')
    return
  }
  const hit = spaceModelsInfo.value?.models.find((m) => m.model_ref === chosen || m.id === chosen)
  modelSaving.value = true
  try {
    const res = await setDshHubSpaceDefaultModel(activeModelSpace.value.id, {
      provider: hit?.provider || undefined,
      model: hit?.id || chosen,
      sync_bound_configs: modelForm.syncBoundConfigs,
    })
    ElMessage.success(res.message)
    modelDialog.value = false
    await loadSpaces(false)
    if (res.updated_bindings > 0) emit('bound')
  } catch (e) {
    ElMessage.error((e as Error).message || '切换实例默认模型失败')
  } finally {
    modelSaving.value = false
  }
}

onMounted(async () => {
  await loadSettings().catch(() => null)
  await loadSpaces(false)
})

onUnmounted(() => {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
})
</script>

<template>
  <div class="dh-wrap">
    <el-card shadow="never" class="dh-settings-card">
      <div class="dh-settings-head">
        <div>
          <h3 class="dh-section-title">DshHub 控制台接入配置（全局）</h3>
          <p class="dh-section-desc">
            填写 DshHub 控制台地址与管理令牌（<code>dshm_</code>），用于动态创建/管理容器化 Agent 服务空间。
          </p>
        </div>
        <div class="dh-settings-actions">
          <el-button size="small" :loading="testingSettings" @click="testConnection">测试连接</el-button>
          <el-button size="small" type="primary" :loading="savingSettings" @click="saveSettings">保存连接</el-button>
        </div>
      </div>

      <el-form label-position="top">
        <el-row :gutter="12">
          <el-col :span="9">
            <el-form-item label="DshHub Console URL">
              <el-input v-model="settingsForm.console_url" placeholder="https://console.example.com" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item
              :label="`管理令牌 (dshm_)${settings?.has_management_token ? ` · 已配置 (${settings.management_token_prefix}…)` : ''}`"
            >
              <el-input
                v-model="settingsForm.management_token"
                type="password"
                show-password
                placeholder="留空保持已存令牌不变"
              />
            </el-form-item>
          </el-col>
          <el-col :span="7">
            <el-form-item label="默认实例镜像（可选）">
              <el-input v-model="settingsForm.default_image" placeholder="留空使用 DshHub 默认镜像" />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>
    </el-card>

    <el-card shadow="never">
      <div class="dh-table-head">
        <div>
          <h3 class="dh-section-title">动态托管的 DshHub Agent 实例（{{ spaces.length }}）</h3>
          <p class="dh-section-desc">
            新建实例时会自动持久化一次性 <code>dshk_</code> 数据令牌，就绪后可一键绑定到任意项目/模块的 Agent 配置。
          </p>
        </div>
        <div class="dh-table-actions">
          <el-button :icon="Refresh" :loading="syncing" @click="loadSpaces(true)">从 DshHub 同步</el-button>
          <el-button type="primary" :icon="Plus" @click="openCreateDrawer">动态创建 Agent 实例</el-button>
        </div>
      </div>

      <el-table v-loading="loading" :data="spaces" row-key="id" empty-text="暂无 DshHub 动态实例，点击右上角创建或同步">
        <el-table-column label="实例名称 / Slug" min-width="180">
          <template #default="{ row }">
            <div class="dh-name">{{ row.name }}</div>
            <div class="dh-sub font-mono">{{ row.slug || row.remote_space_id }}</div>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="160">
          <template #default="{ row }">
            <el-tooltip v-if="row.last_error" :content="row.last_error" placement="top">
              <el-tag :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
            </el-tooltip>
            <el-tag v-else :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
            <div v-if="row.instance_status" class="dh-sub">容器：{{ row.instance_status }}</div>
          </template>
        </el-table-column>

        <el-table-column label="数据面 API 地址" min-width="230" show-overflow-tooltip>
          <template #default="{ row }">
            <div class="dh-endpoint-row">
              <span class="font-mono">{{ row.endpoint_url || row.base_url || '-' }}</span>
              <el-button
                v-if="row.endpoint_url"
                link
                size="small"
                :icon="CopyDocument"
                @click="copyEndpoint(row.endpoint_url)"
              />
            </div>
            <div class="dh-sub font-mono">
              令牌：{{ row.has_data_token ? `${row.data_token_prefix}…` : '未保存本地令牌（需追加）' }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="模型配置" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="font-mono">{{ modelSummaryText(row) }}</span>
          </template>
        </el-table-column>

        <el-table-column label="已绑定到 Agent 配置" min-width="180">
          <template #default="{ row }">
            <div v-if="row.bindings.length" class="dh-bind-tags">
              <el-tag v-for="b in row.bindings" :key="b.agent_config_id" size="small" effect="plain" type="success">
                {{ b.project_name ? `${b.project_name}` : '系统全局' }} · {{ b.module_key }}
              </el-tag>
            </div>
            <span v-else class="dh-sub">未绑定</span>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="320" fixed="right">
          <template #default="{ row }">
            <el-button
              link
              type="primary"
              :disabled="!row.endpoint_url || !row.has_data_token"
              @click="openModelDialog(row)"
            >
              配置模型
            </el-button>
            <el-button
              link
              type="primary"
              :disabled="!row.endpoint_url || !row.has_data_token"
              @click="openBindDialog(row)"
            >
              一键绑定
            </el-button>
            <el-button link type="primary" @click="openKeysDrawer(row)">令牌管理</el-button>
            <el-button link @click="handleRefreshOne(row)">刷新</el-button>
            <el-button v-if="row.status === 'failed'" link type="warning" @click="handleRetry(row)">重试</el-button>
            <el-button link type="danger" @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- Create Space Drawer -->
    <el-drawer v-model="createDrawer" title="动态创建 DshHub Agent 实例" size="min(680px, 92vw)" destroy-on-close>
      <el-form label-position="top">
        <el-row :gutter="12">
          <el-col :span="14">
            <el-form-item label="实例名称" required>
              <el-input v-model="createForm.name" placeholder="如 需求分析助手-交易组" />
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item label="子域名 Slug（可选，留空自动派生）">
              <el-input v-model="createForm.slug" class="font-mono" placeholder="仅小写字母/数字/连字符" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-divider content-position="left">模型配置（创建时写入容器，运行时不可动态切换）</el-divider>

        <el-form-item>
          <el-radio-group v-model="createForm.model_mode">
            <el-radio-button value="default">使用 DshHub 镜像默认模型</el-radio-button>
            <el-radio-button value="model_config">导入 CaseGen 模型配置</el-radio-button>
            <el-radio-button value="custom">手动填写</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="createForm.model_mode === 'model_config'" label="选择已有模型配置">
          <el-select v-model="createForm.model_config_id" filterable placeholder="选择模型" style="width: 100%">
            <el-option
              v-for="m in casegenModels"
              :key="m.id"
              :label="`${m.name} (${m.model_name})`"
              :value="m.id"
            />
          </el-select>
        </el-form-item>

        <template v-if="createForm.model_mode === 'custom'">
          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="Provider">
                <el-select v-model="createForm.custom_provider" style="width: 100%">
                  <el-option label="custom（内网/第三方网关）" value="custom" />
                  <el-option label="deepseek（官方端点）" value="deepseek" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="协议 (Protocol)">
                <el-select v-model="createForm.custom_protocol" style="width: 100%">
                  <el-option label="OpenAI Chat Completions (openai)" value="openai" />
                  <el-option label="Anthropic Messages (anthropic)" value="anthropic" />
                </el-select>
              </el-form-item>
            </el-col>
          </el-row>
          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="模型端点 Base URL">
                <el-input v-model="createForm.custom_base_url" placeholder="http://10.0.0.8:8000/v1" />
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="模型名称 (model)" required>
                <el-input v-model="createForm.custom_model" placeholder="qwen3-32b / deepseek-chat" />
              </el-form-item>
            </el-col>
          </el-row>
          <el-form-item label="模型 API Key（8-512 字符）" required>
            <el-input v-model="createForm.custom_api_key" type="password" show-password />
          </el-form-item>
        </template>

        <el-divider content-position="left">自动绑定到 Agent 配置（可选）</el-divider>

        <el-form-item label="创建成功后立即绑定到指定作用域与模块">
          <el-switch v-model="createForm.auto_bind" />
        </el-form-item>
        <el-row v-if="createForm.auto_bind" :gutter="12">
          <el-col :span="12">
            <el-form-item label="目标作用域">
              <el-select v-model="createForm.bind_scope" style="width: 100%">
                <el-option label="系统全局默认" value="global" />
                <el-option
                  v-for="p in projectStore.state.projects"
                  :key="p.id"
                  :label="`项目 · ${p.name}`"
                  :value="String(p.id)"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="目标模块">
              <el-select v-model="createForm.bind_module_key" style="width: 100%">
                <el-option v-for="m in MODULE_OPTIONS" :key="m.key" :label="m.label" :value="m.key" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>

        <el-button link type="primary" style="margin-bottom: 8px" @click="showAdvanced = !showAdvanced">
          {{ showAdvanced ? '收起高级选项（镜像 / 资源配额）' : '展开高级选项（镜像 / 资源配额）' }}
        </el-button>
        <template v-if="showAdvanced">
          <el-form-item label="覆盖镜像（可选）">
            <el-input v-model="createForm.image" placeholder="留空使用 DshHub 默认带 dsh-web-service 的镜像" />
          </el-form-item>
          <el-row :gutter="12">
            <el-col :span="8">
              <el-form-item label="CPU 核数">
                <el-input-number v-model="createForm.cpus" :min="1" :max="64" placeholder="默认" style="width: 100%" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="内存 (MB)">
                <el-input-number v-model="createForm.memory_mb" :min="128" :max="262144" placeholder="默认" style="width: 100%" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="磁盘 (MB)">
                <el-input-number v-model="createForm.disk_mb" :min="512" :max="1048576" placeholder="默认" style="width: 100%" />
              </el-form-item>
            </el-col>
          </el-row>
        </template>

        <div class="dh-drawer-footer">
          <el-button @click="createDrawer = false">取消</el-button>
          <el-button type="primary" :loading="creating" @click="submitCreate">提交创建</el-button>
        </div>
      </el-form>
    </el-drawer>

    <!-- Bind to AgentConfig Dialog -->
    <el-dialog
      v-model="bindDialog"
      :title="`一键绑定到 Agent 配置 · ${activeBindSpace?.name || ''}`"
      width="480px"
    >
      <el-form label-position="top">
        <el-form-item label="目标作用域">
          <el-select v-model="bindForm.scope" style="width: 100%">
            <el-option label="系统全局默认" value="global" />
            <el-option
              v-for="p in projectStore.state.projects"
              :key="p.id"
              :label="`项目 · ${p.name}`"
              :value="String(p.id)"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="目标模块">
          <el-select v-model="bindForm.module_key" style="width: 100%">
            <el-option v-for="m in MODULE_OPTIONS" :key="m.key" :label="m.label" :value="m.key" />
          </el-select>
        </el-form-item>
        <p class="dh-section-desc">
          将自动写入该实例的 <code>{{ activeBindSpace?.endpoint_url }}</code> 与本地保存的 <code>dshk_</code> 数据令牌。
        </p>
      </el-form>
      <template #footer>
        <el-button @click="bindDialog = false">取消</el-button>
        <el-button type="primary" :loading="binding" @click="submitBind">确认绑定</el-button>
      </template>
    </el-dialog>

    <!-- Configure Instance Default Model Dialog (dsh-webapi) -->
    <el-dialog
      v-model="modelDialog"
      :title="`配置实例模型 · ${activeModelSpace?.name || ''}`"
      width="560px"
    >
      <div v-loading="modelLoading">
        <div v-if="spaceModelsInfo" class="dh-model-meta">
          <div class="dh-model-meta-row">
            <span class="dh-sub">数据面地址：</span>
            <code class="font-mono">{{ spaceModelsInfo.endpoint_url }}</code>
          </div>
          <div class="dh-model-meta-row">
            <span class="dh-sub">当前默认模型：</span>
            <el-tag size="small" type="success" effect="plain" class="font-mono">
              {{ spaceModelsInfo.default_model || '(未设置)' }}
            </el-tag>
            <el-tag v-if="spaceModelsInfo.system_status?.version" size="small" type="info" effect="plain">
              dsh-web-service v{{ spaceModelsInfo.system_status.version }}
            </el-tag>
          </div>
          <div v-if="spaceModelsInfo.providers.length" class="dh-model-meta-row">
            <span class="dh-sub">已注册 Providers：</span>
            <el-tag
              v-for="p in spaceModelsInfo.providers"
              :key="p.id || p.name"
              size="small"
              effect="plain"
            >
              {{ p.name || p.id }}
            </el-tag>
          </div>
        </div>

        <el-form label-position="top" style="margin-top: 12px">
          <el-form-item label="选择新的默认模型（调用 PUT /api/v1/models/default）" required>
            <el-select
              v-model="modelForm.selectedModelRef"
              filterable
              allow-create
              default-first-option
              placeholder="从实例已注册模型中选择或输入 provider/model"
              style="width: 100%"
            >
              <el-option
                v-for="m in spaceModelsInfo?.models ?? []"
                :key="m.model_ref"
                :label="`${m.model_ref}${m.name && m.name !== m.id ? ` (${m.name})` : ''}${m.is_default ? ' · 当前默认' : ''}`"
                :value="m.model_ref"
              />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-checkbox v-model="modelForm.syncBoundConfigs">
              同步更新所有已绑定该实例的 Agent 配置的「默认模型」
            </el-checkbox>
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button
          v-if="activeModelSpace"
          :loading="modelLoading"
          @click="loadSpaceModels(activeModelSpace.id)"
        >
          重新拉取
        </el-button>
        <el-button @click="modelDialog = false">取消</el-button>
        <el-button type="primary" :loading="modelSaving" @click="submitDefaultModel">保存默认模型</el-button>
      </template>
    </el-dialog>

    <!-- Data Keys Drawer -->
    <el-drawer
      v-model="keysDrawer"
      :title="`数据令牌管理 (dshk_) · ${activeKeySpace?.name || ''}`"
      size="min(640px, 92vw)"
      destroy-on-close
    >
      <div class="dh-key-create">
        <el-input v-model="newKeyLabel" placeholder="令牌标签，如 prod / qa" style="width: 200px" />
        <el-checkbox v-model="newKeySetDefault">设为 CaseGen 默认令牌（同步更新已绑定配置）</el-checkbox>
        <el-button type="primary" :loading="creatingKey" @click="handleCreateKey">追加令牌</el-button>
      </div>

      <el-alert
        v-if="latestPlainToken"
        type="warning"
        :closable="false"
        style="margin-bottom: 14px"
        title="新签发的数据令牌明文仅展示这一次，请立即复制保存："
      >
        <div class="dh-plain-token">
          <code class="font-mono">{{ latestPlainToken }}</code>
          <el-button size="small" :icon="CopyDocument" @click="copyEndpoint(latestPlainToken)">复制</el-button>
        </div>
      </el-alert>

      <el-table v-loading="keysLoading" :data="spaceKeys" row-key="id" empty-text="暂无数据令牌">
        <el-table-column prop="label" label="标签" width="120" />
        <el-table-column prop="prefix" label="前缀" min-width="140">
          <template #default="{ row }"><span class="font-mono">{{ row.prefix }}…</span></template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.revoked_at ? 'info' : 'success'" size="small">
              {{ row.revoked_at ? '已吊销' : '有效' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button v-if="!row.revoked_at" link type="danger" @click="handleRevokeKey(row)">吊销</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-drawer>
  </div>
</template>

<style scoped>
.dh-wrap {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.dh-settings-head,
.dh-table-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.dh-section-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
}

.dh-section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.dh-settings-actions,
.dh-table-actions {
  display: flex;
  gap: 8px;
}

.dh-name {
  font-weight: 600;
}

.dh-sub {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.dh-endpoint-row {
  display: flex;
  align-items: center;
  gap: 4px;
}

.dh-bind-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.dh-drawer-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--cg-border);
}

.dh-key-create {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.dh-plain-token {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 6px;
  word-break: break-all;
}

.dh-model-meta {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--cg-border);
  border-radius: 8px;
  background: var(--cg-surface-muted);
}

.dh-model-meta-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
}
</style>
