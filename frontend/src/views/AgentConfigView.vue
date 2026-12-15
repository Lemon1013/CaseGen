<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh } from '@element-plus/icons-vue'
import {
  createAgentConfig,
  deleteAgentConfig,
  getAgentConfigMeta,
  getEffectiveAgentConfig,
  inspectAgentRuntime,
  listAgentConfigs,
  testAgentConfig,
  updateAgentConfig,
  type AgentConfigItem,
  type AgentConfigMeta,
  type AgentRuntimeInspectResult,
  type EffectiveAgentConfig,
} from '../api/agentConfigs'
import { listPrompts, type PromptTemplate } from '../api/prompts'
import DshHubSpacesPanel from '../components/agent/DshHubSpacesPanel.vue'
import { useProjectStore } from '../projectStore'

const route = useRoute()
const router = useRouter()
const projectStore = useProjectStore()

const SCOPE_LABELS: Record<string, string> = {
  system_global: '系统默认全局',
  system_module: '系统模块配置',
  project_global: '项目默认全局',
  project_module: '项目模块配置',
}

const activeTopTab = ref<'modules' | 'dshhub'>('modules')
const loading = ref(false)
const saving = ref(false)
const testingId = ref<number | null>(null)
const meta = ref<AgentConfigMeta | null>(null)
const prompts = ref<PromptTemplate[]>([])
const configs = ref<AgentConfigItem[]>([])
const effectiveMap = ref<Record<string, EffectiveAgentConfig>>({})

// 'global' or numeric string project_id
const selectedScope = ref<string>('global')

const scopeProjectId = computed<number | null>(() => {
  if (selectedScope.value === 'global') return null
  const num = Number(selectedScope.value)
  return Number.isInteger(num) && num > 0 ? num : null
})

const scopeTitle = computed(() => {
  if (scopeProjectId.value === null) return '系统全局默认'
  const proj = projectStore.state.projects.find((p) => p.id === scopeProjectId.value)
  return proj ? `项目 · ${proj.name}` : `项目 #${scopeProjectId.value}`
})

interface ModuleSlot {
  key: string
  label: string
  description: string
  config: AgentConfigItem | null
  effective: EffectiveAgentConfig | null
}

const moduleSlots = computed<ModuleSlot[]>(() => {
  const builtins = meta.value?.modules ?? [
    { key: 'global', label: '默认全局 Agent', description: '当前作用域下的默认兜底配置。' },
    { key: 'requirement_analysis', label: '需求分析 Agent', description: '需求监控与群聊交互分析。' },
    { key: 'case_generation', label: '方案用例生成 Agent', description: '测试方案设计与用例生成。' },
  ]
  const byKey = new Map<string, AgentConfigItem>()
  for (const row of configs.value) {
    byKey.set(row.module_key, row)
  }

  const slots: ModuleSlot[] = builtins.map((m) => ({
    key: m.key,
    label: m.label,
    description: m.description,
    config: byKey.get(m.key) ?? null,
    effective: effectiveMap.value[m.key] ?? null,
  }))

  const builtinKeys = new Set(builtins.map((m) => m.key))
  for (const row of configs.value) {
    if (!builtinKeys.has(row.module_key)) {
      slots.push({
        key: row.module_key,
        label: row.name || row.module_key,
        description: `自定义模块（${row.module_key}）`,
        config: row,
        effective: effectiveMap.value[row.module_key] ?? null,
      })
    }
  }
  return slots
})

// Editor drawer state
const drawerVisible = ref(false)
const editingRow = ref<AgentConfigItem | null>(null)
const isCustomModule = ref(false)
const inspectingRuntime = ref(false)
const runtimeInspect = ref<AgentRuntimeInspectResult | null>(null)
const form = reactive({
  name: '',
  module_key: 'global',
  runtime_type: 'dsh',
  is_enabled: true,
  base_url: '',
  api_token: '',
  clear_api_token: false,
  agent_preset: '',
  default_model: '',
  first_token_timeout_sec: undefined as number | undefined,
  stall_timeout_sec: undefined as number | undefined,
  max_concurrent: undefined as number | undefined,
  skills: [] as string[],
  prompt_template_id: null as number | null,
  system_prompt: '',
})

