import { api } from './client'

export interface AgentModuleMeta {
  key: string
  label: string
  description: string
}

export interface AgentSkillMeta {
  name: string
  description: string
  path: string
}

export interface AgentEnvDefaults {
  agent_enabled: boolean
  dsh_base_url: string
  has_dsh_api_token: boolean
  agent_preset: string
  first_token_timeout_sec: number
  stall_timeout_sec: number
  max_concurrent: number
  skills_dir: string
}

export interface AgentConfigMeta {
  modules: AgentModuleMeta[]
  skills: AgentSkillMeta[]
  env_defaults: AgentEnvDefaults
}

export interface AgentConfigItem {
  id: number
  name: string
  project_id?: number | null
  project_name?: string | null
  module_key: string
  module_label: string
  runtime_type: string
  is_enabled: boolean
  base_url: string
  has_api_token: boolean
  agent_preset: string
  default_model: string
  first_token_timeout_sec?: number | null
  stall_timeout_sec?: number | null
  max_concurrent?: number | null
  skills: string[]
  prompt_template_id?: number | null
  prompt_template_name?: string | null
  system_prompt: string
  extra_config: Record<string, unknown>
  dshhub_space_id?: number | null
  dshhub_space_slug?: string | null
  created_at: string
  updated_at: string
}

export interface ResolvedLayerInfo {
  id: number
  name: string
  scope: string
  project_id?: number | null
  module_key: string
}

export interface EffectiveAgentConfig {
  project_id?: number | null
  module_key: string
  module_label: string
  runtime_type: string
  base_url: string
  has_api_token: boolean
  agent_preset: string
  default_model: string
  first_token_timeout_sec: number
  stall_timeout_sec: number
  max_concurrent: number
  skills: string[]
  prompt_template_id?: number | null
  prompt_template_name?: string | null
  system_prompt: string
  extra_config: Record<string, unknown>
  resolved_from: ResolvedLayerInfo[]
}

export interface AgentConfigPayload {
  name: string
  project_id?: number | null
  module_key?: string
  runtime_type?: string
  is_enabled?: boolean
  base_url?: string
  api_token?: string
  clear_api_token?: boolean
  agent_preset?: string
  default_model?: string
  first_token_timeout_sec?: number | null
  stall_timeout_sec?: number | null
  max_concurrent?: number | null
  skills?: string[]
  prompt_template_id?: number | null
  system_prompt?: string
  extra_config?: Record<string, unknown>
}

export function getAgentConfigMeta() {
  return api<AgentConfigMeta>('/api/agent-configs/meta')
}

export function listAgentConfigs(params?: {
  scope?: 'all' | 'global' | 'project'
  project_id?: number
  module_key?: string
}) {
  const qs = new URLSearchParams()
  if (params?.scope) qs.set('scope', params.scope)
  if (params?.project_id) qs.set('project_id', String(params.project_id))
  if (params?.module_key) qs.set('module_key', params.module_key)
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return api<AgentConfigItem[]>(`/api/agent-configs${suffix}`)
}

export function getEffectiveAgentConfig(params: { project_id?: number | null; module_key: string }) {
  const qs = new URLSearchParams({ module_key: params.module_key })
  if (params.project_id) qs.set('project_id', String(params.project_id))
  return api<EffectiveAgentConfig>(`/api/agent-configs/effective?${qs.toString()}`)
}

export function createAgentConfig(payload: AgentConfigPayload) {
  return api<AgentConfigItem>('/api/agent-configs', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateAgentConfig(configId: number, payload: Partial<AgentConfigPayload>) {
  return api<AgentConfigItem>(`/api/agent-configs/${configId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function deleteAgentConfig(configId: number) {
  return api<void>(`/api/agent-configs/${configId}`, { method: 'DELETE' })
}

export function testAgentConfig(configId: number) {
  return api<{ ok: boolean; message: string }>(`/api/agent-configs/${configId}/test`, {
    method: 'POST',
  })
}

export interface AgentRuntimeInspectResult {
  base_url: string
  system_status: Record<string, unknown>
  default_model: string
  models: Array<{ provider: string; id: string; name: string; model_ref: string }>
  providers: Array<Record<string, unknown>>
  presets: Array<{ id?: string; name?: string; description?: string }>
}

export function inspectAgentRuntime(payload: {
  config_id?: number | null
  project_id?: number | null
  module_key?: string
  base_url?: string
  api_token?: string
}) {
  return api<AgentRuntimeInspectResult>('/api/agent-configs/inspect-runtime', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}
