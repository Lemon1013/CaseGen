<script setup lang="ts">
import { computed } from 'vue'
import { Delete, Link, Plus } from '@element-plus/icons-vue'
import type { ExternalLinkItem } from '../../api/requirements'

const props = withDefaults(
  defineProps<{
    modelValue: ExternalLinkItem[]
    addLabel?: string
    labelPlaceholder?: string
    urlPlaceholder?: string
    maxLinks?: number
    emptyText?: string
  }>(),
  {
    addLabel: '添加链接',
    labelPlaceholder: '单号或标题，如 REQ-1024（可选）',
    urlPlaceholder: 'https://...',
    maxLinks: 20,
    emptyText: '暂未关联链接',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: ExternalLinkItem[]]
}>()

const rows = computed(() => props.modelValue || [])
const canAdd = computed(() => rows.value.length < props.maxLinks)

function isValidHttpUrl(raw: string): boolean {
  const cleaned = raw.trim()
  if (!cleaned) return true
  try {
    const parsed = new URL(cleaned)
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.host)
  } catch {
    return false
  }
}

function updateRow(index: number, field: 'label' | 'url', value: string) {
  const next = rows.value.map((item, idx) =>
    idx === index ? { ...item, [field]: value } : { ...item },
  )
  emit('update:modelValue', next)
}

function addRow() {
  if (!canAdd.value) return
  emit('update:modelValue', [...rows.value, { label: '', url: '' }])
}

function removeRow(index: number) {
  emit(
    'update:modelValue',
    rows.value.filter((_, idx) => idx !== index),
  )
}
</script>

<template>
  <div class="links-editor">
    <div v-if="!rows.length" class="links-empty">
      <span>{{ emptyText }}</span>
    </div>
    <div v-for="(item, idx) in rows" :key="idx" class="link-row">
      <div class="link-row-inputs">
        <el-input
          :model-value="item.label"
          size="small"
          maxlength="120"
          :placeholder="labelPlaceholder"
          class="link-label-input"
          @update:model-value="updateRow(idx, 'label', $event)"
        />
        <el-input
          :model-value="item.url"
          size="small"
          maxlength="2048"
          :placeholder="urlPlaceholder"
          :prefix-icon="Link"
          class="link-url-input"
          :class="{ 'is-invalid': item.url.trim() && !isValidHttpUrl(item.url) }"
          @update:model-value="updateRow(idx, 'url', $event)"
        />
        <el-button
          link
          type="danger"
          size="small"
          :icon="Delete"
          aria-label="删除链接"
          @click="removeRow(idx)"
        />
      </div>
      <div v-if="item.url.trim() && !isValidHttpUrl(item.url)" class="link-error">
        请输入以 http:// 或 https:// 开头的有效链接地址
      </div>
    </div>
    <div class="links-footer">
      <el-button size="small" plain :icon="Plus" :disabled="!canAdd" @click="addRow">
        {{ addLabel }}
      </el-button>
      <span class="links-count">{{ rows.length }} / {{ maxLinks }}</span>
    </div>
  </div>
</template>

<style scoped>
.links-editor {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.links-empty {
  font-size: 12px;
  color: var(--cg-text-muted);
  padding: 6px 10px;
  border: 1px dashed var(--cg-border);
  border-radius: var(--cg-radius-sm);
  background: var(--cg-surface-muted);
}

.link-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.link-row-inputs {
  display: grid;
  grid-template-columns: minmax(140px, 0.9fr) minmax(200px, 1.4fr) auto;
  gap: 8px;
  align-items: center;
}

.link-url-input.is-invalid :deep(.el-input__wrapper) {
  box-shadow: 0 0 0 1px var(--cg-danger) inset !important;
}

.link-error {
  font-size: 11.5px;
  color: var(--cg-danger);
  padding-left: 2px;
}

.links-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.links-count {
  font-size: 11.5px;
  font-family: var(--cg-font-mono);
  color: var(--cg-text-muted);
}

@media (max-width: 640px) {
  .link-row-inputs {
    grid-template-columns: 1fr auto;
  }

  .link-label-input {
    grid-column: 1 / -1;
  }
}
</style>
