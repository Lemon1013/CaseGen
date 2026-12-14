<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Download, Search } from '@element-plus/icons-vue'
import {
  getDeliveryDiff,
  getDocumentMarkdown,
  monitorDocumentPreviewUrl,
  type MonitorDiffData,
  type MonitorDocumentItem,
  type MonitorDocumentMarkdown,
} from '../../api/reqMonitor'
import { useProjectStore } from '../../projectStore'
import MarkdownView from '../MarkdownView.vue'

const props = defineProps<{
  deliveryId: number
  mode: 'preview' | 'diff'
  documents: MonitorDocumentItem[]
  targetDocId?: number | null
  targetSectionLineage?: string | null
}>()

const projects = useProjectStore()
const selectedDocId = ref<number | null>(null)
const viewKind = ref<'markdown' | 'pdf'>('markdown')
const loadingDoc = ref(false)
const loadingDiff = ref(false)
const docContent = ref<MonitorDocumentMarkdown | null>(null)
const diffData = ref<MonitorDiffData | null>(null)
const searchText = ref('')
const onlySubstantive = ref(true)
const selectedUnitId = ref<number | null>(null)

const readableDocs = computed(() =>
  props.documents.filter((d) => d.doc_type !== 'MANIFEST'),
)

const activeDoc = computed(
  () => readableDocs.value.find((d) => d.id === selectedDocId.value) ?? readableDocs.value[0] ?? null,
)

const filteredSections = computed(() => {
  const secs = docContent.value?.sections ?? []
  const kw = searchText.value.trim().toLowerCase()
  if (!kw) return secs
  return secs.filter(
    (s) =>
      s.heading_path.toLowerCase().includes(kw) ||
      s.content_md.toLowerCase().includes(kw),
  )
})

const filteredUnits = computed(() => {
  const units = diffData.value?.change_units ?? []
  return units.filter((u) => {
    if (onlySubstantive.value && !u.substantive) return false
    if (selectedDocId.value && u.document_id && u.document_id !== selectedDocId.value) return false
    const kw = searchText.value.trim().toLowerCase()
    if (kw && !u.heading_path.toLowerCase().includes(kw) && !u.new_text.toLowerCase().includes(kw) && !u.old_text.toLowerCase().includes(kw)) {
      return false
    }
    return true
  })
})

const activeUnit = computed(
  () => filteredUnits.value.find((u) => u.id === selectedUnitId.value) ?? filteredUnits.value[0] ?? null,
)

const previewIframeUrl = computed(() => {
  if (!activeDoc.value) return ''
  return monitorDocumentPreviewUrl(props.deliveryId, activeDoc.value.id, projects.state.currentId, false)
})

const downloadFileUrl = computed(() => {
  if (!activeDoc.value) return ''
  return monitorDocumentPreviewUrl(props.deliveryId, activeDoc.value.id, projects.state.currentId, true)
})

async function loadDocument() {
  if (!activeDoc.value || !props.deliveryId) return
  loadingDoc.value = true
  try {
    docContent.value = await getDocumentMarkdown(props.deliveryId, activeDoc.value.id)
  } catch {
    docContent.value = null
  } finally {
    loadingDoc.value = false
  }
}

async function loadDiff() {
  if (!props.deliveryId) return
  loadingDiff.value = true
  try {
    diffData.value = await getDeliveryDiff(props.deliveryId)
    if (props.targetSectionLineage) {
      const hit = diffData.value.change_units.find(
        (u) => u.section_lineage_id === props.targetSectionLineage,
      )
      if (hit) {
        if (hit.document_id) selectedDocId.value = hit.document_id
        selectedUnitId.value = hit.id
      }
    }
  } catch {
    diffData.value = null
  } finally {
    loadingDiff.value = false
  }
}

watch(
  () => [props.deliveryId, props.mode, props.targetDocId, props.targetSectionLineage] as const,
  () => {
    if (props.targetDocId) {
      selectedDocId.value = props.targetDocId
    } else if (!selectedDocId.value && readableDocs.value.length) {
      selectedDocId.value = readableDocs.value[0].id
    }
    if (props.mode === 'diff') {
      void loadDiff()
    } else {
      void loadDocument()
    }
  },
  { immediate: true },
)

watch(selectedDocId, () => {
  if (props.mode === 'preview') {
    void loadDocument()
  }
})

function changeTypeTag(ct: string): 'success' | 'warning' | 'danger' | 'info' {
  if (ct === 'ADDED') return 'success'
  if (ct === 'DELETED') return 'danger'
  return 'warning'
}

function changeTypeText(ct: string): string {
  if (ct === 'ADDED') return '新增'
  if (ct === 'DELETED') return '删除'
  return '修改'
}

function diffStatusLabel(st: string): string {
  if (st === 'ADDED') return '新增'
  if (st === 'MODIFIED') return '修改'
  if (st === 'DELETED') return '删除'
  return '未变'
}
</script>

