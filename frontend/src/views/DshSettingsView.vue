<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Connection, RefreshLeft, Check } from '@element-plus/icons-vue'
import {
  getDshSettings,
  resetDshSettings,
  testDshConnection,
  updateDshSettings,
  type DshConnectionTestResult,
  type DshSettings,
  type SettingSource,
} from '../api/dshSettings'
import { formatDateTime } from '../utils/datetime'

const loading = ref(false)
const saving = ref(false)
const resetting = ref(false)
const testing = ref(false)
const settings = ref<DshSettings | null>(null)
const probeResult = ref<DshConnectionTestResult | null>(null)
const catalogExpanded = ref(false)

const form = reactive({
  dsh_base_url: 'http://127.0.0.1:31800/api/v1',
  dsh_api_token: '',
  clear_dsh_api_token: false,
  agent_enabled: true,
  agent_preset: '',
  agent_first_token_timeout_sec: 600,
  agent_stall_timeout_sec: 300,
})

function syncForm(data: DshSettings) {
  settings.value = data
  form.dsh_base_url = data.dsh_base_url
  form.dsh_api_token = ''
  form.clear_dsh_api_token = false
  form.agent_enabled = data.agent_enabled
  form.agent_preset = data.agent_preset
  form.agent_first_token_timeout_sec = data.agent_first_token_timeout_sec
  form.agent_stall_timeout_sec = data.agent_stall_timeout_sec
}

function sourceLabel(key: string): string {
  const source: SettingSource | undefined = settings.value?.sources?.[key]
  if (source === 'database') return '页面配置'
  if (source === 'env') return '环境变量'
  return '默认值'
}

function sourceClass(key: string): string {
  const source: SettingSource | undefined = settings.value?.sources?.[key]
  if (source === 'database') return 'source-pill--db'
  if (source === 'env') return 'source-pill--env'
  return 'source-pill--default'
}

const isDirty = computed(() => {
  const current = settings.value
  if (!current) return false
  return (
    form.dsh_base_url.trim().replace(/\/+$/, '') !== current.dsh_base_url
    || Boolean(form.dsh_api_token.trim())
    || form.clear_dsh_api_token
    || form.agent_enabled !== current.agent_enabled
    || form.agent_preset.trim() !== current.agent_preset
    || form.agent_first_token_timeout_sec !== current.agent_first_token_timeout_sec
    || form.agent_stall_timeout_sec !== current.agent_stall_timeout_sec
  )
})

const presetOptions = computed(() => {
  const list = probeResult.value?.presets ?? []
  const currentPreset = form.agent_preset.trim()
  if (currentPreset && !list.some((item) => item.id === currentPreset)) {
    return [
      { id: currentPreset, name: '当前配置值', description: null, is_default: false },
      ...list,
    ]
  }
  return list
})

async function runConnectionProbe(silent = false) {
  testing.value = true
  try {
    const result = await testDshConnection({
      dsh_base_url: form.dsh_base_url.trim() || undefined,
      dsh_api_token: form.dsh_api_token.trim() || undefined,
      clear_dsh_api_token: form.clear_dsh_api_token,
    })
    probeResult.value = result
    if (!silent) {
      if (result.ok) {
        ElMessage.success(result.message)
      } else {
        ElMessage.warning(result.message)
      }
    }
  } catch (e) {
    if (!silent) {
      ElMessage.error(`连接测试失败：${(e as Error).message}`)
    }
  } finally {
    testing.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const data = await getDshSettings()
    syncForm(data)
    void runConnectionProbe(true)
  } catch (e) {
    ElMessage.error(`加载 DSH 配置失败：${(e as Error).message}`)
  } finally {
    loading.value = false
  }
}

async function save() {
  const trimmedUrl = form.dsh_base_url.trim()
  if (!trimmedUrl) {
    ElMessage.warning('请填写 DSH 服务地址')
    return
  }
  saving.value = true
  try {
    const updated = await updateDshSettings({
      dsh_base_url: trimmedUrl,
      ...(form.clear_dsh_api_token
        ? { clear_dsh_api_token: true }
        : form.dsh_api_token.trim()
          ? { dsh_api_token: form.dsh_api_token.trim() }
          : {}),
      agent_enabled: form.agent_enabled,
      agent_preset: form.agent_preset.trim(),
      agent_first_token_timeout_sec: form.agent_first_token_timeout_sec,
      agent_stall_timeout_sec: form.agent_stall_timeout_sec,
    })
    syncForm(updated)
    ElMessage.success('DSH 配置已保存并立即生效')
    void runConnectionProbe(true)
  } catch (e) {
    ElMessage.error(`保存失败：${(e as Error).message}`)
  } finally {
    saving.value = false
  }
}

