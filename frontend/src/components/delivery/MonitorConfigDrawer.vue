<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { CopyDocument } from '@element-plus/icons-vue'
import {
  getMonitorConfig,
  testMonitorConfig,
  updateMonitorConfig,
  type MonitorConfigItem,
} from '../../api/reqMonitor'
import { listImChannels, type ImChannelItem } from '../../api/im'
import { copyText } from '../../utils/clipboard'

const props = defineProps<{
  modelValue: boolean
  projectId: number | null
  projectName?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [config: MonitorConfigItem]
}>()

const loading = ref(false)
const saving = ref(false)
const testing = ref<'artifactory' | 'jira' | 'notify' | null>(null)
const activeTab = ref('artifactory')
const cfgMeta = ref<MonitorConfigItem | null>(null)
const imChannels = ref<ImChannelItem[]>([])

const form = reactive({
  enabled: false,
  artifactory_url: '',
  artifactory_repo: '',
  path_pattern: '',
  version_regex: '(V?\\d+\\.\\d+\\.\\d+)',
  artifactory_token: '',
  webhook_secret: '',
  quiet_window_minutes: 5,
  completion_marker: '',

  jira_url: '',
  jira_auth_type: 'pat' as 'pat' | 'basic',
  jira_email: '',
  jira_token: '',
  jira_acceptance_field: '',
  jira_removed_statuses_text: "Won't Do, Rejected",

  noise_headings_text: '目录, 修订记录, 变更记录, 版本历史',
  diff_similarity_threshold: 0.45,
  first_version_top_k: 10,

  low_confidence_threshold: 0.6,
  low_confidence_tag: 'AI待确认',
  gitlab_enabled: false,
  gitlab_url: '',
  gitlab_project_id: '',
  gitlab_token: '',
  notify_webhook_url: '',
  im_notify_enabled: false,
  im_channel_id: null as number | null,
  im_group_name_template: '[{project_name}] {version} 需求分析群',
  im_notify_on_manual_upload: false,
})

