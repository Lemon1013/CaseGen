<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument } from '@element-plus/icons-vue'
import {
  createImChannel,
  deleteImChannel,
  listImChannels,
  testImChannel,
  updateImChannel,
  type ImChannelItem,
  type ImProviderType,
} from '../../api/im'
import { copyText } from '../../utils/clipboard'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  updated: []
}>()

const loading = ref(false)
const saving = ref(false)
const testingId = ref<number | null>(null)
const deletingId = ref<number | null>(null)
const channels = ref<ImChannelItem[]>([])
const editing = ref<ImChannelItem | null>(null)

const form = reactive({
  name: 'WPS 协作需求监控机器人',
  provider: 'wps' as ImProviderType,
  base_url: 'https://openapi.wps.cn',
  app_id: '',
  app_secret: '',
  callback_secret: '',
  public_base_url: '',
  is_enabled: true,
  is_default: true,
})

function resetForm() {
  editing.value = null
  form.name = 'WPS 协作需求监控机器人'
  form.provider = 'wps'
  form.base_url = 'https://openapi.wps.cn'
  form.app_id = ''
  form.app_secret = ''
  form.callback_secret = ''
  form.public_base_url = window.location.origin
  form.is_enabled = true
  form.is_default = channels.value.length === 0
}

function selectForEdit(row: ImChannelItem) {
  editing.value = row
  form.name = row.name
  form.provider = (row.provider as ImProviderType) || 'wps'
  form.base_url = row.base_url
  form.app_id = row.app_id
  form.app_secret = ''
  form.callback_secret = ''
  form.public_base_url = row.public_base_url
  form.is_enabled = row.is_enabled
  form.is_default = row.is_default
}

