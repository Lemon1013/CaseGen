<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Refresh, Setting, Upload } from '@element-plus/icons-vue'
import {
  getMonitorConfig,
  listMonitorDeliveries,
  pollArtifactoryNow,
  retryMonitorDelivery,
  startMonitorDelivery,
  uploadDeliveryArchive,
  type MonitorConfigItem,
  type MonitorDeliveryItem,
} from '../api/reqMonitor'
import { useAuthStore } from '../authStore'
import { useProjectStore } from '../projectStore'
import MonitorConfigDrawer from '../components/delivery/MonitorConfigDrawer.vue'
import { formatDateTime as formatTime } from '../utils/datetime'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const projects = useProjectStore()

const loading = ref(false)
const polling = ref(false)
const deliveries = ref<MonitorDeliveryItem[]>([])
const configItem = ref<MonitorConfigItem | null>(null)
const configDrawerVisible = ref(false)

// Upload modal
const uploadDialogVisible = ref(false)
const uploading = ref(false)
const selectedFile = ref<File | null>(null)
const uploadForm = reactive({
  version: '',
  base_delivery_id: null as number | null,
  skip_jira: true,
  use_llm: false,
})

const STAGE_STEPS = [
  'DETECTED',
  'DOWNLOADING',
  'CONVERTING',
  'DIFFING',
  'MAPPING',
  'SYNCING',
  'DONE',
]

let pollTimer: number | null = null

function baseProjectQuery(): Record<string, string> {
  const query: Record<string, string> = {}
  const pid = Array.isArray(route.query.project_id) ? route.query.project_id[0] : route.query.project_id
  if (pid) query.project_id = String(pid)
  return query
}

const kpis = computed(() => {
  const total = deliveries.value.length
  const running = deliveries.value.filter(
    (d) => !['DONE', 'FAILED'].includes(d.status),
  ).length
  const latestDone = deliveries.value.find((d) => d.status === 'DONE')
  const aiPending = latestDone?.summary_counts?.ai_pending_confirm ?? 0
  const unclaimed = latestDone?.summary_counts?.unclaimed ?? 0
  return { total, running, aiPending, unclaimed }
})

const doneDeliveries = computed(() =>
  deliveries.value.filter((d) => d.status === 'DONE'),
)

function stageProgress(row: MonitorDeliveryItem): number {
  if (row.status === 'DONE') return 100
  if (row.status === 'FAILED') {
    const idx = STAGE_STEPS.indexOf(row.failed_stage || 'DOWNLOADING')
    return Math.max(15, Math.round(((idx + 1) / STAGE_STEPS.length) * 100))
  }
  if (row.status === 'STABILIZING') return 15
  if (row.status === 'SYNTHESIZING' || row.status === 'CLASSIFYING') return 75
  const idx = STAGE_STEPS.indexOf(row.status)
  if (idx === -1) return 30
  return Math.max(12, Math.round(((idx + 1) / STAGE_STEPS.length) * 100))
}

function statusTagType(status: string): 'success' | 'warning' | 'danger' | 'info' | 'primary' {
  if (status === 'DONE') return 'success'
  if (status === 'FAILED') return 'danger'
  if (status === 'STABILIZING' || status === 'DETECTED') return 'info'
  return 'warning'
}

function triggerLabel(source: string): string {
  if (source === 'webhook') return 'Webhook'
  if (source === 'poll') return 'AQL 轮询'
  return '手动上传'
}