async function load() {
  if (!props.modelValue || !props.projectId) return
  loading.value = true
  try {
    const [data, channels] = await Promise.all([
      getMonitorConfig(props.projectId),
      listImChannels().catch(() => [] as ImChannelItem[]),
    ])
    imChannels.value = channels
    cfgMeta.value = data
    form.enabled = data.enabled
    form.artifactory_url = data.artifactory_url
    form.artifactory_repo = data.artifactory_repo
    form.path_pattern = data.path_pattern
    form.version_regex = data.version_regex || '(V?\\d+\\.\\d+\\.\\d+)'
    form.artifactory_token = ''
    form.webhook_secret = ''
    form.quiet_window_minutes = data.quiet_window_minutes
    form.completion_marker = data.completion_marker

    form.jira_url = data.jira_url
    form.jira_auth_type = (data.jira_auth_type === 'basic' ? 'basic' : 'pat')
    form.jira_email = data.jira_email
    form.jira_token = ''
    form.jira_acceptance_field = data.jira_acceptance_field
    form.jira_removed_statuses_text = (data.jira_removed_statuses || []).join(', ')

    form.noise_headings_text = (data.noise_headings || []).join(', ')
    form.diff_similarity_threshold = data.diff_similarity_threshold
    form.first_version_top_k = data.first_version_top_k

    form.low_confidence_threshold = data.low_confidence_threshold
    form.low_confidence_tag = data.low_confidence_tag || 'AI待确认'
    form.gitlab_enabled = data.gitlab_enabled
    form.gitlab_url = data.gitlab_url
    form.gitlab_project_id = data.gitlab_project_id
    form.gitlab_token = ''
    form.notify_webhook_url = data.notify_webhook_url
    form.im_notify_enabled = Boolean(data.im_notify_enabled)
    form.im_channel_id = data.im_channel_id ?? null
    form.im_group_name_template = data.im_group_name_template || '[{project_name}] {version} 需求分析群'
    form.im_notify_on_manual_upload = Boolean(data.im_notify_on_manual_upload)
  } catch (e) {
    ElMessage.error((e as Error).message || '加载监控配置失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.projectId] as const,
  ([visible, pid]) => {
    if (visible && pid) {
      activeTab.value = 'artifactory'
      void load()
    }
  },
  { immediate: true },
)

async function save() {
  if (!props.projectId) return
  saving.value = true
  try {
    const splitCsv = (raw: string) =>
      raw
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean)
    const saved = await updateMonitorConfig(
      {
        enabled: form.enabled,
        artifactory_url: form.artifactory_url.trim(),
        artifactory_repo: form.artifactory_repo.trim(),
        path_pattern: form.path_pattern.trim(),
        version_regex: form.version_regex.trim(),
        artifactory_token: form.artifactory_token.trim() || undefined,
        webhook_secret: form.webhook_secret.trim() || undefined,
        quiet_window_minutes: form.quiet_window_minutes,
        completion_marker: form.completion_marker.trim(),
        jira_url: form.jira_url.trim(),
        jira_auth_type: form.jira_auth_type,
        jira_email: form.jira_email.trim(),
        jira_token: form.jira_token.trim() || undefined,
        jira_acceptance_field: form.jira_acceptance_field.trim(),
        jira_removed_statuses: splitCsv(form.jira_removed_statuses_text),
        noise_headings: splitCsv(form.noise_headings_text),
        diff_similarity_threshold: form.diff_similarity_threshold,
        first_version_top_k: form.first_version_top_k,
        low_confidence_threshold: form.low_confidence_threshold,
        low_confidence_tag: form.low_confidence_tag.trim() || 'AI待确认',
        gitlab_enabled: form.gitlab_enabled,
        gitlab_url: form.gitlab_url.trim(),
        gitlab_project_id: form.gitlab_project_id.trim(),
        gitlab_token: form.gitlab_token.trim() || undefined,
        notify_webhook_url: form.notify_webhook_url.trim(),
        im_notify_enabled: form.im_notify_enabled,
        im_channel_id: form.im_channel_id ?? null,
        im_group_name_template: form.im_group_name_template.trim() || '[{project_name}] {version} 需求分析群',
        im_notify_on_manual_upload: form.im_notify_on_manual_upload,
      },
      props.projectId,
    )
    cfgMeta.value = saved
    form.artifactory_token = ''
    form.webhook_secret = ''
    form.jira_token = ''
    form.gitlab_token = ''
    ElMessage.success('需求监控配置已保存')
    emit('saved', saved)
  } catch (e) {
    ElMessage.error((e as Error).message || '保存配置失败')
  } finally {
    saving.value = false
  }
}

async function runTest(target: 'artifactory' | 'jira' | 'notify') {
  if (!props.projectId) return
  testing.value = target
  try {
    const res = await testMonitorConfig(target, props.projectId)
    if (res.ok) ElMessage.success(res.message)
    else ElMessage.warning(res.message)
  } catch (e) {
    ElMessage.error((e as Error).message || '测试失败')
  } finally {
    testing.value = null
  }
}

async function copyWebhookUrl() {
  if (!props.projectId) return
  const full = `${window.location.origin}/api/req-monitor/webhook/artifactory?project_id=${props.projectId}`
  await copyText(full)
  ElMessage.success('Webhook 回调地址已复制')
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    :title="`需求监控配置 · ${projectName || ''}`"
    size="min(860px, 92vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-loading="loading" class="mc-body">
      <div class="mc-enable-bar">
        <div>
          <div class="mc-enable-title">启用自动化交付监控</div>
          <div class="mc-enable-desc">关闭时仍支持在「需求监控」页手工上传交付包联调；开启后允许接收 Artifactory Webhook 与 AQL 轮询。</div>
        </div>
        <el-switch v-model="form.enabled" />
      </div>

      <el-tabs v-model="activeTab">
        <el-tab-pane label="1. Artifactory 触发" name="artifactory">
          <el-form label-position="top">
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="Artifactory 地址">
                  <el-input v-model="form.artifactory_url" placeholder="https://artifactory.example.com/artifactory" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="仓库名 (Repo)">
                  <el-input v-model="form.artifactory_repo" placeholder="product-releases" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="路径模式">
                  <el-input v-model="form.path_pattern" placeholder="product/V*" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="版本号提取正则">
                  <el-input v-model="form.version_regex" class="font-mono" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item :label="`访问 Token${cfgMeta?.has_artifactory_token ? '（已配置，留空保持）' : ''}`">
                  <el-input v-model="form.artifactory_token" type="password" show-password placeholder="留空不修改" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item :label="`Webhook Secret${cfgMeta?.has_webhook_secret ? '（已配置，留空保持）' : ''}`">
                  <el-input v-model="form.webhook_secret" type="password" show-password placeholder="用于校验 X-Artifactory-Signature" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="静默等待窗口（分钟）">
                  <el-input-number v-model="form.quiet_window_minutes" :min="0" :max="120" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="完成标记文件名（可选）">
                  <el-input v-model="form.completion_marker" placeholder="如 _SUCCESS" />
                </el-form-item>
              </el-col>
            </el-row>
            <div class="mc-action-row">
              <el-button size="small" :icon="CopyDocument" @click="copyWebhookUrl">复制 Webhook 回调地址</el-button>
              <el-button size="small" type="primary" plain :loading="testing === 'artifactory'" @click="runTest('artifactory')">
                测试 Artifactory 连通性
              </el-button>
            </div>
          </el-form>
        </el-tab-pane>

        <el-tab-pane label="2. Jira 采集" name="jira">
          <el-form label-position="top">
            <el-form-item label="Jira 地址">
              <el-input v-model="form.jira_url" placeholder="https://jira.example.com" />
            </el-form-item>
            <el-row :gutter="12">
              <el-col :span="8">
                <el-form-item label="认证方式">
                  <el-select v-model="form.jira_auth_type" style="width: 100%">
                    <el-option label="PAT (Bearer Token)" value="pat" />
                    <el-option label="Basic (Email + Token)" value="basic" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="账号邮箱（Basic 时必填）">
                  <el-input v-model="form.jira_email" />
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item :label="`PAT / API Token${cfgMeta?.has_jira_token ? '（已配置）' : ''}`">
                  <el-input v-model="form.jira_token" type="password" show-password placeholder="留空不修改" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="验收标准自定义字段 ID">
                  <el-input v-model="form.jira_acceptance_field" placeholder="如 customfield_10042" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="判定为「移除」的状态列表（逗号分隔）">
                  <el-input v-model="form.jira_removed_statuses_text" />
                </el-form-item>
              </el-col>
            </el-row>
            <div class="mc-action-row">
              <el-button size="small" type="primary" plain :loading="testing === 'jira'" @click="runTest('jira')">
                测试 Jira 连通性
              </el-button>
            </div>
          </el-form>
        </el-tab-pane>

        <el-tab-pane label="3. 文档与对比规则" name="diff">
          <el-form label-position="top">
            <el-form-item label="去噪排除章节关键字（逗号分隔）">
              <el-input v-model="form.noise_headings_text" />
            </el-form-item>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="二轮章节相似度匹配阈值 (0.1 ~ 0.95)">
                  <el-slider v-model="form.diff_similarity_threshold" :min="0.1" :max="0.95" :step="0.05" show-input />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="首版全文检索 Top-K">
                  <el-input-number v-model="form.first_version_top_k" :min="1" :max="50" />
                </el-form-item>
              </el-col>
            </el-row>
          </el-form>
        </el-tab-pane>

        <el-tab-pane label="4. 同步与通知" name="sync">
          <el-form label-position="top">
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="低置信度阈值（低于则打人工确认标签）">
                  <el-slider v-model="form.low_confidence_threshold" :min="0" :max="1" :step="0.05" show-input />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="低置信度标签名">
                  <el-input v-model="form.low_confidence_tag" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="完成/失败通知 Webhook URL（兼容旧版单向机器人）">
              <div style="display: flex; gap: 8px; width: 100%">
                <el-input v-model="form.notify_webhook_url" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." />
                <el-button :loading="testing === 'notify'" @click="runTest('notify')">测试通知</el-button>
              </div>
            </el-form-item>
            <el-divider content-position="left">IM 自动拉群与双向机器人（WPS 协作等）</el-divider>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="收到版本后自动拉群并推送分析链接">
                  <el-switch v-model="form.im_notify_enabled" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="手动上传交付包时也触发拉群通知">
                  <el-switch v-model="form.im_notify_on_manual_upload" :disabled="!form.im_notify_enabled" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row v-if="form.im_notify_enabled" :gutter="12">
              <el-col :span="12">
                <el-form-item label="使用的 IM 机器人通道">
                  <el-select
                    v-model="form.im_channel_id"
                    clearable
                    placeholder="跟随全局默认通道"
                    style="width: 100%"
                  >
                    <el-option
                      v-for="ch in imChannels"
                      :key="ch.id"
                      :label="`${ch.name} (${ch.provider.toUpperCase()})${ch.is_default ? ' · 默认' : ''}`"
                      :value="ch.id"
                      :disabled="!ch.is_enabled"
                    />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="自动建群名称模板">
                  <el-input
                    v-model="form.im_group_name_template"
                    placeholder="[{project_name}] {version} 需求分析群"
                  />
                </el-form-item>
              </el-col>
            </el-row>
            <el-divider />
            <el-form-item label="启用 GitLab Markdown 快照镜像（可选）">
              <el-switch v-model="form.gitlab_enabled" />
            </el-form-item>
            <template v-if="form.gitlab_enabled">
              <el-row :gutter="12">
                <el-col :span="8">
                  <el-form-item label="GitLab 地址">
                    <el-input v-model="form.gitlab_url" placeholder="https://gitlab.example.com" />
                  </el-form-item>
                </el-col>
                <el-col :span="8">
                  <el-form-item label="Project ID / Path">
                    <el-input v-model="form.gitlab_project_id" />
                  </el-form-item>
                </el-col>
                <el-col :span="8">
                  <el-form-item :label="`Private Token${cfgMeta?.has_gitlab_token ? '（已配置）' : ''}`">
                    <el-input v-model="form.gitlab_token" type="password" show-password />
                  </el-form-item>
                </el-col>
              </el-row>
            </template>
          </el-form>
        </el-tab-pane>
      </el-tabs>

      <div class="mc-footer">
        <el-button @click="emit('update:modelValue', false)">关闭</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存监控配置</el-button>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.mc-enable-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  padding: 12px 14px;
  border: 1px solid var(--cg-border);
  border-radius: 8px;
  background: var(--cg-surface-muted);
  margin-bottom: 14px;
}

.mc-enable-title {
  font-weight: 600;
  font-size: 14px;
}

.mc-enable-desc {
  font-size: 12px;
  color: var(--cg-text-muted);
  margin-top: 2px;
}

.mc-action-row {
  display: flex;
  gap: 8px;
  margin-top: 4px;
}

.mc-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
  padding-top: 14px;
  border-top: 1px solid var(--cg-border);
}
</style>
