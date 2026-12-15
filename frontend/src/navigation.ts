import { Connection, Cpu, DataAnalysis, Files, Operation, Tickets } from '@element-plus/icons-vue'
import type { Component } from 'vue'

interface Page {
  id: string
  label: string
  configurable?: boolean
}

export interface Group {
  id: string
  label: string
  icon: Component
  pages: Page[]
}

export const navigation: Group[] = [
  {
    id: 'dashboard', label: '数据看板', icon: DataAnalysis,
    pages: [{ id: 'dashboard', label: '数据看板' }],
  },
  {
    id: 'delivery', label: '需求与交付', icon: Files,
    pages: [
      { id: 'req-monitor', label: '需求监控', configurable: true },
      { id: 'versions', label: '版本交付', configurable: true },
      { id: 'requirements', label: '需求管理', configurable: true },
    ],
  },
  {
    id: 'design', label: '测试设计', icon: Tickets,
    pages: [
      { id: 'agent', label: 'Agent 对话', configurable: true },
      { id: 'tasks', label: '场景生成', configurable: true },
      { id: 'cases', label: '场景管理', configurable: true },
    ],
  },
  {
    id: 'platform', label: '平台适配', icon: Connection,
    pages: [
      { id: 'data-pools', label: '数据池' },
      { id: 'platform-management', label: '平台管理' },
      { id: 'platform-case-generate', label: '生成平台用例' },
      { id: 'platform-cases', label: '平台用例管理' },
      { id: 'platform-upload', label: '上传至测试平台' },
    ],
  },
  {
    id: 'ai', label: 'AI 配置', icon: Cpu,
    pages: [
      { id: 'agent-configs', label: 'Agent 配置' },
      { id: 'prompts', label: '提示词管理', configurable: true },
      { id: 'models', label: '模型配置' },
      { id: 'dsh-settings', label: 'DSH 配置' },
    ],
  },
  {
    id: 'system', label: '系统管理', icon: Operation,
    pages: [
      { id: 'spaces', label: '项目管理' },
      { id: 'users', label: '用户管理' },
      { id: 'page-permissions', label: '页面权限' },
    ],
  },
]

export function pageId(path: string) {
  return path.split('/')[1]?.toLowerCase() ?? ''
}
