<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Upload } from '@element-plus/icons-vue'
import {
  createRequirement,
  importRequirementDoc,
  updateRequirement,
  type ExternalLinkItem,
  type RequirementItem,
} from '../../api/requirements'
import type { VersionItem } from '../../api/versions'
import {
  REQUIREMENT_TYPE_OPTIONS,
  versionStatusLabel,
  type RequirementType,
} from '../../utils/caseDictionaries'
import ExternalLinksEditor from './ExternalLinksEditor.vue'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    requirement?: RequirementItem | null
    versions: VersionItem[]
    defaultVersionId?: number | null
    lockVersion?: boolean
  }>(),
  {
    requirement: null,
    defaultVersionId: null,
    lockVersion: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [item: RequirementItem]
}>()

const isEdit = computed(() => Boolean(props.requirement))
const dialogTitle = computed(() =>
  isEdit.value ? `编辑需求 #${props.requirement?.id}` : '新建需求',
)

const form = reactive({
  title: '',
  external_key: '',
  requirement_type: 'feature' as RequirementType,
  version_id: null as number | null,
  description: '',
  user_supplement: '',
  focusText: '',
  source_filename: null as string | null,
  requirement_links: [] as ExternalLinkItem[],
  defect_links: [] as ExternalLinkItem[],
})

const submitting = ref(false)
const importingDoc = ref(false)
const docFileInput = ref<HTMLInputElement | null>(null)
const MAX_IMPORT_CHARS = 20000

function resetForm() {
  if (props.requirement) {
    form.title = props.requirement.title || ''
    form.external_key = props.requirement.external_key || ''
    form.requirement_type = (
      props.requirement.requirement_type === 'bugfix' ? 'bugfix' : 'feature'
    ) as RequirementType
    form.version_id = props.requirement.version_id ?? null
    form.description = props.requirement.description || ''
    form.user_supplement = props.requirement.source_blocks?.user_supplement || ''
    form.focusText = (props.requirement.focus_tags || []).join(', ')
    form.source_filename = props.requirement.source_filename ?? null
    form.requirement_links = (props.requirement.requirement_links || []).map((item) => ({
      label: item.label,
      url: item.url,
    }))
    form.defect_links = (props.requirement.defect_links || []).map((item) => ({
      label: item.label,
      url: item.url,
    }))
  } else {
    form.title = ''
    form.external_key = ''
    form.requirement_type = 'feature'
    form.version_id = props.defaultVersionId ?? null
    form.description = ''
    form.user_supplement = ''
    form.focusText = ''
    form.source_filename = null
    form.requirement_links = []
    form.defect_links = []
  }
}

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      resetForm()
    }
  },
)

function parseTags(text: string): string[] {
  return text
    .split(/[,，\s]+/)
    .map((x) => x.trim())
    .filter(Boolean)
    .slice(0, 30)
}

function validateAndNormalizeLinks(
  links: ExternalLinkItem[],
  groupName: string,
): ExternalLinkItem[] | null {
  const result: ExternalLinkItem[] = []
  for (const item of links) {
    const label = (item.label || '').trim()
    const url = (item.url || '').trim()
    if (!label && !url) continue
    if (!url) {
      ElMessage.warning(`${groupName}存在未填写 URL 的条目，请补全或删除`)
      return null
    }
    try {
      const parsed = new URL(url)
      if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.host) {
        ElMessage.warning(`${groupName}包含无效链接：${url}`)
        return null
      }
    } catch {
      ElMessage.warning(`${groupName}包含无效链接：${url}`)
      return null
    }
    result.push({ label, url })
  }
  return result
}

function pickImportFile() {
  docFileInput.value?.click()
}

function onImportFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void handleImportDoc(file)
}