async function resetToEnvDefaults() {
  try {
    await ElMessageBox.confirm(
      '确认清除所有页面自定义覆写，恢复为服务端环境变量（.env）与默认配置？该操作会立即生效。',
      '恢复环境变量默认',
      { type: 'warning', confirmButtonText: '确认恢复', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  resetting.value = true
  try {
    const data = await resetDshSettings()
    syncForm(data)
    ElMessage.success('已恢复为环境变量默认配置')
    void runConnectionProbe(true)
  } catch (e) {
    ElMessage.error(`恢复失败：${(e as Error).message}`)
  } finally {
    resetting.value = false
  }
}

function onTokenInput() {
  if (form.dsh_api_token.trim()) {
    form.clear_dsh_api_token = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="page dsh-settings-page" v-loading="loading">
    <div class="page-header">
      <div>
        <h1 class="page-title">DSH 配置</h1>
        <p class="page-subtitle">
          配置本地 DSH 服务接入地址、鉴权 Token 与 Agent 对话参数；保存后立即热生效，优先级高于 backend/.env
        </p>
      </div>
      <div class="page-actions">
        <el-button :icon="Connection" :loading="testing" @click="runConnectionProbe(false)">
          测试连接
        </el-button>
        <el-button
          v-if="settings?.has_overrides"
          :icon="RefreshLeft"
          :loading="resetting"
          @click="resetToEnvDefaults"
        >
          恢复环境变量默认
        </el-button>
        <el-button
          type="primary"
          :icon="Check"
          :loading="saving"
          :disabled="!isDirty && !saving"
          @click="save"
        >
          保存配置
        </el-button>
      </div>
    </div>

    <div v-if="probeResult" class="probe-banner" :class="probeResult.ok ? 'probe-banner--ok' : 'probe-banner--fail'">
      <div class="probe-banner-main">
        <span class="probe-dot" :class="probeResult.ok ? 'probe-dot--ok' : 'probe-dot--fail'" />
        <div class="probe-text">
          <strong>{{ probeResult.message }}</strong>
          <span class="probe-meta">
            耗时 {{ probeResult.latency_ms }} ms
            <template v-if="probeResult.default_model"> · DSH 默认模型：{{ probeResult.default_model }}</template>
            <template v-if="settings?.updated_at"> · 上次保存：{{ formatDateTime(settings.updated_at) }}</template>
          </span>
        </div>
        <el-button
          v-if="probeResult.ok && (probeResult.presets.length || probeResult.models.length)"
          link
          type="primary"
          size="small"
          @click="catalogExpanded = !catalogExpanded"
        >
          {{ catalogExpanded ? '收起服务目录' : '查看预设与模型' }}
        </el-button>
      </div>

      <div v-if="catalogExpanded && probeResult.ok" class="probe-catalog">
        <div class="catalog-section">
          <div class="catalog-title">已安装预设（{{ probeResult.presets.length }}）</div>
          <div class="catalog-tags">
            <el-tag
              v-for="item in probeResult.presets"
              :key="item.id"
              size="small"
              :type="item.id === form.agent_preset ? 'success' : 'info'"
              class="catalog-tag-clickable"
              @click="form.agent_preset = item.id"
            >
              {{ item.id }}<template v-if="item.name"> · {{ item.name }}</template><template v-if="item.is_default"> (默认)</template>
            </el-tag>
          </div>
        </div>
        <div class="catalog-section">
          <div class="catalog-title">可用模型（{{ probeResult.models.length }}）</div>
          <div class="catalog-tags">
            <el-tag v-for="item in probeResult.models" :key="`${item.provider || ''}:${item.id}`" size="small" effect="plain">
              <template v-if="item.provider">{{ item.provider }}/</template>{{ item.id }}
              <template v-if="item.name && item.name !== item.id"> · {{ item.name }}</template>
            </el-tag>
          </div>
        </div>
      </div>
    </div>

    <div class="settings-grid">
      <el-card shadow="never" class="settings-card">
        <template #header>
          <div class="card-header-row">
            <span>DSH 服务连接</span>
            <span class="card-header-hint">核心连接与鉴权</span>
          </div>
        </template>
        <el-form label-position="top" @submit.prevent>
          <el-form-item>
            <template #label>
              <div class="field-label-row">
                <span>启用 Agent 服务（AGENT_ENABLED）</span>
                <span class="source-pill" :class="sourceClass('agent_enabled')">{{ sourceLabel('agent_enabled') }}</span>
              </div>
            </template>
            <div class="switch-row">
              <el-switch v-model="form.agent_enabled" />
              <span class="field-hint">
                关闭后 <code>/api/agent/*</code> 接口将返回 410，前端 Agent 对话入口自动降级。
              </span>
            </div>
          </el-form-item>

          <el-form-item required>
            <template #label>
              <div class="field-label-row">
                <span>DSH 服务地址（DSH_BASE_URL）</span>
                <span class="source-pill" :class="sourceClass('dsh_base_url')">{{ sourceLabel('dsh_base_url') }}</span>
              </div>
            </template>
            <el-input
              v-model="form.dsh_base_url"
              placeholder="http://127.0.0.1:31800/api/v1"
              clearable
            />
            <div class="field-hint">
              填写 DSH Web-Service API 根地址（含 <code>/api/v1</code>，不含末尾斜杠）。CaseGen 与 DSH 需共享工作目录路径，建议保持同机部署。
              <template v-if="settings?.env_defaults?.dsh_base_url">
                环境变量值：<code>{{ settings.env_defaults.dsh_base_url }}</code>
              </template>
            </div>
          </el-form-item>

          <el-form-item>
            <template #label>
              <div class="field-label-row">
                <span>DSH API Token（DSH_API_TOKEN）</span>
                <span class="label-pills">
                  <el-tag :type="settings?.has_dsh_api_token && !form.clear_dsh_api_token ? 'success' : 'info'" size="small" effect="plain">
                    {{ form.clear_dsh_api_token ? '保存后将清空' : (settings?.has_dsh_api_token ? '已配置' : '未配置') }}
                  </el-tag>
                  <span class="source-pill" :class="sourceClass('dsh_api_token')">{{ sourceLabel('dsh_api_token') }}</span>
                </span>
              </div>
            </template>
            <div class="token-row">
              <el-input
                v-model="form.dsh_api_token"
                type="password"
                show-password
                autocomplete="new-password"
                :placeholder="settings?.has_dsh_api_token ? '留空表示保持当前 Token 不变，输入新值将覆盖' : '可选；DSH 开启 authEnabled=true 时填写'"
                @input="onTokenInput"
              />
              <el-button
                v-if="settings?.has_dsh_api_token"
                :type="form.clear_dsh_api_token ? 'warning' : 'default'"
                plain
                @click="form.clear_dsh_api_token = !form.clear_dsh_api_token; if (form.clear_dsh_api_token) form.dsh_api_token = ''"
              >
                {{ form.clear_dsh_api_token ? '取消清空' : '清空 Token' }}
              </el-button>
            </div>
            <div class="field-hint">
              出于安全考虑，已保存的 Token 不会回显明文；默认回环部署（<code>authEnabled=false</code>）保持为空即可。
            </div>
          </el-form-item>
        </el-form>
      </el-card>

      <el-card shadow="never" class="settings-card">
        <template #header>
          <div class="card-header-row">
            <span>Agent 对话配置</span>
            <span class="card-header-hint">会话预设与流式超时控制</span>
          </div>
        </template>
        <el-form label-position="top" @submit.prevent>
          <el-form-item>
            <template #label>
              <div class="field-label-row">
                <span>默认对话预设（AGENT_PRESET）</span>
                <span class="source-pill" :class="sourceClass('agent_preset')">{{ sourceLabel('agent_preset') }}</span>
              </div>
            </template>
            <el-select
              v-model="form.agent_preset"
              filterable
              allow-create
              default-first-option
              clearable
              placeholder="留空则使用 DSH 服务端默认预设，或点击「测试连接」拉取可选列表"
              style="width: 100%"
            >
              <el-option
                v-for="item in presetOptions"
                :key="item.id"
                :label="item.name ? `${item.id}（${item.name}）` : item.id"
                :value="item.id"
              >
                <div class="preset-opt-row">
                  <span class="preset-opt-id">{{ item.id }}</span>
                  <span v-if="item.name" class="preset-opt-name">{{ item.name }}</span>
                  <el-tag v-if="item.is_default" size="small" type="info" effect="plain">默认</el-tag>
                </div>
              </el-option>
            </el-select>
            <div class="field-hint">
              新建 Agent 对话会话时传给 DSH 的预设 ID（例如 <code>casegen-testcase</code>）；支持直接从测试连接拉取的列表中选择或手动输入。
              <template v-if="settings?.env_defaults?.agent_preset">
                环境变量值：<code>{{ settings.env_defaults.agent_preset }}</code>
              </template>
            </div>
          </el-form-item>

          <div class="timeout-grid">
            <el-form-item required>
              <template #label>
                <div class="field-label-row">
                  <span>首 Token 超时（秒）</span>
                  <span class="source-pill" :class="sourceClass('agent_first_token_timeout_sec')">
                    {{ sourceLabel('agent_first_token_timeout_sec') }}
                  </span>
                </div>
              </template>
              <el-input-number
                v-model="form.agent_first_token_timeout_sec"
                :min="30"
                :max="3600"
                :step="30"
                controls-position="right"
                style="width: 100%"
              />
              <div class="field-hint">
                <code>AGENT_FIRST_TOKEN_TIMEOUT_SEC</code>（30–3600 秒）。模型冷加载可能耗时较长，建议不低于 300 秒。
              </div>
            </el-form-item>

            <el-form-item required>
              <template #label>
                <div class="field-label-row">
                  <span>无响应卡死超时（秒）</span>
                  <span class="source-pill" :class="sourceClass('agent_stall_timeout_sec')">
                    {{ sourceLabel('agent_stall_timeout_sec') }}
                  </span>
                </div>
              </template>
              <el-input-number
                v-model="form.agent_stall_timeout_sec"
                :min="10"
                :max="3600"
                :step="30"
                controls-position="right"
                style="width: 100%"
              />
              <div class="field-hint">
                <code>AGENT_STALL_TIMEOUT_SEC</code>（10–3600 秒）。单轮对话超过该时长未收到任何事件帧时自动中止。
              </div>
            </el-form-item>
          </div>
        </el-form>
      </el-card>
    </div>
  </div>
</template>

<style scoped>
.probe-banner {
  margin-bottom: 16px;
  padding: 12px 16px;
  border: 1px solid var(--cg-border);
  border-radius: var(--cg-radius);
  background: var(--cg-surface);
}

.probe-banner--ok {
  border-color: rgba(16, 185, 129, 0.35);
  background: #ecfdf5;
}

.probe-banner--fail {
  border-color: rgba(239, 68, 68, 0.35);
  background: #fef2f2;
}

.probe-banner-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.probe-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.probe-dot--ok {
  background: #10b981;
}

.probe-dot--fail {
  background: #ef4444;
}

.probe-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 220px;
}

.probe-text strong {
  font-size: 13.5px;
  color: var(--cg-text);
}

.probe-meta {
  font-size: 12px;
  color: var(--cg-text-muted);
  font-family: var(--cg-font-mono);
}

.probe-catalog {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed rgba(16, 185, 129, 0.3);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.catalog-title {
  font-size: 12px;
  font-weight: 600;
  color: #065f46;
  margin-bottom: 6px;
}

.catalog-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.catalog-tag-clickable {
  cursor: pointer;
}

.settings-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  align-items: start;
}

.settings-card {
  border-radius: var(--cg-radius) !important;
}

.card-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-weight: 600;
}

.card-header-hint {
  font-size: 12px;
  font-weight: 400;
  color: var(--cg-text-muted);
}

.field-label-row {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
}

.label-pills {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.source-pill {
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
}

.source-pill--db {
  background: #ecfdf5;
  color: #047857;
}

.source-pill--env {
  background: #eff6ff;
  color: #1d4ed8;
}

.source-pill--default {
  background: #f4f4f5;
  color: #71717a;
}

.switch-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.token-row {
  display: flex;
  gap: 8px;
  width: 100%;
}

.field-hint {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--cg-text-muted);
}

.field-hint code {
  font-family: var(--cg-font-mono);
  font-size: 11.5px;
  padding: 1px 4px;
  border-radius: 3px;
  background: var(--cg-surface-muted);
  color: var(--cg-text-secondary);
}

.preset-opt-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.preset-opt-id {
  font-family: var(--cg-font-mono);
  font-weight: 600;
}

.preset-opt-name {
  color: var(--cg-text-muted);
  font-size: 12px;
}

.timeout-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.settings-card :deep(.el-form-item__label) {
  width: 100%;
  padding-right: 0;
}

@media (max-width: 1024px) {
  .settings-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .timeout-grid {
    grid-template-columns: 1fr;
  }

  .token-row {
    flex-direction: column;
  }
}
</style>
