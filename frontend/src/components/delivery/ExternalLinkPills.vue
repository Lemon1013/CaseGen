<script setup lang="ts">
import { computed } from 'vue'
import { ElMessage } from 'element-plus'
import { CopyDocument, Link } from '@element-plus/icons-vue'
import type { ExternalLinkItem } from '../../api/requirements'
import { copyText } from '../../utils/clipboard'

interface DisplayLink {
  kind: 'requirement' | 'defect'
  label: string
  url: string
}

const props = withDefaults(
  defineProps<{
    requirementLinks?: ExternalLinkItem[]
    defectLinks?: ExternalLinkItem[]
    compact?: boolean
    maxVisible?: number
    copyable?: boolean
    emptyText?: string
  }>(),
  {
    requirementLinks: () => [],
    defectLinks: () => [],
    compact: false,
    maxVisible: 0,
    copyable: false,
    emptyText: '-',
  },
)

function isSafeHttpUrl(raw?: string | null): boolean {
  const cleaned = (raw || '').trim()
  if (!cleaned) return false
  try {
    const parsed = new URL(cleaned)
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.host)
  } catch {
    return false
  }
}

const allLinks = computed<DisplayLink[]>(() => {
  const req = (props.requirementLinks || [])
    .filter((item) => isSafeHttpUrl(item.url))
    .map((item) => ({
      kind: 'requirement' as const,
      label: item.label || item.url,
      url: item.url.trim(),
    }))
  const defect = (props.defectLinks || [])
    .filter((item) => isSafeHttpUrl(item.url))
    .map((item) => ({
      kind: 'defect' as const,
      label: item.label || item.url,
      url: item.url.trim(),
    }))
  return [...req, ...defect]
})

const visibleLinks = computed(() => {
  if (!props.maxVisible || props.maxVisible <= 0) return allLinks.value
  return allLinks.value.slice(0, props.maxVisible)
})

const hiddenLinks = computed(() => {
  if (!props.maxVisible || props.maxVisible <= 0) return []
  return allLinks.value.slice(props.maxVisible)
})

async function handleCopy(url: string) {
  const ok = await copyText(url)
  if (ok) {
    ElMessage.success('已复制链接')
  } else {
    ElMessage.warning('复制失败，请手动复制')
  }
}
</script>

<template>
  <div v-if="allLinks.length" class="link-pills" :class="{ 'link-pills--compact': compact }" @click.stop>
    <span
      v-for="(item, idx) in visibleLinks"
      :key="`${item.kind}-${idx}-${item.url}`"
      class="link-pill"
      :class="item.kind === 'requirement' ? 'link-pill--req' : 'link-pill--defect'"
    >
      <a
        :href="item.url"
        target="_blank"
        rel="noopener noreferrer"
        class="link-pill-anchor"
        :title="`${item.kind === 'requirement' ? '需求平台' : '缺陷平台'}：${item.url}`"
        @click.stop
      >
        <span class="link-pill-kind">{{ item.kind === 'requirement' ? '需' : '缺' }}</span>
        <span class="link-pill-label">{{ item.label }}</span>
        <el-icon class="link-pill-icon" :size="11"><Link /></el-icon>
      </a>
      <button
        v-if="copyable"
        type="button"
        class="link-pill-copy"
        title="复制链接"
        aria-label="复制链接"
        @click.stop.prevent="handleCopy(item.url)"
      >
        <el-icon :size="11"><CopyDocument /></el-icon>
      </button>
    </span>

    <el-popover
      v-if="hiddenLinks.length"
      placement="bottom-start"
      :width="320"
      trigger="click"
    >
      <template #reference>
        <button type="button" class="link-pill-more" @click.stop>
          +{{ hiddenLinks.length }}
        </button>
      </template>
      <div class="link-popover-list" @click.stop>
        <div
          v-for="(item, idx) in hiddenLinks"
          :key="`more-${item.kind}-${idx}-${item.url}`"
          class="link-popover-item"
        >
          <span
            class="link-pill-kind"
            :class="item.kind === 'requirement' ? 'is-req' : 'is-defect'"
          >
            {{ item.kind === 'requirement' ? '需' : '缺' }}
          </span>
          <a
            :href="item.url"
            target="_blank"
            rel="noopener noreferrer"
            class="link-popover-anchor"
            :title="item.url"
          >
            {{ item.label }}
          </a>
          <button
            type="button"
            class="link-pill-copy"
            title="复制链接"
            @click.stop.prevent="handleCopy(item.url)"
          >
            <el-icon :size="12"><CopyDocument /></el-icon>
          </button>
        </div>
      </div>
    </el-popover>
  </div>
  <span v-else class="link-pills-empty">{{ emptyText }}</span>
</template>

<style scoped>
.link-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.link-pills--compact {
  gap: 4px;
}

.link-pill {
  display: inline-flex;
  align-items: center;
  border-radius: 999px;
  border: 1px solid var(--cg-border);
  font-size: 12px;
  line-height: 1.2;
  max-width: 220px;
  overflow: hidden;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.link-pills--compact .link-pill {
  font-size: 11.5px;
  max-width: 170px;
}

.link-pill--req {
  background: #ecfdf5;
  border-color: #a7f3d0;
  color: #065f46;
}

.link-pill--req:hover {
  border-color: #10b981;
}

.link-pill--defect {
  background: #fffbeb;
  border-color: #fde68a;
  color: #92400e;
}

.link-pill--defect:hover {
  border-color: #f59e0b;
}

.link-pill-anchor {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  color: inherit;
  text-decoration: none;
  min-width: 0;
}

.link-pill-kind {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  font-weight: 700;
  padding: 1px 4px;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.08);
  flex-shrink: 0;
}

.link-pill-kind.is-req {
  background: #d1fae5;
  color: #065f46;
}

.link-pill-kind.is-defect {
  background: #fef3c7;
  color: #92400e;
}

.link-pill-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.link-pill-icon {
  flex-shrink: 0;
  opacity: 0.7;
}

.link-pill-copy {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-left: 1px solid rgba(0, 0, 0, 0.08);
  background: transparent;
  color: inherit;
  padding: 3px 6px;
  cursor: pointer;
  opacity: 0.75;
}

.link-pill-copy:hover {
  opacity: 1;
  background: rgba(0, 0, 0, 0.05);
}

.link-pill-more {
  border: 1px solid var(--cg-border);
  background: var(--cg-surface-muted);
  color: var(--cg-text-secondary);
  border-radius: 999px;
  padding: 2px 7px;
  font-size: 11px;
  font-family: var(--cg-font-mono);
  cursor: pointer;
}

.link-pill-more:hover {
  border-color: var(--cg-accent-brand);
  color: var(--cg-accent-brand-deep);
}

.link-popover-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.link-popover-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}

.link-popover-anchor {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--cg-text);
  text-decoration: none;
}

.link-popover-anchor:hover {
  color: var(--cg-accent-brand-deep);
  text-decoration: underline;
}

.link-pills-empty {
  color: var(--cg-text-muted);
  font-size: 12.5px;
}
</style>
