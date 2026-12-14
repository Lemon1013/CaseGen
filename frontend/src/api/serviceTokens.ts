import { api } from './client'

export interface ServiceTokenItem {
  id: number
  project_id: number
  name: string
  token_prefix: string
  scopes: string[]
  is_active: boolean
  expires_at?: string | null
  last_used_at?: string | null
  created_by?: number | null
  created_at: string
  updated_at: string
}

export interface ServiceTokenCreatePayload {
  name: string
  scopes?: string[]
  expires_in_days?: number | null
}

export interface ServiceTokenCreated extends ServiceTokenItem {
  token: string
}

export function listServiceTokens(projectId: number) {
  return api<ServiceTokenItem[]>(
    `/api/projects/${projectId}/service-tokens?project_id=${projectId}`,
  )
}

export function createServiceToken(projectId: number, body: ServiceTokenCreatePayload) {
  return api<ServiceTokenCreated>(
    `/api/projects/${projectId}/service-tokens?project_id=${projectId}`,
    {
      method: 'POST',
      body: JSON.stringify(body),
    },
  )
}

export function revokeServiceToken(projectId: number, tokenId: number) {
  return api<ServiceTokenItem>(
    `/api/projects/${projectId}/service-tokens/${tokenId}/revoke?project_id=${projectId}`,
    { method: 'POST' },
  )
}

export function deleteServiceToken(projectId: number, tokenId: number) {
  return api<void>(
    `/api/projects/${projectId}/service-tokens/${tokenId}?project_id=${projectId}`,
    { method: 'DELETE' },
  )
}