async function handleImportDoc(file: File) {
  importingDoc.value = true
  try {
    const result = await importRequirementDoc(file)
    let text = result.text
    if (text.length > MAX_IMPORT_CHARS) {
      text = text.slice(0, MAX_IMPORT_CHARS)
      ElMessage.warning(`已截断至 20000 字，原文共 ${result.char_count} 字`)
    }
    if (!form.description.trim()) {
      form.description = text
    } else {
      let merged: string | null = text
      try {
        await ElMessageBox.confirm(
          '当前需求描述已有内容：「覆盖」替换原文，「追加」拼接在原文之后。',
          '描述非空',
          {
            confirmButtonText: '覆盖',
            cancelButtonText: '追加',
            distinguishCancelAndClose: true,
            type: 'warning',
          },
        )
      } catch (action) {
        if (action === 'cancel') {
          merged = `${form.description}\n\n${text}`.slice(0, MAX_IMPORT_CHARS)
        } else {
          merged = null
        }
      }
      if (merged === null) return
      form.description = merged
    }
    if (!form.title.trim() && result.title) {
      form.title = result.title.slice(0, 120)
    }
    form.source_filename = file.name
    ElMessage.success(`已导入 ${result.char_count} 字`)
  } catch (e) {
    ElMessage.error(`导入需求文档失败：${(e as Error).message}`)
  } finally {
    importingDoc.value = false
  }
}

function closeDialog() {
  if (submitting.value) return
  emit('update:modelValue', false)
}

