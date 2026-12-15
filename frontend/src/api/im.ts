import { api } from './client'

export type ImProviderType = 'wps' | 'wecom' | 'feishu' | 'dingtalk'
export type MemberRoleType = 'owner' | 'pm' | 'dev' | 'qa'

export interface ImChannelItem {
  id: number
  name: string
  provider: ImProviderType | string
  base_url: string
  app_id: string
  has_app_secret: boolean
  has_callback_secret: boolean
  public_base_url: string
  extra_config: Record<string, unknown>
  is_enabled: boolean
  is_default: boolean
  callback_endpoint: string
  created_at: string
  updated_at: string
}

export interface ImChannelPayload {
  name: string
  provider?: ImProviderType
  base_url?: string
  app_id?: string
  app_secret?: string
  callback_secret?: string
  public_base_url?: string
  extra_config?: Record<string, unknown>
  is_enabled?: boolean
  is_default?: boolean
}

export interface ProjectMemberItem {
  id: number
  project_id: number
  name: string
  role: MemberRoleType | string
  im_provider: ImProviderType | string
  im_user_id: string
  im_account: string
  auto_invite_to_group: boolean
  platform_user_id?: number | null
  created_at: string
  updated_at: string
}

export interface ProjectMemberPayload {
  name: string
  role?: MemberRoleType
  im_provider?: ImProviderType
  im_user_id: string
  im_account?: string
  auto_invite_to_group?: boolean
  platform_user_id?: number | null
}

export interface MonitorImMessageItem {
  id: number
  chat_row_id: number
  direction: 'outbound' | 'inbound' | string
  external_msg_id?: string | null
  sender_im_id: string
  sender_name: string
  msg_type: string
  content: string
  mentioned_bot: boolean
  linked_req_id?: number | null
  agent_status: string
  created_at: string
}

export interface MonitorImChatItem {
  id: number
  delivery_id: number
  project_id: number
  version: string
  channel_id?: number | null
  provider: string
  chat_id: string
  chat_name: string
  invited_members: string[]
  status: 'creating' | 'active' | 'failed' | 'archived' | string
  notified_received_at?: string | null
  notified_done_at?: string | null
  last_error?: string | null
  created_at: string
  updated_at: string
  messages: MonitorImMessageItem[]
}

export interface MonitorImNotifyResult {
  ok: boolean
  message: string
  chat?: MonitorImChatItem | null
}

// Global IM Channels
export function listImChannels() {
  return api<ImChannelItem[]>('/api/im-channels')
}

export function createImChannel(payload: ImChannelPayload) {
  return api<ImChannelItem>('/api/im-channels', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateImChannel(channelId: number, payload: Partial<ImChannelPayload>) {
  return api<ImChannelItem>(`/api/im-channels/${channelId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function deleteImChannel(channelId: number) {
  return api<void>(`/api/im-channels/${channelId}`, { method: 'DELETE' })
}

export function testImChannel(channelId: number) {
  return api<{ ok: boolean; message: string }>(`/api/im-channels/${channelId}/test`, {
    method: 'POST',
  })
}

// Project Members
export function listProjectMembers(projectId: number) {
  return api<ProjectMemberItem[]>(`/api/projects/${projectId}/members`)
}

export function createProjectMember(projectId: number, payload: ProjectMemberPayload) {
  return api<ProjectMemberItem>(`/api/projects/${projectId}/members`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateProjectMember(
  projectId: number,
  memberId: number,
  payload: Partial<ProjectMemberPayload>,
) {
  return api<ProjectMemberItem>(`/api/projects/${projectId}/members/${memberId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function deleteProjectMember(projectId: number, memberId: number) {
  return api<void>(`/api/projects/${projectId}/members/${memberId}`, { method: 'DELETE' })
}

// Delivery IM Chat Status & Manual Notify
export function getDeliveryImChat(deliveryId: number) {
  return api<MonitorImChatItem | null>(`/api/req-monitor/deliveries/${deliveryId}/im-chat`)
}

export function triggerDeliveryImNotify(
  deliveryId: number,
  payload: { stage?: 'auto' | 'received' | 'completed'; force?: boolean } = {},
) {
  return api<MonitorImNotifyResult>(`/api/req-monitor/deliveries/${deliveryId}/im-notify`, {
    method: 'POST',
    body: JSON.stringify({ stage: payload.stage ?? 'auto', force: payload.force ?? true }),
  })
}