async function loadMetaAndPrompts() {
  const [m, p] = await Promise.all([
    getAgentConfigMeta(),
    listPrompts().catch(() => [] as PromptTemplate[]),
  ])
  meta.value = m
  prompts.value = p.filter((tpl) => tpl.visibility !== 'private')
}

async function loadScopeData() {
  loading.value = true
  try {
    const pid = scopeProjectId.value
    const list = await listAgentConfigs(
      pid === null ? { scope: 'global' } : { scope: 'project', project_id: pid },
    )
    configs.value = list

    const moduleKeys = Array.from(
      new Set([
        ...(meta.value?.modules.map((m) => m.key) ?? ['global', 'requirement_analysis', 'case_generation']),
        ...list.map((r) => r.module_key),
      ]),
    )
    const effPairs = await Promise.all(
      moduleKeys.map(async (key) => {
        const eff = await getEffectiveAgentConfig({ project_id: pid, module_key: key })
        return [key, eff] as const
      }),
    )
    const map: Record<string, EffectiveAgentConfig> = {}
    for (const [k, v] of effPairs) map[k] = v
    effectiveMap.value = map
  } catch (e) {
    ElMessage.error((e as Error).message || '加载 Agent 配置失败')
  } finally {
    loading.value = false
  }
}

async function refreshAll() {
  await loadMetaAndPrompts()
  await loadScopeData()
}

function openSlotEditor(slot: ModuleSlot) {
  isCustomModule.value = false
  editingRow.value = slot.config
  runtimeInspect.value = null
  if (slot.config) {
    form.name = slot.config.name
    form.module_key = slot.config.module_key
    form.runtime_type = slot.config.runtime_type || 'dsh'
    form.is_enabled = slot.config.is_enabled
    form.base_url = slot.config.base_url
    form.api_token = ''
    form.clear_api_token = false
    form.agent_preset = slot.config.agent_preset
    form.default_model = slot.config.default_model
    form.first_token_timeout_sec = slot.config.first_token_timeout_sec ?? undefined
    form.stall_timeout_sec = slot.config.stall_timeout_sec ?? undefined
    form.max_concurrent = slot.config.max_concurrent ?? undefined
    form.skills = [...slot.config.skills]
    form.prompt_template_id = slot.config.prompt_template_id ?? null
    form.system_prompt = slot.config.system_prompt
  } else {
    form.name = `${scopeTitle.value} · ${slot.label}`
    form.module_key = slot.key
    form.runtime_type = 'dsh'
    form.is_enabled = true
    form.base_url = ''
    form.api_token = ''
    form.clear_api_token = false
    form.agent_preset = ''
    form.default_model = ''
    form.first_token_timeout_sec = undefined
    form.stall_timeout_sec = undefined
    form.max_concurrent = undefined
    form.skills = []
    form.prompt_template_id = null
    form.system_prompt = ''
  }
  drawerVisible.value = true
}

function openCustomCreate() {
  isCustomModule.value = true
  editingRow.value = null
  runtimeInspect.value = null
  form.name = ''
  form.module_key = ''
  form.runtime_type = 'dsh'
  form.is_enabled = true
  form.base_url = ''
  form.api_token = ''
  form.clear_api_token = false
  form.agent_preset = ''
  form.default_model = ''
  form.first_token_timeout_sec = undefined
  form.stall_timeout_sec = undefined
  form.max_concurrent = undefined
  form.skills = []
  form.prompt_template_id = null
  form.system_prompt = ''
  drawerVisible.value = true
}