<template>
  <div class="doc-viewer">
    <aside class="doc-sidebar">
      <div class="sidebar-head">
        <span class="sidebar-title">交付文档 ({{ readableDocs.length }})</span>
        <el-input
          v-model="searchText"
          size="small"
          clearable
          placeholder="搜索章节 / 内容"
          :prefix-icon="Search"
        />
      </div>
      <div class="doc-list">
        <button
          v-if="mode === 'diff'"
          type="button"
          class="doc-item"
          :class="{ active: selectedDocId === null }"
          @click="selectedDocId = null"
        >
          <span>全部文档变更</span>
          <span class="font-mono">{{ diffData?.change_units.length ?? 0 }}</span>
        </button>
        <button
          v-for="doc in readableDocs"
          :key="doc.id"
          type="button"
          class="doc-item"
          :class="{ active: activeDoc?.id === doc.id && (mode === 'preview' || selectedDocId === doc.id) }"
          @click="selectedDocId = doc.id"
        >
          <div class="doc-item-main">
            <span class="doc-name" :title="doc.doc_identity">{{ doc.filename }}</span>
            <span class="doc-meta">{{ doc.doc_type }} · {{ doc.section_count }} 节</span>
          </div>
          <el-tag size="small" :type="changeTypeTag(doc.diff_status)" effect="plain">
            {{ diffStatusLabel(doc.diff_status) }}
          </el-tag>
        </button>
      </div>
    </aside>

    <main class="doc-main">
      <template v-if="mode === 'preview'">
        <div v-if="activeDoc" class="viewer-toolbar">
          <div>
            <span class="viewer-doc-title">{{ activeDoc.doc_identity }}</span>
            <el-tag size="small" effect="plain" style="margin-left: 8px">{{ activeDoc.doc_type }}</el-tag>
          </div>
          <div class="viewer-actions">
            <el-radio-group v-model="viewKind" size="small">
              <el-radio-button value="markdown">Markdown 章节视图</el-radio-button>
              <el-radio-button value="pdf" :disabled="!activeDoc.has_preview">
                PDF 原文预览
              </el-radio-button>
            </el-radio-group>
            <a :href="downloadFileUrl" target="_blank" rel="noopener noreferrer" style="text-decoration: none">
              <el-button size="small" :icon="Download">下载原件</el-button>
            </a>
          </div>
        </div>

        <el-alert
          v-if="activeDoc?.audit_warnings?.length"
          type="warning"
          show-icon
          :closable="false"
          :title="activeDoc.audit_warnings.join('；')"
          style="margin-bottom: 12px"
        />

        <div v-if="viewKind === 'pdf' && activeDoc?.has_preview" class="pdf-wrap">
          <iframe :src="previewIframeUrl" class="pdf-frame" title="PDF Preview" />
        </div>
        <div v-else v-loading="loadingDoc" class="md-sections">
          <el-empty v-if="!filteredSections.length" description="暂无可阅读章节内容" :image-size="60" />
          <div
            v-for="sec in filteredSections"
            :key="sec.id"
            class="sec-card"
            :class="{ highlighted: targetSectionLineage && sec.section_lineage_id === targetSectionLineage }"
          >
            <div class="sec-head">
              <span class="sec-path">{{ sec.heading_path }}</span>
              <span class="sec-badges">
                <span v-if="sec.page_start" class="font-mono sec-page">
                  P{{ sec.page_start }}{{ sec.page_end && sec.page_end !== sec.page_start ? `-${sec.page_end}` : '' }}
                </span>
                <span class="font-mono sec-lineage">{{ sec.section_lineage_id }}</span>
              </span>
            </div>
            <MarkdownView :source="sec.content_md || '_（空章节）_'" />
          </div>
        </div>
      </template>

      <template v-else>
        <div class="viewer-toolbar">
          <div class="diff-summary-head">
            <span class="viewer-doc-title">
              {{ diffData?.base_version ? `基线 ${diffData.base_version} → ${diffData.version}` : `${diffData?.version || ''}（首版无基线）` }}
            </span>
            <el-checkbox v-model="onlySubstantive" size="small">仅看实质改动</el-checkbox>
          </div>
          <span class="meta-muted">共 {{ filteredUnits.length }} 个变更单元</span>
        </div>

        <div v-loading="loadingDiff" class="diff-split">
          <div class="unit-list">
            <el-empty v-if="!filteredUnits.length" description="无匹配变更单元" :image-size="56" />
            <button
              v-for="unit in filteredUnits"
              :key="unit.id"
              type="button"
              class="unit-item"
              :class="{ active: activeUnit?.id === unit.id }"
              @click="selectedUnitId = unit.id"
            >
              <div class="unit-item-top">
                <el-tag size="small" :type="changeTypeTag(unit.change_type)">{{ changeTypeText(unit.change_type) }}</el-tag>
                <span class="unit-doc">{{ unit.doc_identity }}</span>
              </div>
              <div class="unit-path">{{ unit.heading_path }}</div>
              <div v-if="unit.claimed_jira_keys.length" class="unit-jiras">
                <el-tag v-for="jk in unit.claimed_jira_keys" :key="jk" size="small" effect="plain" class="font-mono">
                  {{ jk }}
                </el-tag>
              </div>
              <el-tag v-else-if="unit.is_unclaimed" size="small" type="warning" effect="plain">未关联变更</el-tag>
            </button>
          </div>

          <div class="unit-detail">
            <template v-if="activeUnit">
              <div class="unit-detail-head">
                <div>
                  <div class="unit-detail-title">{{ activeUnit.heading_path }}</div>
                  <div class="meta-muted font-mono">
                    {{ activeUnit.doc_identity }} · {{ activeUnit.section_lineage_id }}
                    <span v-if="activeUnit.pages.length"> · P{{ activeUnit.pages.join('-') }}</span>
                  </div>
                </div>
                <el-tag :type="changeTypeTag(activeUnit.change_type)">{{ changeTypeText(activeUnit.change_type) }}</el-tag>
              </div>

              <div class="side-by-side">
                <div class="side-pane side-old">
                  <div class="side-title">上一版本（基线）</div>
                  <MarkdownView :source="activeUnit.old_text || '_（新增章节，无旧文）_'" />
                </div>
                <div class="side-pane side-new">
                  <div class="side-title">当前版本</div>
                  <MarkdownView :source="activeUnit.new_text || '_（章节已删除）_'" />
                </div>
              </div>

              <details class="raw-diff-details">
                <summary>查看段落级 Unified Diff</summary>
                <pre class="raw-diff-pre font-mono">{{ activeUnit.diff_text || '(无 diff hunk)' }}</pre>
              </details>
            </template>
            <el-empty v-else description="请在左侧选择变更章节查看对比" :image-size="64" />
          </div>
        </div>
      </template>
    </main>
  </div>
