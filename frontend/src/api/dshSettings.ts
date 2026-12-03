import { api } from './client'

export type SettingSource = 'database' | 'env' | 'default'

export interface DshEnvDefaults {
  dsh_base_url: string
  has_dsh_api_token: boolean
  agent_enabled: boolean
  agent_preset: string
  agent_first_token_timeout_sec: number
  agent_stall_timeout_sec: number
}

export interface DshSettings {
  dsh_base_url: string
  has_dsh_api_token: boolean
  agent_enabled: boolean
  agent_preset: string
  agent_first_token_timeout_sec: number
  agent_stall_timeout_sec: number
  sources: Record<string, SettingSource>
  env_defaults: DshEnvDefaults
  has_overrides: boolean
  updated_at: string | null
}

export interface DshSettingsUpdatePayload {
  dsh_base_url?: string
  dsh_api_token?: string
  clear_dsh_api_token?: boolean
  agent_enabled?: boolean
  agent_preset?: string
  agent_first_token_timeout_sec?: number
  agent_stall_timeout_sec?: number
}

export interface DshConnectionTestPayload {
  dsh_base_url?: string
  dsh_api_token?: string
  clear_dsh_api_token?: boolean
}

export interface DshPresetItem {
  id: string
  name: string | null
  description: string | null
  is_default: boolean
}

export interface DshModelItem {
  id: string
  provider: string | null
  name: string | null
  is_default: boolean
}

export interface DshConnectionTestResult {
  ok: boolean
  message: string
  category: string | null
  http_status: number | null
  latency_ms: number
  presets: DshPresetItem[]
  models: DshModelItem[]
  default_model: string | null
}

export function getDshSettings() {
  return api<DshSettings>('/api/dsh-settings')
}

export function updateDshSettings(body: DshSettingsUpdatePayload) {
  return api<DshSettings>('/api/dsh-settings', {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function resetDshSettings() {
  return api<DshSettings>('/api/dsh-settings/reset', {
    method: 'POST',
  })
}

export function testDshConnection(body?: DshConnectionTestPayload) {
  return api<DshConnectionTestResult>('/api/dsh-settings/test', {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })
}
