import { api } from './client'

export interface DshHubLimits {
  cpus?: number
  memory_mb?: number
  disk_mb?: number
}

export interface DshHubSettings {
  console_url: string
  has_management_token: boolean
  management_token_prefix: string
  default_image: string
  default_limits: DshHubLimits
  updated_at?: string | null
}

export interface DshHubSettingsUpdatePayload {
  console_url?: string
  management_token?: string
  clear_management_token?: boolean
  default_image?: string
  default_limits?: DshHubLimits
}

export interface DshHubSpaceBinding {
  agent_config_id: number
  name: string
  project_id?: number | null
  project_name?: string | null
  module_key: string
}

export interface DshHubSpaceItem {
  id: number
  remote_space_id: string
  name: string
  slug: string
  status: 'pending' | 'provisioning' | 'ready' | 'failed' | 'deleting' | string
  base_url: string
  api_prefix: string
  endpoint_url: string
  has_data_token: boolean
  data_token_prefix: string
  model_source: string
  model_summary: Record<string, unknown>
  model_key_hint: string
  image: string
  limits: DshHubLimits
  instance_status: string
  last_error?: string | null
  attempts: number
  poll_after_ms: number
  bindings: DshHubSpaceBinding[]
  created_at: string
  updated_at: string
}

export interface DshHubCustomModelPayload {
  provider: 'deepseek' | 'custom'
  protocol: 'anthropic' | 'openai'
  base_url?: string
  model: string
  credential_ref?: string
  api_key: string
  context_window?: number
  max_tokens?: number
}

export interface DshHubSpaceCreatePayload {
  name: string
  slug?: string
  image?: string
  key_label?: string
  limits?: DshHubLimits
  model_mode: 'default' | 'model_config' | 'custom'
  model_config_id?: number | null
  custom_model?: DshHubCustomModelPayload
  bind_project_id?: number | null
  bind_module_key?: string | null
}

export interface DshHubKeyItem {
  id: string
  label: string
  prefix: string
  created_at?: string | null
  last_used_at?: string | null
  revoked_at?: string | null
}

export interface DshHubKeyCreatedResult {
  token: string
  token_prefix: string
  updated_bindings: number
}

export interface DshWebModelItem {
  provider: string
  id: string
  name: string
  model_ref: string
  is_default: boolean
}

export interface DshWebProviderItem {
  id: string
  name: string
  raw: Record<string, unknown>
}

export interface DshWebPresetItem {
  id: string
  name: string
  description: string
}

export interface DshHubSpaceModels {
  space_id: number
  endpoint_url: string
  system_status: Record<string, unknown>
  default_model: string
  models: DshWebModelItem[]
  providers: DshWebProviderItem[]
  presets: DshWebPresetItem[]
}

export interface DshHubSetDefaultModelResult {
  ok: boolean
  message: string
  default_model: string
  updated_bindings: number
}

export function getDshHubSettings() {
  return api<DshHubSettings>('/api/dshhub/settings')
}

export function updateDshHubSettings(payload: DshHubSettingsUpdatePayload) {
  return api<DshHubSettings>('/api/dshhub/settings', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function testDshHubSettings() {
  return api<{ ok: boolean; message: string }>('/api/dshhub/settings/test', {
    method: 'POST',
  })
}

export function listDshHubSpaces(sync = false) {
  return api<DshHubSpaceItem[]>(`/api/dshhub/spaces${sync ? '?sync=true' : ''}`)
}

export function createDshHubSpace(payload: DshHubSpaceCreatePayload) {
  return api<DshHubSpaceItem>('/api/dshhub/spaces', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function refreshDshHubSpace(spaceId: number) {
  return api<DshHubSpaceItem>(`/api/dshhub/spaces/${spaceId}/refresh`)
}

export function retryDshHubSpace(spaceId: number) {
  return api<DshHubSpaceItem>(`/api/dshhub/spaces/${spaceId}/retry`, {
    method: 'POST',
  })
}

export function deleteDshHubSpace(spaceId: number) {
  return api<void>(`/api/dshhub/spaces/${spaceId}`, { method: 'DELETE' })
}

export function bindDshHubSpace(
  spaceId: number,
  payload: { project_id?: number | null; module_key: string; config_name?: string },
) {
  return api<{ ok: boolean; message: string; agent_config_id: number; space: DshHubSpaceItem }>(
    `/api/dshhub/spaces/${spaceId}/bind`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
}

export function listDshHubSpaceKeys(spaceId: number) {
  return api<DshHubKeyItem[]>(`/api/dshhub/spaces/${spaceId}/keys`)
}

export function createDshHubSpaceKey(
  spaceId: number,
  payload: { label: string; set_as_default: boolean },
) {
  return api<DshHubKeyCreatedResult>(`/api/dshhub/spaces/${spaceId}/keys`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function revokeDshHubSpaceKey(spaceId: number, keyId: string) {
  return api<void>(`/api/dshhub/spaces/${spaceId}/keys/${encodeURIComponent(keyId)}`, {
    method: 'DELETE',
  })
}

export function getDshHubSpaceModels(spaceId: number) {
  return api<DshHubSpaceModels>(`/api/dshhub/spaces/${spaceId}/models`)
}

export function setDshHubSpaceDefaultModel(
  spaceId: number,
  payload: { provider?: string; model: string; sync_bound_configs?: boolean },
) {
  return api<DshHubSetDefaultModelResult>(`/api/dshhub/spaces/${spaceId}/models/default`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}