async function load() {
  if (!props.modelValue) return
  loading.value = true
  try {
    channels.value = await listImChannels()
    if (editing.value) {
      const refreshed = channels.value.find((c) => c.id === editing.value?.id)
      if (refreshed) selectForEdit(refreshed)
      else resetForm()
    } else if (channels.value.length > 0) {
      selectForEdit(channels.value[0])
    } else {
      resetForm()
    }
  } catch (e) {
    ElMessage.error((e as Error).message || '加载 IM 机器人配置失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) void load()
  },
  { immediate: true },
)

async function save() {
  if (!form.name.trim()) {
    ElMessage.warning('请填写通道名称')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      const updated = await updateImChannel(editing.value.id, {
        name: form.name.trim(),
        provider: form.provider,
        base_url: form.base_url.trim(),
        app_id: form.app_id.trim(),
        app_secret: form.app_secret.trim() || undefined,
        callback_secret: form.callback_secret.trim() || undefined,
        public_base_url: form.public_base_url.trim(),
        is_enabled: form.is_enabled,
        is_default: form.is_default,
      })
      editing.value = updated
      ElMessage.success('IM 机器人通道已更新')
    } else {
      const created = await createImChannel({
        name: form.name.trim(),
        provider: form.provider,
        base_url: form.base_url.trim(),
        app_id: form.app_id.trim(),
        app_secret: form.app_secret.trim(),
        callback_secret: form.callback_secret.trim(),
        public_base_url: form.public_base_url.trim(),
        is_enabled: form.is_enabled,
        is_default: form.is_default,
      })
      editing.value = created
      ElMessage.success('IM 机器人通道已创建')
    }
    await load()
    emit('updated')
  } catch (e) {
    ElMessage.error((e as Error).message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function runTest(row: ImChannelItem) {
  testingId.value = row.id
  try {
    const res = await testImChannel(row.id)
    if (res.ok) ElMessage.success(res.message)
    else ElMessage.warning(res.message)
  } catch (e) {
    ElMessage.error((e as Error).message || '连通性测试失败')
  } finally {
    testingId.value = null
  }
}

async function remove(row: ImChannelItem) {
  try {
    await ElMessageBox.confirm(`确认删除 IM 机器人通道「${row.name}」？`, '删除通道', {
      type: 'warning',
      confirmButtonText: '确认删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  deletingId.value = row.id
  try {
    await deleteImChannel(row.id)
    if (editing.value?.id === row.id) editing.value = null
    ElMessage.success('通道已删除')
    await load()
    emit('updated')
  } catch (e) {
    ElMessage.error((e as Error).message || '删除失败')
  } finally {
    deletingId.value = null
  }
}

async function copyCallbackUrl(row: ImChannelItem) {
  const full = `${window.location.origin}${row.callback_endpoint}`
  await copyText(full)
  ElMessage.success('事件回调地址已复制')
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    title="全局 IM 机器人配置"
    size="min(980px, 94vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-loading="loading" class="im-layout">
      <section class="im-panel">
        <div class="im-panel-head">
          <div>
            <h3 class="im-panel-title">已配置通道（{{ channels.length }}）</h3>
            <p class="im-panel-desc">统一管理 WPS 协作机器人凭证，供各项目需求监控自动拉群与推送链接复用。</p>
          </div>
          <el-button type="primary" size="small" @click="resetForm">+ 新增通道</el-button>
        </div>

        <el-empty v-if="!channels.length" description="暂无 IM 机器人通道，请在右侧新增" :image-size="64" />
        <div v-else class="im-list">
          <div
            v-for="item in channels"
            :key="item.id"
            class="im-item"
            :class="{ active: editing?.id === item.id, disabled: !item.is_enabled }"
            @click="selectForEdit(item)"
          >
            <div class="im-item-head">
              <strong>{{ item.name }}</strong>
              <div class="im-item-tags">
                <el-tag size="small" effect="plain">{{ item.provider.toUpperCase() }}</el-tag>
                <el-tag v-if="item.is_default" size="small" type="success">默认</el-tag>
                <el-tag v-if="!item.is_enabled" size="small" type="info">停用</el-tag>
              </div>
            </div>
            <div class="im-item-meta font-mono">{{ item.base_url || '未填写网关地址' }}</div>
            <div class="im-item-actions" @click.stop>
              <el-button size="small" link type="primary" :loading="testingId === item.id" @click="runTest(item)">
                测试连接
              </el-button>
              <el-button size="small" link :icon="CopyDocument" @click="copyCallbackUrl(item)">
                复制回调地址
              </el-button>
              <el-button size="small" link type="danger" :loading="deletingId === item.id" @click="remove(item)">
                删除
              </el-button>
            </div>
          </div>
        </div>
      </section>

      <section class="im-panel">
        <div class="im-panel-head">
          <div>
            <h3 class="im-panel-title">{{ editing ? `编辑通道 · ${editing.name}` : '新建 IM 机器人通道' }}</h3>
            <p class="im-panel-desc">密钥在服务端加密/隐藏存储，编辑时留空则保持原有密钥不变。</p>
          </div>
        </div>

        <el-form label-position="top">
          <el-row :gutter="12">
            <el-col :span="14">
              <el-form-item label="通道名称" required>
                <el-input v-model="form.name" placeholder="如 WPS 协作需求监控机器人" />
              </el-form-item>
            </el-col>
            <el-col :span="10">
              <el-form-item label="IM 平台类型">
                <el-select v-model="form.provider" style="width: 100%">
                  <el-option label="WPS 协作 (wps)" value="wps" />
                  <el-option label="企业微信 (后续支持)" value="wecom" disabled />
                  <el-option label="飞书 (后续支持)" value="feishu" disabled />
                  <el-option label="钉钉 (后续支持)" value="dingtalk" disabled />
                </el-select>
              </el-form-item>
            </el-col>
          </el-row>

          <el-form-item label="开放平台 API 网关地址 (Base URL)">
            <el-input v-model="form.base_url" placeholder="https://openapi.wps.cn（私有化部署可填内网网关）" />
          </el-form-item>

          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="App ID">
                <el-input v-model="form.app_id" placeholder="WPS 应用 App ID" />
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item :label="`App Secret${editing?.has_app_secret ? '（已配置，留空保持）' : ''}`">
                <el-input v-model="form.app_secret" type="password" show-password placeholder="留空不修改" />
              </el-form-item>
            </el-col>
          </el-row>

          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item :label="`Callback Secret${editing?.has_callback_secret ? '（已配置，留空保持）' : ''}`">
                <el-input v-model="form.callback_secret" type="password" show-password placeholder="Phase 2 群聊回调验签密钥" />
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="CaseGen 外网/内网访问前缀 (Public Base URL)">
                <el-input v-model="form.public_base_url" placeholder="http://casegen.company.local:5051" />
              </el-form-item>
            </el-col>
          </el-row>

          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="启用该通道">
                <el-switch v-model="form.is_enabled" />
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="设为全局默认通道">
                <el-switch v-model="form.is_default" />
              </el-form-item>
            </el-col>
          </el-row>

          <div class="im-form-footer">
            <el-button @click="emit('update:modelValue', false)">关闭</el-button>
            <el-button type="primary" :loading="saving" @click="save">
              {{ editing ? '保存修改' : '创建通道' }}
            </el-button>
          </div>
        </el-form>
      </section>
    </div>
  </el-drawer>
</template>

<style scoped>
.im-layout {
  display: grid;
  grid-template-columns: minmax(280px, 0.95fr) minmax(360px, 1.25fr);
  gap: 18px;
  min-height: 460px;
}

.im-panel {
  border: 1px solid var(--cg-border);
  border-radius: var(--cg-radius);
  padding: 16px;
  background: var(--cg-surface);
}

.im-panel-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 14px;
}

.im-panel-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
}

.im-panel-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.im-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.im-item {
  padding: 12px;
  border: 1px solid var(--cg-border);
  border-radius: 8px;
  background: var(--cg-surface-muted);
  cursor: pointer;
}

.im-item.active {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.im-item.disabled {
  opacity: 0.7;
}

.im-item-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.im-item-tags {
  display: flex;
  gap: 4px;
}

.im-item-meta {
  font-size: 12px;
  color: var(--cg-text-muted);
  margin: 6px 0;
  word-break: break-all;
}

.im-item-actions {
  display: flex;
  gap: 10px;
}

.im-form-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--cg-border);
}
</style>