function syncPollingLoop() {
  const hasActive = deliveries.value.some((d) => !['DONE', 'FAILED'].includes(d.status))
  if (hasActive && pollTimer === null) {
    pollTimer = window.setInterval(() => {
      void loadDeliveries(true)
    }, 3000)
  } else if (!hasActive && pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

async function loadDeliveries(silent = false) {
  if (!silent) loading.value = true
  try {
    const [list, cfg] = await Promise.all([
      listMonitorDeliveries(),
      getMonitorConfig().catch(() => null),
    ])
    deliveries.value = list
    if (cfg) configItem.value = cfg
    syncPollingLoop()
  } catch (e) {
    if (!silent) ElMessage.error((e as Error).message || '加载监控流水线失败')
  } finally {
    if (!silent) loading.value = false
  }
}

async function triggerPoll() {
  polling.value = true
  try {
    const res = await pollArtifactoryNow()
    ElMessage.success(`轮询完成，新发现 ${res.discovered} 个交付版本`)
    await loadDeliveries()
  } catch (e) {
    ElMessage.error((e as Error).message || '轮询失败')
  } finally {
    polling.value = false
  }
}

function openUploadDialog() {
  selectedFile.value = null
  uploadForm.version = ''
  uploadForm.base_delivery_id = null
  uploadForm.skip_jira = !configItem.value?.jira_url
  uploadForm.use_llm = false
  uploadDialogVisible.value = true
}

function handleFileSelect(rawFile: { raw?: File }) {
  if (!rawFile.raw) return
  selectedFile.value = rawFile.raw
  if (!uploadForm.version) {
    const m = rawFile.raw.name.match(/(V?\d+\.\d+\.\d+)/i)
    if (m) uploadForm.version = m[1]
  }
}

async function submitUpload() {
  if (!selectedFile.value) {
    ElMessage.warning('请选择 .zip / .tar / .tar.gz 交付包')
    return
  }
  if (!uploadForm.version.trim()) {
    ElMessage.warning('请填写版本号')
    return
  }
  uploading.value = true
  try {
    await uploadDeliveryArchive({
      file: selectedFile.value,
      version: uploadForm.version.trim(),
      base_delivery_id: uploadForm.base_delivery_id,
      skip_jira: uploadForm.skip_jira,
      use_llm: uploadForm.use_llm,
      wait: true,
    })
    ElMessage.success('交付包解析与同步完成')
    uploadDialogVisible.value = false
    await loadDeliveries()
  } catch (e) {
    ElMessage.error((e as Error).message || '上传处理失败')
  } finally {
    uploading.value = false
  }
}

async function handleStartNow(row: MonitorDeliveryItem) {
  try {
    await startMonitorDelivery(row.id, false)
    ElMessage.success('已跳过静默窗口，开始执行')
    await loadDeliveries()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function handleRetry(row: MonitorDeliveryItem) {
  try {
    await retryMonitorDelivery(row.id, row.failed_stage || 'DOWNLOADING', false)
    ElMessage.success(`已从阶段 ${row.failed_stage || 'DOWNLOADING'} 重新发起`)
    await loadDeliveries()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

function openVersionDetail(row: MonitorDeliveryItem) {
  if (!auth.canAccessPage('versions')) return
  if (!row.platform_version_id) {
    ElMessage.info('该交付尚在流水线处理中，暂未同步平台版本')
    return
  }
  void router.push({
    path: `/versions/${row.platform_version_id}`,
    query: baseProjectQuery(),
  })
}

onMounted(() => {
  void loadDeliveries()
})

onUnmounted(() => {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <div class="mon-title-row">
          <h1 class="page-title">需求监控</h1>
          <el-tag
            size="small"
            :type="configItem?.enabled ? 'success' : 'info'"
            effect="light"
          >
            {{ configItem?.enabled ? '自动监控已启用' : '手动联调模式' }}
          </el-tag>
        </div>
        <p class="page-subtitle">
          接收 Artifactory 交付包或手动上传压缩包，自动执行文档转 Markdown 去噪、章节 Diff、需求匹配汇总与版本对比同步。
        </p>
      </div>
      <div class="page-actions">
        <el-button
          v-if="auth.isAdmin"
          :icon="Setting"
          @click="configDrawerVisible = true"
        >
          监控配置
        </el-button>
        <el-button
          v-if="configItem?.artifactory_url"
          :loading="polling"
          @click="triggerPoll"
        >
          立即轮询
        </el-button>
        <el-button :icon="Refresh" :loading="loading" @click="loadDeliveries()">刷新</el-button>
        <el-button type="primary" :icon="Upload" @click="openUploadDialog">
          上传交付包
        </el-button>
      </div>
    </div>

    <div class="kpi-grid">
      <el-card shadow="never" class="kpi-card">
        <div class="kpi-label">监控交付版本</div>
        <div class="kpi-value font-mono">{{ kpis.total }}</div>
      </el-card>
      <el-card shadow="never" class="kpi-card">
        <div class="kpi-label">运行中流水线</div>
        <div class="kpi-value font-mono">{{ kpis.running }}</div>
      </el-card>
      <el-card shadow="never" class="kpi-card">
        <div class="kpi-label">最新 AI待确认需求</div>
        <div class="kpi-value font-mono">{{ kpis.aiPending }}</div>
      </el-card>
      <el-card shadow="never" class="kpi-card">
        <div class="kpi-label">最新未关联文档变更</div>
        <div class="kpi-value font-mono">{{ kpis.unclaimed }}</div>
      </el-card>
    </div>

    <el-card shadow="never">
      <el-table
        v-loading="loading"
        :data="deliveries"
        stripe
        row-key="id"
        class="mon-table"
        empty-text="暂无监控交付流水线，点击右上角「上传交付包」可立即离线联调"
        @row-click="openVersionDetail"
      >
        <el-table-column label="版本号" width="140">
          <template #default="{ row }">
            <span class="ver-name font-mono">{{ row.version }}</span>
          </template>
        </el-table-column>
        <el-table-column label="触发方式" width="110">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ triggerLabel(row.trigger_source) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="对比基线" width="130">
          <template #default="{ row }">
            <span v-if="row.base_version" class="font-mono">{{ row.base_version }}</span>
            <el-tag v-else size="small" type="info" effect="plain">首个基线</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="流水线阶段" min-width="210">
          <template #default="{ row }">
            <div class="stage-cell">
              <el-tag size="small" :type="statusTagType(row.status)">{{ row.status }}</el-tag>
              <el-progress
                :percentage="stageProgress(row)"
                :status="row.status === 'FAILED' ? 'exception' : row.status === 'DONE' ? 'success' : undefined"
                :stroke-width="6"
                :show-text="false"
                style="flex: 1"
              />
            </div>
            <div v-if="row.error_message" class="err-hint">{{ row.error_message }}</div>
          </template>
        </el-table-column>
        <el-table-column label="变更分类概览" min-width="220">
          <template #default="{ row }">
            <div class="count-pills">
              <el-tag v-if="row.summary_counts?.first_import" size="small" type="primary" effect="light">
                首版 {{ row.summary_counts.first_import }}
              </el-tag>
              <el-tag v-if="row.summary_counts?.added" size="small" type="success" effect="light">
                +{{ row.summary_counts.added }}
              </el-tag>
              <el-tag v-if="row.summary_counts?.modified" size="small" type="warning" effect="light">
                ~{{ row.summary_counts.modified }}
              </el-tag>
              <el-tag v-if="row.summary_counts?.removed" size="small" type="danger" effect="light">
                -{{ row.summary_counts.removed }}
              </el-tag>
              <el-tag v-if="row.summary_counts?.unclaimed" size="small" type="warning" effect="plain">
                !未关联 {{ row.summary_counts.unclaimed }}
              </el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="165">
          <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.status === 'STABILIZING'"
              link
              type="primary"
              @click.stop="handleStartNow(row)"
            >
              立即开始
            </el-button>
            <el-button
              v-if="row.status === 'FAILED'"
              link
              type="warning"
              @click.stop="handleRetry(row)"
            >
              从失败阶段续跑
            </el-button>
            <el-button
              v-if="row.platform_version_id && auth.canAccessPage('versions')"
              link
              type="primary"
              @click.stop="openVersionDetail(row)"
            >
              查看版本详情
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="uploadDialogVisible" title="上传交付压缩包" width="540px" destroy-on-close>
      <el-form label-position="top">
        <el-form-item label="交付包文件（.zip / .tar / .tar.gz）" required>
          <el-upload
            drag
            :auto-upload="false"
            :limit="1"
            accept=".zip,.tar,.gz,.tgz"
            :on-change="handleFileSelect"
          >
            <div class="upload-area">
              <div class="upload-title">{{ selectedFile ? selectedFile.name : '拖拽交付包到此处，或点击选择文件' }}</div>
              <div class="upload-hint">支持含增量清单（Excel/CSV）与全量需求/接口/设计文档（docx/pdf/md）的交付包</div>
            </div>
          </el-upload>
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="版本号" required>
              <el-input v-model="uploadForm.version" placeholder="如 V1.2.0" class="font-mono" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="对比基线版本（留空自动识别）">
              <el-select v-model="uploadForm.base_delivery_id" clearable placeholder="自动选最近低版本（首个则全文模式）" style="width: 100%">
                <el-option
                  v-for="item in doneDeliveries"
                  :key="item.id"
                  :label="`${item.version} (#${item.id})`"
                  :value="item.id"
                />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="离线清单模式（跳过远端 Jira 采集）">
              <el-switch v-model="uploadForm.skip_jira" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="调用默认 LLM 增强匹配与汇总">
              <el-switch v-model="uploadForm.use_llm" />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>
      <template #footer>
        <el-button @click="uploadDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload">上传并运行流水线</el-button>
      </template>
    </el-dialog>

    <MonitorConfigDrawer
      v-model="configDrawerVisible"
      :project-id="projects.state.currentId"
      :project-name="projects.current.value?.name"
      @saved="(cfg) => { configItem = cfg }"
    />
  </div>
</template>

<style scoped>
.mon-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.kpi-card {
  border-radius: 8px;
}

.kpi-label {
  font-size: 12px;
  color: var(--cg-text-muted);
}

.kpi-value {
  font-size: 24px;
  font-weight: 700;
  margin-top: 4px;
}

.mon-table :deep(.el-table__row) {
  cursor: pointer;
}

.ver-name {
  font-weight: 600;
}

.stage-cell {
  display: flex;
  align-items: center;
  gap: 10px;
}

.err-hint {
  font-size: 12px;
  color: var(--cg-danger);
  margin-top: 4px;
  line-height: 1.3;
}

.count-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.upload-area {
  padding: 12px 8px;
}

.upload-title {
  font-weight: 500;
  color: var(--cg-text);
}

.upload-hint {
  font-size: 12px;
  color: var(--cg-text-muted);
  margin-top: 4px;
}
</style>
