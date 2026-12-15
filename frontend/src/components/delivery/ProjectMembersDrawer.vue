<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  createProjectMember,
  deleteProjectMember,
  listProjectMembers,
  updateProjectMember,
  type ImProviderType,
  type MemberRoleType,
  type ProjectMemberItem,
} from '../../api/im'

const props = defineProps<{
  modelValue: boolean
  projectId: number | null
  projectName?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const ROLE_LABELS: Record<string, string> = {
  owner: '负责人',
  pm: '产品',
  dev: '开发',
  qa: '测试',
}

const loading = ref(false)
const saving = ref(false)
const members = ref<ProjectMemberItem[]>([])
const editingId = ref<number | null>(null)

const form = reactive({
  name: '',
  role: 'qa' as MemberRoleType,
  im_provider: 'wps' as ImProviderType,
  im_user_id: '',
  im_account: '',
  auto_invite_to_group: true,
})

function resetForm() {
  editingId.value = null
  form.name = ''
  form.role = 'qa'
  form.im_provider = 'wps'
  form.im_user_id = ''
  form.im_account = ''
  form.auto_invite_to_group = true
}

function startEdit(row: ProjectMemberItem) {
  editingId.value = row.id
  form.name = row.name
  form.role = (row.role as MemberRoleType) || 'qa'
  form.im_provider = (row.im_provider as ImProviderType) || 'wps'
  form.im_user_id = row.im_user_id
  form.im_account = row.im_account
  form.auto_invite_to_group = row.auto_invite_to_group
}

async function load() {
  if (!props.modelValue || !props.projectId) return
  loading.value = true
  try {
    members.value = await listProjectMembers(props.projectId)
  } catch (e) {
    ElMessage.error((e as Error).message || '加载项目人员失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.projectId] as const,
  ([visible, pid]) => {
    if (visible && pid) {
      resetForm()
      void load()
    }
  },
  { immediate: true },
)

async function submitMember() {
  if (!props.projectId) return
  if (!form.name.trim() || !form.im_user_id.trim()) {
    ElMessage.warning('请填写姓名和 IM 用户 ID')
    return
  }
  saving.value = true
  try {
    if (editingId.value) {
      await updateProjectMember(props.projectId, editingId.value, {
        name: form.name.trim(),
        role: form.role,
        im_provider: form.im_provider,
        im_user_id: form.im_user_id.trim(),
        im_account: form.im_account.trim(),
        auto_invite_to_group: form.auto_invite_to_group,
      })
      ElMessage.success('人员信息已更新')
    } else {
      await createProjectMember(props.projectId, {
        name: form.name.trim(),
        role: form.role,
        im_provider: form.im_provider,
        im_user_id: form.im_user_id.trim(),
        im_account: form.im_account.trim(),
        auto_invite_to_group: form.auto_invite_to_group,
      })
      ElMessage.success('已添加项目人员')
    }
    resetForm()
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '保存人员失败')
  } finally {
    saving.value = false
  }
}

async function toggleAutoInvite(row: ProjectMemberItem, val: unknown) {
  if (!props.projectId) return
  try {
    await updateProjectMember(props.projectId, row.id, { auto_invite_to_group: Boolean(val) })
    row.auto_invite_to_group = Boolean(val)
  } catch (e) {
    ElMessage.error((e as Error).message || '更新失败')
  }
}

async function removeMember(row: ProjectMemberItem) {
  if (!props.projectId) return
  try {
    await ElMessageBox.confirm(`确认从项目移除「${row.name}」？`, '移除人员', {
      type: 'warning',
      confirmButtonText: '确认移除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await deleteProjectMember(props.projectId, row.id)
    if (editingId.value === row.id) resetForm()
    ElMessage.success('已移除')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message || '移除失败')
  }
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    :title="`项目人员与 IM 拉群名单 · ${projectName || ''}`"
    size="min(880px, 92vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-loading="loading" class="pm-wrap">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="当该项目收到新版本交付并启用 IM 群聊通知时，机器人将自动创建版本需求分析群并邀请下方开启「自动拉群」的成员。"
        style="margin-bottom: 14px"
      />

      <div class="pm-form-card">
        <el-form label-position="top">
          <el-row :gutter="10">
            <el-col :span="6">
              <el-form-item label="姓名" required>
                <el-input v-model="form.name" placeholder="如 张三" />
              </el-form-item>
            </el-col>
            <el-col :span="5">
              <el-form-item label="角色">
                <el-select v-model="form.role" style="width: 100%">
                  <el-option label="负责人" value="owner" />
                  <el-option label="产品 (PM)" value="pm" />
                  <el-option label="开发 (Dev)" value="dev" />
                  <el-option label="测试 (QA)" value="qa" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :span="5">
              <el-form-item label="IM 平台">
                <el-select v-model="form.im_provider" style="width: 100%">
                  <el-option label="WPS 协作" value="wps" />
                  <el-option label="企业微信" value="wecom" disabled />
                  <el-option label="飞书" value="feishu" disabled />
                  <el-option label="钉钉" value="dingtalk" disabled />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="IM 用户 ID (open_id / user_id)" required>
                <el-input v-model="form.im_user_id" placeholder="WPS 成员 ID" />
              </el-form-item>
            </el-col>
          </el-row>
          <el-row :gutter="10" align="middle">
            <el-col :span="10">
              <el-form-item label="工号 / 邮箱（可选备注）">
                <el-input v-model="form.im_account" placeholder="zhangsan@company.com" />
              </el-form-item>
            </el-col>
            <el-col :span="6">
              <el-form-item label="新版本自动拉群">
                <el-switch v-model="form.auto_invite_to_group" />
              </el-form-item>
            </el-col>
            <el-col :span="8" style="display: flex; justify-content: flex-end; gap: 8px; padding-top: 8px">
              <el-button v-if="editingId" @click="resetForm">取消编辑</el-button>
              <el-button type="primary" :loading="saving" @click="submitMember">
                {{ editingId ? '更新人员' : '+ 添加人员' }}
              </el-button>
            </el-col>
          </el-row>
        </el-form>
      </div>

      <el-table :data="members" row-key="id" empty-text="暂无项目人员，请在上方添加">
        <el-table-column prop="name" label="姓名" min-width="110" />
        <el-table-column label="角色" width="90">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ ROLE_LABELS[row.role] || row.role }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="IM 平台" width="90">
          <template #default="{ row }">{{ String(row.im_provider || '').toUpperCase() }}</template>
        </el-table-column>
        <el-table-column prop="im_user_id" label="IM 用户 ID" min-width="160" show-overflow-tooltip>
          <template #default="{ row }"><span class="font-mono">{{ row.im_user_id }}</span></template>
        </el-table-column>
        <el-table-column prop="im_account" label="邮箱/工号" min-width="140" show-overflow-tooltip />
        <el-table-column label="自动拉群" width="96">
          <template #default="{ row }">
            <el-switch :model-value="row.auto_invite_to_group" @change="(val: unknown) => toggleAutoInvite(row, val)" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="startEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="removeMember(row)">移除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </el-drawer>
</template>

<style scoped>
.pm-form-card {
  padding: 14px 14px 2px;
  border: 1px solid var(--cg-border);
  border-radius: 8px;
  background: var(--cg-surface-muted);
  margin-bottom: 14px;
}
</style>