async function handleSubmit() {
  const title = form.title.trim()
  const description = form.description.trim()
  if (!title) {
    ElMessage.warning('请填写需求标题')
    return
  }
  if (!description) {
    ElMessage.warning('请填写需求描述')
    return
  }
  const reqLinks = validateAndNormalizeLinks(form.requirement_links, '需求平台链接')
  if (reqLinks === null) return
  const defLinks = validateAndNormalizeLinks(form.defect_links, '缺陷平台链接')
  if (defLinks === null) return

  submitting.value = true
  try {
    let saved: RequirementItem
    if (isEdit.value && props.requirement) {
      saved = await updateRequirement(props.requirement.id, {
        title,
        external_key: form.external_key.trim() || null,
        description,
        user_supplement: form.user_supplement.trim(),
        focus_tags: parseTags(form.focusText),
        version_id: form.version_id,
        requirement_type: form.requirement_type,
        requirement_links: reqLinks,
        defect_links: defLinks,
      })
      ElMessage.success('需求已更新')
    } else {
      saved = await createRequirement({
        title,
        external_key: form.external_key.trim() || null,
        description,
        user_supplement: form.user_supplement.trim() || undefined,
        focus_tags: parseTags(form.focusText),
        source_filename: form.source_filename,
        version_id: form.version_id,
        requirement_type: form.requirement_type,
        requirement_links: reqLinks,
        defect_links: defLinks,
      })
      ElMessage.success('需求已创建')
    }
    emit('saved', saved)
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(`${isEdit.value ? '更新' : '创建'}需求失败：${(e as Error).message}`)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    width="720px"
    :close-on-click-modal="!submitting"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-form label-position="top" @submit.prevent>
      <div class="form-row-title">
        <el-form-item label="需求标题" required>
          <el-input
            v-model="form.title"
            maxlength="200"
            show-word-limit
            placeholder="请输入清晰的需求标题"
          />
        </el-form-item>
        <el-form-item label="需求单号（可选）">
          <el-input
            v-model="form.external_key"
            maxlength="160"
            placeholder="如：BLOG-101"
          />
        </el-form-item>
      </div>

      <div class="form-row-two">
        <el-form-item label="需求类型" required>
          <el-radio-group v-model="form.requirement_type">
            <el-radio-button
              v-for="opt in REQUIREMENT_TYPE_OPTIONS"
              :key="opt.value"
              :value="opt.value"
            >
              {{ opt.label }}
            </el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="所属版本">
          <el-select
            v-model="form.version_id"
            clearable
            filterable
            :disabled="lockVersion && defaultVersionId != null"
            placeholder="可选：绑定到交付版本"
            style="width: 100%"
          >
            <el-option
              v-for="ver in versions"
              :key="ver.id"
              :label="`${ver.name}（${versionStatusLabel(ver.status)}）`"
              :value="ver.id"
            />
          </el-select>
        </el-form-item>
      </div>

      <el-form-item label="需求描述" required>
        <div class="desc-header">
          <span class="desc-hint">支持导入 .md / .txt / .pdf / .docx 自动填充</span>
          <el-button size="small" plain :icon="Upload" :loading="importingDoc" @click="pickImportFile">
            从文档导入
          </el-button>
        </div>
        <el-input
          v-model="form.description"
          type="textarea"
          :rows="6"
          maxlength="20000"
          show-word-limit
          placeholder="填写功能背景、业务规则、验收标准或缺陷复现路径"
        />
        <div v-if="form.source_filename" class="source-file-hint">
          来源文件：{{ form.source_filename }}
        </div>
        <input
          ref="docFileInput"
          type="file"
          accept=".md,.txt,.pdf,.docx"
          class="hidden-file-input"
          @change="onImportFileChange"
        />
      </el-form-item>

      <el-collapse
        v-if="isEdit && requirement?.source_blocks"
        style="margin-bottom: 14px"
      >
        <el-collapse-item
          title="查看系统抓取的 3 类需求来源信息（Jira / 文档 Diff / 知识库）"
          name="sources"
        >
          <div class="dialog-source-preview">
            <div>
              <strong>1. Jira / 清单内容：</strong>
              <span>
                {{
                  requirement.source_blocks.jira_content
                    ? `${requirement.source_blocks.jira_content.jira_key || ''} ${requirement.source_blocks.jira_content.summary || requirement.source_blocks.jira_content.remark || ''}`
                    : '暂无'
                }}
              </span>
            </div>
            <div>
              <strong>2. 文档 Diff 关联（{{ requirement.source_blocks.diff_items?.length || 0 }} 处）：</strong>
              <span v-if="!requirement.source_blocks.diff_items?.length">暂无</span>
              <ul v-else class="dialog-source-list">
                <li v-for="(d, idx) in requirement.source_blocks.diff_items" :key="idx">
                  [{{ d.change_type || 'DIFF' }}] {{ d.doc }} &gt; {{ d.heading_path }}
                </li>
              </ul>
            </div>
            <div>
              <strong>3. 知识库关联（{{ requirement.source_blocks.kb_items?.length || 0 }} 条）：</strong>
              <span v-if="!requirement.source_blocks.kb_items?.length">暂无</span>
              <ul v-else class="dialog-source-list">
                <li v-for="(k, idx) in requirement.source_blocks.kb_items" :key="idx">
                  [{{ k.source_name || '外部知识库' }}] {{ k.title }}
                </li>
              </ul>
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>

      <el-form-item label="用户额外补充（独立保存，不被自动同步覆盖）">
        <el-input
          v-model="form.user_supplement"
          type="textarea"
          :rows="3"
          maxlength="20000"
          show-word-limit
          placeholder="可选：补充评审口径、特殊测试约束或业务备注"
        />
      </el-form-item>

      <el-form-item label="关注标签">
        <el-input
          v-model="form.focusText"
          placeholder="多个标签用逗号或空格分隔，如：权限, 边界, 支付回调"
        />
      </el-form-item>

      <el-form-item label="需求平台链接">
        <ExternalLinksEditor
          v-model="form.requirement_links"
          add-label="添加需求链接"
          label-placeholder="需求单号或标题，如 REQ-1024"
          empty-text="暂未关联需求平台链接（如 Jira / Tapd / 飞书文档等）"
        />
      </el-form-item>

      <el-form-item label="缺陷平台链接">
        <ExternalLinksEditor
          v-model="form.defect_links"
          add-label="添加缺陷链接"
          label-placeholder="缺陷单号或标题，如 BUG-8812"
          empty-text="暂未关联缺陷平台链接"
        />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button :disabled="submitting" @click="closeDialog">取消</el-button>
      <el-button type="primary" :loading="submitting" @click="handleSubmit">
        {{ isEdit ? '保存修改' : '创建需求' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.form-row-title {
  display: grid;
  grid-template-columns: 2fr 1fr;
  gap: 16px;
}

.form-row-two {
  display: grid;
  grid-template-columns: 220px 1fr;
  gap: 16px;
}

.dialog-source-preview {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  line-height: 1.6;
}

.dialog-source-list {
  margin: 4px 0 0;
  padding-left: 18px;
}

.desc-header {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 6px;
}

.desc-hint {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.source-file-hint {
  margin-top: 4px;
  font-size: 12px;
  color: var(--cg-text-muted);
}

.hidden-file-input {
  display: none;
}

@media (max-width: 640px) {
  .form-row-two {
    grid-template-columns: 1fr;
  }
}
</style>