</template>

<style scoped>
.doc-viewer {
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr);
  gap: 14px;
  min-height: 520px;
}

.doc-sidebar {
  border: 1px solid var(--cg-border);
  border-radius: 8px;
  padding: 10px;
  background: var(--cg-surface);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sidebar-head {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sidebar-title {
  font-size: 13px;
  font-weight: 600;
}

.doc-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow-y: auto;
  max-height: 600px;
}

.doc-item {
  width: 100%;
  text-align: left;
  border: 1px solid var(--cg-border);
  border-radius: 6px;
  padding: 8px 10px;
  background: var(--cg-surface);
  cursor: pointer;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.doc-item.active {
  border-color: var(--cg-accent-brand);
  background: var(--cg-accent-brand-soft);
}

.doc-item-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.doc-name {
  font-size: 13px;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-meta {
  font-size: 11px;
  color: var(--cg-text-muted);
}

.doc-main {
  border: 1px solid var(--cg-border);
  border-radius: 8px;
  padding: 12px;
  background: var(--cg-surface);
  min-width: 0;
}

.viewer-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 10px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--cg-border);
}

.viewer-doc-title {
  font-weight: 600;
  font-size: 14px;
}

.viewer-actions,
.diff-summary-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.pdf-frame {
  width: 100%;
  height: 620px;
  border: 1px solid var(--cg-border);
  border-radius: 6px;
}

.md-sections {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 620px;
  overflow-y: auto;
}

.sec-card {
  border: 1px solid var(--cg-border);
  border-radius: 6px;
  padding: 10px 12px;
}

.sec-card.highlighted {
  border-color: var(--cg-accent-brand);
  background: var(--cg-accent-brand-soft);
}

.sec-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  padding-bottom: 6px;
  border-bottom: 1px dashed var(--cg-border);
}

.sec-path {
  font-weight: 600;
  font-size: 13px;
}

.sec-badges {
  display: flex;
  gap: 8px;
  font-size: 11px;
  color: var(--cg-text-muted);
}

.diff-split {
  display: grid;
  grid-template-columns: 280px minmax(0, 1fr);
  gap: 12px;
}

.unit-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 600px;
  overflow-y: auto;
}

.unit-item {
  border: 1px solid var(--cg-border);
  border-radius: 6px;
  padding: 8px;
  background: var(--cg-surface);
  text-align: left;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.unit-item.active {
  border-color: var(--cg-accent-brand);
  background: var(--cg-accent-brand-soft);
}

.unit-item-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.unit-doc {
  font-size: 11px;
  color: var(--cg-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.unit-path {
  font-size: 12px;
  font-weight: 500;
}

.unit-jiras {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.unit-detail-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 10px;
}

.unit-detail-title {
  font-size: 14px;
  font-weight: 600;
}

.side-by-side {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.side-pane {
  border: 1px solid var(--cg-border);
  border-radius: 6px;
  padding: 10px;
  max-height: 460px;
  overflow-y: auto;
}

.side-old {
  background: #fff8f8;
}

.side-new {
  background: #f6fef9;
}

.side-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--cg-text-muted);
  margin-bottom: 6px;
}

.raw-diff-details {
  margin-top: 10px;
  font-size: 12px;
}

.raw-diff-pre {
  background: var(--cg-surface-muted);
  padding: 10px;
  border-radius: 6px;
  overflow-x: auto;
  font-size: 12px;
}

.meta-muted {
  color: var(--cg-text-muted);
  font-size: 12px;
}
</style>
