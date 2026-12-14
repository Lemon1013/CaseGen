<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument, Key, Plus, Refresh } from '@element-plus/icons-vue'
import {
  createServiceToken,
  deleteServiceToken,
  listServiceTokens,
  revokeServiceToken,
  type ServiceTokenItem,
} from '../../api/serviceTokens'
import { copyText } from '../../utils/clipboard'
import { formatDateTime as formatTime } from '../../utils/datetime'

const props = defineProps<{
  modelValue: boolean
  projectId: number | null
  projectName?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const loading = ref(false)
const creating = ref(false)
const items = ref<ServiceTokenItem[]>([])
const newlyCreatedToken = ref('')
const form = reactive({
  name: '',
  expires_in_days: 90 as number | null,
})

async function load() {
  if (!props.modelValue || !props.projectId) return
  loading.value = true
  try {
    items.value = await listServiceTokens(props.projectId)
  } catch (e) {
    ElMessage.error((e as Error).message || '加载服务账号 Token 失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.projectId] as const,
  ([visible, pid]) => {
    if (visible && pid) {
      newlyCreatedToken.value = ''
      form.name = ''
      form.expires_in_days = 90
      void load()
    }
  },
  { immediate: true },
)

async function submitCreate() {
  if (!props.projectId) return
  if (!form.name.trim()) {
    ElMessage.warning('请填写 Token 名称')
    return
  }
  creating.value = true
  try {
    const res = await createServiceToken(props.projectId, {
      name: form.name.trim(),
      scopes: ['req_monitor'],
      expires_in_days: form.expires_in_days || null,
    })
    newlyCreatedToken.value = res.token
    form.name = ''
    ElMessage.success('服务账号 Token 已创建，请立即复制保存')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '创建失败')
  } finally {
    creating.value = false
  }
}

async function copySecret() {
  if (!newlyCreatedToken.value) return
  await copyText(newlyCreatedToken.value)
  ElMessage.success('已复制明文 Token')
}

async function handleRevoke(row: ServiceTokenItem) {
  if (!props.projectId) return
  try {
    await ElMessageBox.confirm(`吊销服务账号 Token「${row.name}」？吊销后立即失效。`, '吊销确认', {
      type: 'warning',
      confirmButtonText: '吊销',
      cancelButtonText: '取消',
    })
    await revokeServiceToken(props.projectId, row.id)
    ElMessage.success('Token 已吊销')
    await load()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error((e as Error).message)
  }
}

async function handleDelete(row: ServiceTokenItem) {
  if (!props.projectId) return
  try {
    await ElMessageBox.confirm(`删除服务账号 Token 记录「${row.name}」？`, '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
    await deleteServiceToken(props.projectId, row.id)
    ElMessage.success('记录已删除')
    await load()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error((e as Error).message)
  }
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    :title="`服务账号 Token · ${projectName || ''}`"
    size="min(820px, 90vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="sa-body">
      <el-alert
        type="info"
        show-icon
        :closable="false"
        title="服务账号 Token 用于需求监控或自动化任务通过 Authorization: Bearer cg_sa_... 调用本项目版本与需求同步接口，严格隔离在当前项目内。"
        style="margin-bottom: 16px"
      />

      <el-card shadow="never" style="margin-bottom: 16px">
        <div class="sa-create-row">
          <el-input
            v-model="form.name"
            placeholder="Token 名称，如 req-monitor-bot"
            maxlength="100"
            clearable
            style="flex: 1"
          />
          <el-input-number
            v-model="form.expires_in_days"
            :min="1"
            :max="3650"
            placeholder="有效天数"
            controls-position="right"
            style="width: 140px"
          />
          <el-button type="primary" :icon="Plus" :loading="creating" @click="submitCreate">
            签发 Token
          </el-button>
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        </div>

        <el-alert
          v-if="newlyCreatedToken"
          type="warning"
          show-icon
          :closable="false"
          style="margin-top: 12px"
        >
          <template #title>
            <div class="sa-secret-box">
              <span>仅此一次展示明文，请妥善保存：</span>
              <code class="font-mono sa-secret-code">{{ newlyCreatedToken }}</code>
              <el-button size="small" type="primary" plain :icon="CopyDocument" @click="copySecret">
                复制
              </el-button>
            </div>
          </template>
        </el-alert>
      </el-card>

      <el-table v-loading="loading" :data="items" stripe size="small" empty-text="当前项目暂无服务账号 Token">
        <el-table-column prop="name" label="名称" min-width="140">
          <template #default="{ row }">
            <span class="sa-name"><el-icon><Key /></el-icon>{{ row.name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="token_prefix" label="前缀" width="145">
          <template #default="{ row }">
            <span class="font-mono">{{ row.token_prefix }}...</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_active ? 'success' : 'info'">
              {{ row.is_active ? '有效' : '已吊销' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="过期时间" width="160">
          <template #default="{ row }">
            {{ row.expires_at ? formatTime(row.expires_at) : '永不过期' }}
          </template>
        </el-table-column>
        <el-table-column label="最近使用" width="160">
          <template #default="{ row }">
            {{ row.last_used_at ? formatTime(row.last_used_at) : '尚未使用' }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <el-button v-if="row.is_active" link type="warning" @click="handleRevoke(row)">
              吊销
            </el-button>
            <el-button link type="danger" @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </el-drawer>
</template>

<style scoped>
.sa-create-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sa-secret-box {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sa-secret-code {
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--cg-surface-muted);
  word-break: break-all;
}

.sa-name {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
}
</style>
