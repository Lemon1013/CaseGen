import { api } from './client'

export interface ModelConfig {
  id: number
  name: string
  base_url: string
  api_key: string
  model_name: string
  protocol: 'chat_completions' | 'responses'
  is_default: boolean
  created_at: string
  updated_at: string
}

export interface ModelCreate {
  name: string
  base_url: string
  api_key: string
  model_name: string
  protocol?: 'chat_completions' | 'responses'
  is_default?: boolean
}

export interface ModelUpdate {
  name?: string
  base_url?: string
  api_key?: string
  model_name?: string
  protocol?: 'chat_completions' | 'responses'
  is_default?: boolean
}

export interface ModelPingResult {
  ok: boolean
  content: string
}

export interface DiscoveredModelItem {
  id: string
  owned_by: string
}

export interface ModelDiscoverRequest {
  base_url?: string
  api_key?: string
  model_id?: number
}

export interface ModelDiscoverResult {
  models: DiscoveredModelItem[]
  total: number
}

export interface ModelBatchItem {
  name?: string
  model_name: string
  is_default?: boolean
}

export interface ModelBatchCreateRequest {
  base_url?: string
  api_key?: string
  source_model_id?: number
  protocol?: 'chat_completions' | 'responses'
  items: ModelBatchItem[]
  skip_existing?: boolean
}

export interface ModelBatchCreateResult {
  created: ModelConfig[]
  skipped: string[]
}

export function listModels() {
  return api<ModelConfig[]>('/api/models')
}

export function createModel(body: ModelCreate) {
  return api<ModelConfig>('/api/models', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function updateModel(id: number, body: ModelUpdate) {
  return api<ModelConfig>(`/api/models/${id}`, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function deleteModel(id: number) {
  return api<{ ok: boolean }>(`/api/models/${id}`, { method: 'DELETE' })
}

export const MODELS_UPDATED_EVENT = 'casegen:models-updated'

export function notifyModelsUpdated() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(MODELS_UPDATED_EVENT))
  }
}

export function pingModel(id: number) {
  return api<ModelPingResult>(`/api/models/${id}/ping`, { method: 'POST' })
}

export function discoverModels(body: ModelDiscoverRequest) {
  return api<ModelDiscoverResult>('/api/models/discover', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function batchCreateModels(body: ModelBatchCreateRequest) {
  return api<ModelBatchCreateResult>('/api/models/batch', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}