async function saveConfig() {
  if (!form.name.trim()) {
    ElMessage.warning('请填写配置名称')
    return
  }
  if (!form.module_key.trim()) {
    ElMessage.warning('请填写模块标识 (module_key)')
    return
  }
  saving.value = true
  try {
    if (editingRow.value) {
      await updateAgentConfig(editingRow.value.id, {
        name: form.name.trim(),
        runtime_type: form.runtime_type,
        is_enabled: form.is_enabled,
        base_url: form.base_url.trim(),
        api_token: form.api_token.trim() || undefined,
        clear_api_token: form.clear_api_token || undefined,
        agent_preset: form.agent_preset.trim(),
        default_model: form.default_model.trim(),
        first_token_timeout_sec: form.first_token_timeout_sec ?? null,
        stall_timeout_sec: form.stall_timeout_sec ?? null,
        max_concurrent: form.max_concurrent ?? null,
        skills: form.skills,
        prompt_template_id: form.prompt_template_id ?? null,
        system_prompt: form.system_prompt,
      })
      ElMessage.success('Agent 配置已更新')
    } else {
      await createAgentConfig({
        name: form.name.trim(),
        project_id: scopeProjectId.value,
        module_key: form.module_key.trim().toLowerCase(),
        runtime_type: form.runtime_type,
        is_enabled: form.is_enabled,
        base_url: form.base_url.trim(),
        api_token: form.api_token.trim(),
        agent_preset: form.agent_preset.trim(),
        default_model: form.default_model.trim(),
        first_token_timeout_sec: form.first_token_timeout_sec ?? null,
        stall_timeout_sec: form.stall_timeout_sec ?? null,
        max_concurrent: form.max_concurrent ?? null,
        skills: form.skills,
        prompt_template_id: form.prompt_template_id ?? null,
        system_prompt: form.system_prompt,
      })
      ElMessage.success('Agent 配置已创建')
    }
    drawerVisible.value = false
    await loadScopeData()
  } catch (e) {
    ElMessage.error((e as Error).message || '保存 Agent 配置失败')
  } finally {
    saving.value = false
  }
}

async function handleInspectRuntime() {
  inspectingRuntime.value = true
  try {
    const res = await inspectAgentRuntime({
      config_id: editingRow.value?.id ?? null,
      project_id: scopeProjectId.value,
      module_key: form.module_key || 'global',
      base_url: form.base_url.trim() || undefined,
      api_token: form.api_token.trim() || undefined,
    })
    runtimeInspect.value = res
    ElMessage.success(`已拉取 ${res.models.length} 个模型、${res.presets.length} 个 Preset`)
  } catch (e) {
    ElMessage.error((e as Error).message || '拉取实例模型与 Preset 失败')
  } finally {
    inspectingRuntime.value = false
  }
}

async function handleTest(row: AgentConfigItem) {
  testingId.value = row.id
  try {
    const res = await testAgentConfig(row.id)
    if (res.ok) ElMessage.success(res.message)
    else ElMessage.warning(res.message)
  } catch (e) {
    ElMessage.error((e as Error).message || '测试连接失败')
  } finally {
    testingId.value = null
  }
}

