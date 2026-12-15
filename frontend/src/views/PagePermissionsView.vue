<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Lock } from '@element-plus/icons-vue'
import { getPagePermissions, savePagePermissions } from '../api/auth'
import { navigation } from '../navigation'

const groups = navigation.map(group => ({
  ...group, pages: group.pages.filter(page => page.configurable),
})).filter(group => group.pages.length)
const defaults = groups.flatMap(group => group.pages.map(page => page.id))
const selected = ref<string[]>([])
const saved = ref<string[]>([])
const loading = ref(true)
const saving = ref(false)
const loadError = ref(false)
const dirty = computed(() => defaults.some(id => selected.value.includes(id) !== saved.value.includes(id)))

function toggleGroup(ids: string[], checked: boolean) {
  const rest = selected.value.filter(id => !ids.includes(id))
  selected.value = checked ? [...rest, ...ids] : rest
}

const rows = computed(() => groups.map(group => {
  const ids = group.pages.map(page => page.id)
  const count = ids.filter(id => selected.value.includes(id)).length
  return { ...group, ids, count }
}))

async function load() {
  loading.value = true
  loadError.value = false
  try {
    saved.value = (await getPagePermissions()).enabled
    selected.value = [...saved.value]
  } catch {
    loadError.value = true
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const enabled = defaults.filter(id => selected.value.includes(id))
    saved.value = (await savePagePermissions(enabled)).enabled
    ElMessage.success('已更新所有普通用户的页面权限')
  } catch (error) {
    ElMessage.error((error as Error).message || '保存失败，请重试')
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <section v-loading="loading" class="permissions">
    <el-result v-if="loadError" icon="warning" title="页面权限加载失败">
      <template #extra><el-button @click="load">重新加载</el-button></template>
    </el-result>
    <template v-else-if="!loading">
      <header>
        <div>
          <h2>普通用户 <span>已开放 {{ selected.length }} / {{ defaults.length }} 个页面</span></h2>
          <p>勾选页面后，普通用户也能访问对应的详情页。项目可见范围保持不变。</p>
        </div>
        <div class="actions">
          <el-button :disabled="saving || selected.length === defaults.length" @click="selected = [...defaults]">
            恢复默认
          </el-button>
          <el-button type="primary" :loading="saving" :disabled="!dirty" @click="save">保存更改</el-button>
        </div>
      </header>
      <div class="row heading"><span>导航分组</span><span>可访问页面</span></div>
      <div v-for="group in rows" :key="group.id" class="row">
        <el-checkbox
          class="group" :model-value="group.count === group.ids.length" :disabled="saving"
          :indeterminate="group.count > 0 && group.count < group.ids.length"
          @change="toggleGroup(group.ids, Boolean($event))"
        >{{ group.label }}</el-checkbox>
        <el-checkbox-group v-model="selected" :disabled="saving" :aria-label="group.label">
          <el-checkbox v-for="page in group.pages" :key="page.id" :value="page.id">{{ page.label }}</el-checkbox>
        </el-checkbox-group>
      </div>
      <el-alert v-if="!selected.length" type="warning" :closable="false" show-icon
        title="全部关闭后，普通用户只能进入账号安全页面或退出登录。"
      />
      <footer>
        <el-icon><Lock /></el-icon>
        <span>数据看板、平台适配、系统管理和其他 AI 配置仅限管理员访问。</span>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.permissions {
  max-width: 1080px;
  min-height: 220px;
  background: var(--cg-surface);
  border: 1px solid var(--cg-border);
  border-radius: var(--cg-radius-lg);
  box-shadow: var(--cg-shadow);
  overflow: hidden;
}
header, h2, footer, .actions { display: flex; align-items: center; }
header { justify-content: space-between; flex-wrap: wrap; gap: 16px; padding: 24px; }
h2 { margin: 0; gap: 14px; font-size: 18px; }
h2 span { font-size: 13px; color: #047857; font-weight: 500; }
p, footer { font-size: 13px; color: var(--cg-text-secondary); line-height: 1.6; }
p { margin: 7px 0 0; }
.row {
  display: grid;
  grid-template-columns: minmax(155px, 25%) 1fr;
  align-items: center;
  border-block: 1px solid var(--cg-border);
  margin-bottom: -1px;
  padding: 20px 24px;
}
.heading { background: var(--cg-bg); font-size: 13px; color: var(--cg-text-secondary); padding-block: 12px; }
.group { font-weight: 600; }
.el-checkbox-group { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); }
.el-checkbox { margin: 0; }
.el-checkbox :deep(.el-checkbox__label) { color: var(--cg-text); }
footer { gap: 8px; padding: 18px 24px; }
@media (max-width: 860px) {
  .heading { display: none; }
  .row { grid-template-columns: 1fr; gap: 6px; }
  .el-checkbox-group { padding-left: 22px; }
}
</style>