async function handleDelete(row: AgentConfigItem) {
  try {
    await ElMessageBox.confirm(
      `确认删除「${row.name}」？删除后该模块将自动回退继承上级默认配置。`,
      '删除配置',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteAgentConfig(row.id)
    ElMessage.success('已删除，已恢复上级继承')
    await loadScopeData()
  } catch (e) {
    ElMessage.error((e as Error).message || '删除失败')
  }
}

function onScopeChange(val: string) {
  const query = { ...route.query }
  if (val === 'global') delete query.scope_project_id
  else query.scope_project_id = val
  void router.replace({ query })
}

watch(
  () => route.query.scope_project_id,
  (raw) => {
    const str = Array.isArray(raw) ? raw[0] : raw
    selectedScope.value = str && /^\d+$/.test(str) ? str : 'global'
    void loadScopeData()
  },
)

onMounted(async () => {
  const raw = Array.isArray(route.query.scope_project_id)
    ? route.query.scope_project_id[0]
    : route.query.scope_project_id
  if (raw && /^\d+$/.test(raw)) {
    selectedScope.value = raw
  }
  await refreshAll()
})
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1 class="page-title">Agent 配置管理</h1>
        <p class="page-subtitle">
          集中管理系统全局与各项目专属的 Agent 底座配置，按模块（默认全局、需求分析、方案用例生成等）独立绑定 Skill 与 Prompt。
        </p>
      </div>
      <div v-if="activeTopTab === 'modules'" class="ac-header-actions">
        <span class="ac-scope-label">配置作用域：</span>
        <el-select
          v-model="selectedScope"
          style="width: 240px"
          @change="onScopeChange"
        >
          <el-option label="系统全局默认（全平台兜底）" value="global" />
          <el-option
            v-for="p in projectStore.state.projects"
            :key="p.id"
            :label="`项目 · ${p.name}`"
            :value="String(p.id)"
          />
        </el-select>
        <el-button :icon="Plus" @click="openCustomCreate">新增自定义模块</el-button>
        <el-button :icon="Refresh" :loading="loading" @click="refreshAll">刷新</el-button>
      </div>
    </div>

    <el-tabs v-model="activeTopTab" class="ac-top-tabs">
      <el-tab-pane label="1. Agent 模块配置" name="modules">

    <el-alert
      v-if="meta?.env_defaults"
      type="info"
      :closable="false"
      show-icon
      class="ac-env-alert"
    >
      <template #title>
        继承优先级：<strong>项目模块配置 &gt; 项目默认全局 &gt; 系统模块配置 &gt; 系统默认全局 &gt; 环境变量兜底</strong>
      </template>
      <div class="ac-env-meta font-mono">
        环境变量兜底：DSH={{ meta.env_defaults.dsh_base_url || '未设置' }} ·
        Preset={{ meta.env_defaults.agent_preset || '(默认)' }} ·
        首Token超时={{ meta.env_defaults.first_token_timeout_sec }}s ·
        静默超时={{ meta.env_defaults.stall_timeout_sec }}s ·
        本地技能目录={{ meta.env_defaults.skills_dir }}（发现 {{ meta.skills.length }} 个 Skill）
      </div>
    </el-alert>

    <div v-loading="loading" class="ac-grid">
      <el-card
        v-for="slot in moduleSlots"
        :key="slot.key"
        shadow="never"
        class="ac-card"
        :class="{ configured: !!slot.config }"
      >
        <div class="ac-card-head">
          <div>
            <div class="ac-card-title-row">
              <h3 class="ac-card-title">{{ slot.label }}</h3>
              <el-tag size="small" effect="plain" class="font-mono">{{ slot.key }}</el-tag>
              <el-tag v-if="slot.config?.dshhub_space_slug" size="small" type="primary" effect="plain">
                DshHub · {{ slot.config.dshhub_space_slug }}
              </el-tag>
            </div>
            <p class="ac-card-desc">{{ slot.description }}</p>
          </div>
          <el-tag v-if="slot.config && slot.config.is_enabled" type="success" size="small">
            已独立配置
          </el-tag>
          <el-tag v-else-if="slot.config && !slot.config.is_enabled" type="info" size="small">
            已停用（回退继承）
          </el-tag>
          <el-tag v-else type="warning" size="small" effect="plain">
            继承上级
          </el-tag>
        </div>

        <div v-if="slot.effective" class="ac-kv-list">
          <div class="ac-kv">
            <span class="ac-k">生效网关 (DSH)</span>
            <span class="ac-v font-mono">{{ slot.effective.base_url || '未配置' }}</span>
          </div>
          <div class="ac-kv">
            <span class="ac-k">Preset / 默认模型</span>
            <span class="ac-v font-mono">
              {{ slot.effective.agent_preset || '(默认)' }} / {{ slot.effective.default_model || '(跟随DSH)' }}
            </span>
          </div>
          <div class="ac-kv">
            <span class="ac-k">绑定 Skills</span>
            <div class="ac-tags">
              <el-tag
                v-for="sk in slot.effective.skills"
                :key="sk"
                size="small"
                type="primary"
                effect="light"
              >
                {{ sk }}
              </el-tag>
              <span v-if="!slot.effective.skills.length" class="ac-muted">未指定（对话时手动选择）</span>
            </div>
          </div>
          <div class="ac-kv">
            <span class="ac-k">关联 Prompt 模板</span>
            <span class="ac-v">{{ slot.effective.prompt_template_name || '无' }}</span>
          </div>
          <div v-if="slot.effective.system_prompt" class="ac-kv">
            <span class="ac-k">专属系统指令</span>
            <span class="ac-v ac-prompt-preview">{{ slot.effective.system_prompt }}</span>
          </div>
          <div class="ac-kv">
            <span class="ac-k">生效继承链</span>
            <div class="ac-tags">
              <el-tag
                v-for="layer in slot.effective.resolved_from"
                :key="`${layer.scope}-${layer.id}`"
                size="small"
                type="info"
                effect="plain"
              >
                {{ SCOPE_LABELS[layer.scope] || layer.scope }}
              </el-tag>
              <el-tag v-if="!slot.effective.resolved_from.length" size="small" type="info" effect="plain">
                环境变量兜底
              </el-tag>
            </div>
          </div>
        </div>

        <div class="ac-card-footer">
          <el-button type="primary" size="small" @click="openSlotEditor(slot)">
            {{ slot.config ? '编辑配置' : '创建专属覆盖' }}
          </el-button>
          <el-button
            v-if="slot.config"
            size="small"
            :loading="testingId === slot.config.id"
            @click="handleTest(slot.config)"
          >
            测试连接
          </el-button>
          <el-button
            v-if="slot.config"
            size="small"
            type="danger"
            plain
            @click="handleDelete(slot.config)"
          >
            删除覆盖
          </el-button>
        </div>
      </el-card>
    </div>
      </el-tab-pane>

      <el-tab-pane label="2. DshHub 动态实例" name="dshhub">
        <DshHubSpacesPanel @bound="loadScopeData" />
      </el-tab-pane>
    </el-tabs>

    <el-drawer
      v-model="drawerVisible"
      :title="editingRow ? `编辑 Agent 配置 · ${editingRow.name}` : `新建 Agent 配置（${scopeTitle}）`"
      size="min(760px, 92vw)"
      destroy-on-close
    >
      <el-form label-position="top">
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="配置名称" required>
              <el-input v-model="form.name" placeholder="如 需求分析 Agent" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="模块标识 (module_key)" required>
              <el-input
                v-model="form.module_key"
                class="font-mono"
                :disabled="!isCustomModule"
                placeholder="如 requirement_analysis / case_review"
              />
            </el-form-item>
          </el-col>
        </el-row>

        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="Agent 底座类型">
              <el-select v-model="form.runtime_type" style="width: 100%">
                <el-option label="DSH Web API (dsh)" value="dsh" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="启用该配置（停用则回退继承上级）">
              <el-switch v-model="form.is_enabled" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-divider content-position="left">底座连接与运行参数（留空自动继承上级 / 环境变量）</el-divider>

        <el-form-item label="DSH API Base URL">
          <el-input
            v-model="form.base_url"
            placeholder="留空继承上级，如 http://127.0.0.1:31800/api/v1"
          />
        </el-form-item>

        <el-row :gutter="12">
          <el-col :span="14">
            <el-form-item :label="`DSH API Token${editingRow?.has_api_token ? '（已配置，留空保持）' : ''}`">
              <el-input v-model="form.api_token" type="password" show-password placeholder="留空不修改" />
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item v-if="editingRow?.has_api_token" label="清空已存 Token">
              <el-switch v-model="form.clear_api_token" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="Agent Preset ID">
              <el-select
                v-model="form.agent_preset"
                filterable
                allow-create
                clearable
                default-first-option
                placeholder="留空使用 DSH 默认 Preset"
                style="width: 100%"
              >
                <el-option
                  v-for="p in runtimeInspect?.presets ?? []"
                  :key="p.id || p.name"
                  :label="p.name && p.name !== p.id ? `${p.id} (${p.name})` : String(p.id || p.name)"
                  :value="String(p.id || p.name || '')"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="默认模型 (provider/model)">
              <el-select
                v-model="form.default_model"
                filterable
                allow-create
                clearable
                default-first-option
                placeholder="留空跟随 DSH 默认模型"
                style="width: 100%"
              >
                <el-option
                  v-for="m in runtimeInspect?.models ?? []"
                  :key="m.model_ref"
                  :label="`${m.model_ref}${m.name && m.name !== m.id ? ` (${m.name})` : ''}`"
                  :value="m.model_ref"
                />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <div style="margin: -6px 0 12px; display: flex; align-items: center; gap: 10px">
          <el-button size="small" :loading="inspectingRuntime" @click="handleInspectRuntime">
            从实例拉取模型 / Preset
          </el-button>
          <span v-if="runtimeInspect?.default_model" class="ac-muted font-mono">
            实例当前默认：{{ runtimeInspect.default_model }}
          </span>
        </div>

        <el-row :gutter="12">
          <el-col :span="8">
            <el-form-item label="首 Token 超时（秒）">
              <el-input-number
                v-model="form.first_token_timeout_sec"
                :min="30"
                :max="3600"
                placeholder="继承"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="静默超时（秒）">
              <el-input-number
                v-model="form.stall_timeout_sec"
                :min="10"
                :max="3600"
                placeholder="继承"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="最大并发数">
              <el-input-number
                v-model="form.max_concurrent"
                :min="1"
                :max="64"
                placeholder="继承"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
        </el-row>

        <el-divider content-position="left">专属 Skill 与 Prompt 配置</el-divider>

        <el-form-item label="绑定默认 Skills（可多选或手动输入技能名）">
          <el-select
            v-model="form.skills"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="选择 .agents/skills 下的技能"
            style="width: 100%"
          >
            <el-option
              v-for="sk in meta?.skills ?? []"
              :key="sk.name"
              :label="`${sk.name} — ${sk.description.slice(0, 48)}`"
              :value="sk.name"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="关联提示词模板（来自「提示词管理」）">
          <el-select
            v-model="form.prompt_template_id"
            clearable
            filterable
            placeholder="可选，绑定已有提示词模板"
            style="width: 100%"
          >
            <el-option
              v-for="tpl in prompts"
              :key="tpl.id"
              :label="`${tpl.name} (${tpl.type})`"
              :value="tpl.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="专属系统提示词 / 指令补充 (System Prompt)">
          <el-input
            v-model="form.system_prompt"
            type="textarea"
            :rows="6"
            placeholder="填写该 Agent 的专属角色定位、输出格式约束或业务规则；运行时将自动注入对话上下文。"
          />
        </el-form-item>

        <div class="ac-drawer-footer">
          <el-button @click="drawerVisible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveConfig">保存配置</el-button>
        </div>
      </el-form>
    </el-drawer>
  </div>
</template>

<style scoped>
.ac-header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.ac-scope-label {
  font-size: 13px;
  color: var(--cg-text-muted);
}

.ac-env-alert {
  margin-bottom: 16px;
}

.ac-env-meta {
  font-size: 12px;
  margin-top: 4px;
  color: var(--cg-text-muted);
}

.ac-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(360px, 1fr));
  gap: 16px;
}

.ac-card {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--cg-border);
}

.ac-card.configured {
  border-color: var(--el-color-primary-light-5);
}

.ac-card-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 12px;
}

.ac-card-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ac-card-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
}

.ac-card-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.ac-kv-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 0;
  border-top: 1px solid var(--cg-border);
  border-bottom: 1px solid var(--cg-border);
  margin-bottom: 12px;
}

.ac-kv {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ac-k {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.ac-v {
  font-size: 13px;
  word-break: break-all;
}

.ac-prompt-preview {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  color: var(--cg-text);
}

.ac-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}

.ac-muted {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.ac-card-footer {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.ac-drawer-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--cg-border);
}
</style>
