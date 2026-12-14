<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useMessage } from 'naive-ui'
import { RefreshCw, XCircle, ChevronRight } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useTasksStore } from '@/stores/tasks'
import type { TaskItem } from '@/types'

const tasks = useTasksStore()
const message = useMessage()

type TaskFilter = 'all' | 'active' | 'succeeded' | 'abnormal'
const filter = ref<TaskFilter>('all')

function statusMeta(s: string): { label: string; type: 'default' | 'success' | 'warning' | 'info' | 'error' } {
  switch (s) {
    case 'succeeded':
      return { label: '已完成', type: 'success' }
    case 'running':
      return { label: '进行中', type: 'info' }
    case 'queued':
      return { label: '排队中', type: 'warning' }
    case 'failed':
      return { label: '执行失败', type: 'error' }
    case 'cancelled':
      return { label: '已取消', type: 'default' }
    default:
      return { label: s, type: 'default' }
  }
}

const TASK_TYPE_LABELS: Record<string, string> = {
  scan: '曲库扫描',
  organize: '目录整理',
  scrape_batch: '批量刮削',
  fingerprint: '声纹识别',
  clean_opencc: '繁简转换',
  clean_regex: '正则清洗',
  cue_split: 'CUE 分轨',
  transcode: '音频转码',
  dedup: '曲库去重扫描',
  dedup_quarantine: '隔离重复文件',
  ncm_decrypt: 'NCM 解密',
  netease_playlist_scan: '网易云歌单匹配',
  cover_scan: '内嵌封面扫描',
  cover_optimize: '内嵌封面压缩',
}

function taskTypeLabel(t: string): string {
  return TASK_TYPE_LABELS[t] || t
}

function formatTaskError(err: string): string {
  if (!err) return ''
  const lower = err.toLowerCase()
  if (lower.includes('interrupted by server restart')) {
    return '服务重启导致任务中断，可按需重新发起。'
  }
  if (lower.includes('cancelled by user') || lower.includes('canceled')) {
    return '任务已手动取消。'
  }
  return err
}

function fmtSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function fmtDuration(start: number | null, end: number | null): string {
  if (!start || !end || end < start) return ''
  const sec = Math.max(1, Math.round(end - start))
  if (sec < 60) return `耗时 ${sec} 秒`
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return s > 0 ? `耗时 ${m} 分 ${s} 秒` : `耗时 ${m} 分钟`
}

function pct(cur: number, tot: number): number {
  if (!tot || tot <= 0) return 0
  return Math.min(100, Math.round((cur / tot) * 100))
}

function fmtTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

interface SummaryPill {
  label: string
  value: string
  tone?: 'ok' | 'warn' | 'bad'
}

const KEY_LABELS: Record<string, string> = {
  scanned_files: '扫描文件',
  scanned_tracks: '已扫描',
  with_cover_count: '含内嵌封面',
  affected_count: '待优化',
  total_cover_bytes: '封面体积',
  saved_cover_bytes: '封面节省',
  saved_file_bytes: '文件节省',
  freed_bytes: '释放空间',
  total_reclaimable_bytes: '预计可释放',
  total: '共处理',
  optimized: '已压缩',
  skipped: '已跳过',
  sidecars_updated: '更新侧车封面',
  moved: '已移动',
  applied: '已应用',
  reviewed: '进入审核',
  identified: '识别成功',
  added: '新增',
  updated: '更新',
  unchanged: '未变化',
  removed: '移除',
  converted: '已转换',
  trashed: '移入回收区',
  created_count: '生成曲目',
  quarantined: '已隔离',
  metadata_inherited: '继承元数据',
  group_count: '发现分组',
  matched_count: '可下载',
  upgradeable_count: '可升级音质',
  no_copyright_count: '无版权',
  not_found_count: '未匹配',
  error_count: '失败',
  errors: '失败',
}

function formatSummaryItems(task: TaskItem): SummaryPill[] {
  const s = task.result_summary
  if (!s || typeof s !== 'object' || Object.keys(s).length === 0) return []

  const pills: SummaryPill[] = []
  const num = (k: string): number | null => {
    const v = s[k]
    return typeof v === 'number' && Number.isFinite(v) ? v : null
  }
  const addNum = (k: string, label: string, unit = '首', tone?: 'ok' | 'warn' | 'bad') => {
    const v = num(k)
    if (v === null) return
    pills.push({ label, value: `${v} ${unit}`, tone })
  }
  const addSize = (k: string, label: string, tone?: 'ok' | 'warn' | 'bad') => {
    const v = num(k)
    if (v === null || v <= 0) return
    pills.push({ label, value: fmtSize(v), tone })
  }

  switch (task.type) {
    case 'cover_optimize':
      addNum('optimized', '已压缩', '首', 'ok')
      addNum('skipped', '跳过')
      addSize('saved_cover_bytes', '封面节省', 'ok')
      addSize('saved_file_bytes', '文件节省', 'ok')
      addNum('sidecars_updated', '侧车更新', '个')
      break
    case 'cover_scan':
      addNum('scanned_tracks', '已扫描')
      addNum('with_cover_count', '含封面')
      addNum('affected_count', '待优化', '首', (num('affected_count') || 0) > 0 ? 'warn' : 'ok')
      addSize('total_cover_bytes', '原封面总计')
      break
    case 'dedup':
      addNum('scanned_tracks', '已扫描')
      addNum('group_count', '发现重复', '组', (num('group_count') || 0) > 0 ? 'warn' : 'ok')
      addSize('total_reclaimable_bytes', '预计可释放')
      break
    case 'dedup_quarantine':
      addNum('quarantined', '已隔离', '首', 'ok')
      addSize('freed_bytes', '释放空间', 'ok')
      addNum('metadata_inherited', '继承元数据', '组')
      break
    case 'netease_playlist_scan':
      addNum('scanned_tracks', '已扫描')
      addNum('matched_count', '可下载', '首', 'ok')
      addNum('upgradeable_count', '可升级音质')
      addNum('no_copyright_count', '无版权', '首', 'warn')
      addNum('not_found_count', '未匹配')
      break
    case 'organize':
      addNum('total', '总计')
      addNum('moved', '已移动', '首', 'ok')
      break
    case 'scrape_batch':
      addNum('total', '总计')
      addNum('applied', '自动应用', '首', 'ok')
      addNum('reviewed', '进入审核', '首', (num('reviewed') || 0) > 0 ? 'warn' : undefined)
      break
    case 'fingerprint':
      addNum('total', '总计')
      addNum('identified', '已识别', '首', 'ok')
      addNum('applied', '已应用')
      addNum('reviewed', '进入审核')
      break
    case 'scan':
      addNum('scanned_files', '扫描文件', '个')
      addNum('added', '新增', '首', (num('added') || 0) > 0 ? 'ok' : undefined)
      addNum('updated', '更新')
      addNum('unchanged', '未变化')
      addNum('removed', '移除')
      break
    case 'clean_opencc':
    case 'clean_regex':
      addNum('total', '检查')
      addNum('updated', '已修改', '首', 'ok')
      break
    case 'cue_split':
      addNum('created_count', '生成曲目', '首', 'ok')
      if (typeof s.encoding === 'string' && s.encoding) {
        pills.push({ label: '编码', value: s.encoding.toUpperCase() })
      }
      break
    case 'transcode':
      addNum('total', '总计')
      addNum('converted', '已转码', '首', 'ok')
      addNum('skipped', '跳过')
      break
    case 'ncm_decrypt':
      addNum('total', '总计')
      addNum('converted', '已解密', '首', 'ok')
      addNum('trashed', '源移入回收')
      break
    default:
      for (const [k, v] of Object.entries(s)) {
        if (k === 'ok' || k === 'cancelled' || k === 'partial') continue
        if (typeof v === 'number') {
          const label = KEY_LABELS[k] || k
          if (k.endsWith('_bytes')) pills.push({ label, value: fmtSize(v) })
          else pills.push({ label, value: String(v) })
        }
      }
      break
  }

  const errCount =
    typeof s.error_count === 'number'
      ? s.error_count
      : typeof s.errors === 'number'
        ? s.errors
        : Array.isArray(s.errors)
          ? s.errors.length
          : 0
  if (errCount > 0) {
    pills.push({ label: '失败', value: `${errCount} 项`, tone: 'bad' })
  }
  if (s.partial === true) {
    pills.push({ label: '状态', value: '部分结果', tone: 'warn' })
  }
  if (s.cancelled === true && task.status !== 'cancelled') {
    pills.push({ label: '状态', value: '已取消', tone: 'warn' })
  }
  return pills
}

const activeCount = computed(
  () => tasks.items.filter((t) => t.status === 'queued' || t.status === 'running').length,
)
const succeededCount = computed(
  () => tasks.items.filter((t) => t.status === 'succeeded').length,
)
const abnormalCount = computed(
  () => tasks.items.filter((t) => t.status === 'failed' || t.status === 'cancelled').length,
)

const filteredTasks = computed(() => {
  if (filter.value === 'active') {
    return tasks.items.filter((t) => t.status === 'queued' || t.status === 'running')
  }
  if (filter.value === 'succeeded') {
    return tasks.items.filter((t) => t.status === 'succeeded')
  }
  if (filter.value === 'abnormal') {
    return tasks.items.filter((t) => t.status === 'failed' || t.status === 'cancelled')
  }
  return tasks.items
})

function showProgressBar(t: TaskItem): boolean {
  if (t.status === 'running' || t.status === 'queued') return true
  if ((t.status === 'failed' || t.status === 'cancelled') && t.progress_total > 0) return true
  return false
}

async function cancel(id: string) {
  try {
    await tasks.cancel(id)
    message.info('已发送取消指令')
  } catch (err) {
    message.error(String(err))
  }
}

interface TaskLogEntry {
  id: string
  title?: string
  artist?: string
  rel_path?: string
  op_type: string
  old_path: string
  new_path: string
  moved: boolean
  diff: { field: string; before: string; after: string }[]
  cover_changed: boolean
  reverted: boolean
  created_at: number
}

const detailOpen = ref(false)
const detailTaskId = ref('')
const detailTaskSnapshot = ref<TaskItem | null>(null)
const detailLogs = ref<TaskLogEntry[]>([])
const detailTotal = ref(0)
const detailPage = ref(1)
const detailPageSize = 30
const detailLoading = ref(false)

const detailTask = computed<TaskItem | null>(
  () => tasks.items.find((t) => t.id === detailTaskId.value) ?? detailTaskSnapshot.value,
)

const FIELD_LABELS: Record<string, string> = {
  title: '标题',
  artist: '艺术家',
  album: '专辑',
  album_artist: '专辑艺术家',
  date: '日期',
  year: '年份',
  track_number: '音轨号',
  track_total: '总音轨数',
  disc_number: '碟号',
  disc_total: '总碟数',
  genre: '流派',
  lyrics: '歌词',
  comment: '备注',
  isrc: 'ISRC',
  musicbrainz_recording_id: 'MusicBrainz ID',
}

function fieldLabel(f: string): string {
  return FIELD_LABELS[f] || f
}

function opTypeLabel(t: string): string {
  switch (t) {
    case 'cover_optimize':
      return '封面压缩'
    case 'clean':
      return '标签清洗'
    case 'tag_write':
      return '标签写入'
    case 'move':
      return '目录整理'
    case 'rollback':
      return '回滚'
    default:
      return t
  }
}

function truncateVal(val: string, limit = 120): string {
  const s = (val || '').replace(/\s+/g, ' ').trim()
  if (!s) return '（空）'
  return s.length > limit ? `${s.slice(0, limit)}...` : s
}

function trackLineLabel(artist?: string, title?: string): string {
  const a = (artist || '').trim()
  const t = (title || '').trim() || '未知曲目'
  return a ? `${a} · ${t}` : t
}

function emptyDetailHint(t: TaskItem): string {
  if (t.type === 'dedup_quarantine') {
    return '隔离的重复文件已移入回收区，可在「回收」中查看或还原。'
  }
  if (
    t.type === 'scan' ||
    t.type === 'dedup' ||
    t.type === 'cover_scan' ||
    t.type === 'netease_playlist_scan'
  ) {
    return '该任务为扫描/分析任务，未直接修改音频文件标签或路径。'
  }
  return '该任务暂无曲目变更明细。'
}

async function loadDetailLogs(taskId: string) {
  detailLoading.value = true
  try {
    const params = new URLSearchParams({
      batch_task_id: taskId,
      page: String(detailPage.value),
      page_size: String(detailPageSize),
    })
    const res = await apiRequest<{ items: TaskLogEntry[]; total: number }>(
      `/history?${params.toString()}`,
    )
    detailLogs.value = res.items.filter((it) => it.op_type !== 'rollback')
    detailTotal.value = res.total
  } finally {
    detailLoading.value = false
  }
}

function openTaskDetail(t: TaskItem) {
  detailTaskId.value = t.id
  detailTaskSnapshot.value = t
  detailPage.value = 1
  detailOpen.value = true
  void loadDetailLogs(t.id)
}

function onDetailPageChange(p: number) {
  detailPage.value = p
  if (detailTaskId.value) {
    void loadDetailLogs(detailTaskId.value)
  }
}

onMounted(() => {
  void tasks.load()
})
</script>

<template>
  <div class="h-full overflow-y-auto miufy-scrollbar px-4 md:px-8 py-6 md:py-8">
    <div class="max-w-5xl mx-auto space-y-5 pb-10">
      <!-- Page Title -->
      <div class="flex flex-wrap items-end justify-between gap-3">
        <div class="space-y-1">
          <h1 class="text-2xl font-semibold tracking-tight" style="color: var(--ink-bright)">
            任务
          </h1>
          <div class="text-xs opacity-65">
            最近 50 条后台异步任务，点击任务卡片可查看详细进度与变更曲目。
          </div>
        </div>
        <n-button size="small" :loading="tasks.loading" @click="tasks.load()">
          <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
          刷新
        </n-button>
      </div>

      <!-- Status Filter -->
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="inline-flex rounded-xl p-1 text-xs tf-seg-track">
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="filter === 'all' ? 'tf-seg-btn-active' : ''"
            @click="filter = 'all'"
          >
            全部 ({{ tasks.items.length }})
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="filter === 'active' ? 'tf-seg-btn-active' : ''"
            @click="filter = 'active'"
          >
            进行中 ({{ activeCount }})
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="filter === 'succeeded' ? 'tf-seg-btn-active' : ''"
            @click="filter = 'succeeded'"
          >
            已完成 ({{ succeededCount }})
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="filter === 'abnormal' ? 'tf-seg-btn-active' : ''"
            @click="filter = 'abnormal'"
          >
            异常与取消 ({{ abnormalCount }})
          </button>
        </div>
      </div>

      <div v-if="!tasks.loading && filteredTasks.length === 0" class="py-16 text-center text-sm opacity-55">
        {{ filter === 'all' ? '暂无任务记录。' : '当前筛选下没有任务。' }}
      </div>

      <div class="space-y-3">
        <div
          v-for="t in filteredTasks"
          :key="t.id"
          class="tf-surface p-4 space-y-2.5 cursor-pointer transition-colors hover:border-[var(--accent)]"
          @click="openTaskDetail(t)"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2 min-w-0">
              <n-tag size="small" round :bordered="false" :type="statusMeta(t.status).type">
                {{ statusMeta(t.status).label }}
              </n-tag>
              <span class="font-semibold text-sm" style="color: var(--ink-bright)">
                {{ taskTypeLabel(t.type) }}
              </span>
              <span
                v-if="(t.edit_log_count || 0) > 0"
                class="text-[11px] px-1.5 py-0.5 rounded-full tf-well tabular-nums opacity-80"
              >
                变更 {{ t.edit_log_count }} 条
              </span>
              <span v-if="t.message" class="text-xs opacity-65 truncate">
                {{ t.message }}
              </span>
            </div>

            <div class="flex items-center gap-2.5 shrink-0">
              <span v-if="fmtDuration(t.started_at, t.finished_at)" class="text-[11px] opacity-55 tabular-nums">
                {{ fmtDuration(t.started_at, t.finished_at) }}
              </span>
              <span class="text-[11px] opacity-50 tabular-nums">{{ fmtTime(t.created_at) }}</span>
              <n-button
                v-if="t.status === 'queued' || t.status === 'running'"
                size="tiny"
                quaternary
                type="error"
                @click.stop="cancel(t.id)"
              >
                <template #icon><XCircle class="w-3.5 h-3.5" /></template>
                取消
              </n-button>
              <ChevronRight class="w-4 h-4 opacity-40" />
            </div>
          </div>

          <n-progress
            v-if="showProgressBar(t)"
            type="line"
            :height="6"
            :percentage="pct(t.progress_current, t.progress_total)"
            :status="t.status === 'failed' ? 'error' : t.status === 'cancelled' ? 'default' : 'info'"
            :processing="t.status === 'running'"
          />

          <div v-if="t.error_message" class="text-xs" style="color: var(--bad)">
            {{ formatTaskError(t.error_message) }}
          </div>

          <div v-if="formatSummaryItems(t).length > 0" class="flex flex-wrap gap-2 pt-0.5">
            <span
              v-for="(pill, idx) in formatSummaryItems(t)"
              :key="idx"
              class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs tf-well"
            >
              <span class="opacity-65">{{ pill.label }}</span>
              <span
                class="font-medium tabular-nums"
                :style="{
                  color:
                    pill.tone === 'ok'
                      ? 'var(--ok)'
                      : pill.tone === 'warn'
                        ? 'var(--warn)'
                        : pill.tone === 'bad'
                          ? 'var(--bad)'
                          : 'var(--ink-bright)',
                }"
              >
                {{ pill.value }}
              </span>
            </span>
          </div>
        </div>
      </div>

      <!-- Read-only Task Detail Modal -->
      <n-modal
        v-model:show="detailOpen"
        preset="card"
        style="width: 680px; max-width: 94vw"
        :bordered="false"
      >
        <template #header>
          <div v-if="detailTask" class="flex items-center gap-2">
            <span class="font-semibold" style="color: var(--ink-bright)">
              {{ taskTypeLabel(detailTask.type) }}
            </span>
            <n-tag size="small" round :bordered="false" :type="statusMeta(detailTask.status).type">
              {{ statusMeta(detailTask.status).label }}
            </n-tag>
          </div>
        </template>

        <div v-if="detailTask" class="space-y-4 text-xs">
          <!-- Task Metadata -->
          <div class="space-y-2">
            <div v-if="detailTask.message" class="text-sm opacity-85">
              {{ detailTask.message }}
            </div>
            <div class="flex flex-wrap gap-x-4 gap-y-1 opacity-65 tabular-nums">
              <span>创建：{{ fmtTime(detailTask.created_at) }}</span>
              <span v-if="detailTask.started_at">开始：{{ fmtTime(detailTask.started_at) }}</span>
              <span v-if="detailTask.finished_at">结束：{{ fmtTime(detailTask.finished_at) }}</span>
              <span v-if="fmtDuration(detailTask.started_at, detailTask.finished_at)">
                {{ fmtDuration(detailTask.started_at, detailTask.finished_at) }}
              </span>
            </div>

            <n-progress
              v-if="showProgressBar(detailTask)"
              type="line"
              :height="6"
              :percentage="pct(detailTask.progress_current, detailTask.progress_total)"
              :status="detailTask.status === 'failed' ? 'error' : detailTask.status === 'cancelled' ? 'default' : 'info'"
              :processing="detailTask.status === 'running'"
            />

            <div v-if="detailTask.error_message" style="color: var(--bad)">
              {{ formatTaskError(detailTask.error_message) }}
            </div>

            <div v-if="formatSummaryItems(detailTask).length > 0" class="flex flex-wrap gap-2 pt-1">
              <span
                v-for="(pill, idx) in formatSummaryItems(detailTask)"
                :key="idx"
                class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs tf-well"
              >
                <span class="opacity-65">{{ pill.label }}</span>
                <span
                  class="font-medium tabular-nums"
                  :style="{
                    color:
                      pill.tone === 'ok'
                        ? 'var(--ok)'
                        : pill.tone === 'warn'
                          ? 'var(--warn)'
                          : pill.tone === 'bad'
                            ? 'var(--bad)'
                            : 'var(--ink-bright)',
                  }"
                >
                  {{ pill.value }}
                </span>
              </span>
            </div>
          </div>

          <!-- Read-only Affected Track Changes -->
          <div class="space-y-2 pt-3 border-t tf-line-soft">
            <div class="flex items-center justify-between gap-2">
              <span class="font-semibold" style="color: var(--ink-bright)">
                变更曲目明细
              </span>
              <span v-if="detailTotal > 0" class="opacity-60 tabular-nums">
                共 {{ detailTotal }} 条
              </span>
            </div>

            <div v-if="detailLoading" class="py-8 text-center opacity-55">
              正在加载明细...
            </div>
            <div v-else-if="detailLogs.length === 0" class="py-8 text-center opacity-60 tf-well rounded-xl px-4">
              {{ emptyDetailHint(detailTask) }}
            </div>
            <template v-else>
              <div class="max-h-[44vh] overflow-y-auto miufy-scrollbar space-y-2 pr-1">
                <div
                  v-for="log in detailLogs"
                  :key="log.id"
                  class="rounded-xl p-3 tf-well space-y-1.5"
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="font-medium" style="color: var(--ink-bright)">
                      {{ trackLineLabel(log.artist, log.title) }}
                    </span>
                    <n-tag size="tiny" round>{{ opTypeLabel(log.op_type) }}</n-tag>
                    <n-tag v-if="log.reverted" size="tiny" type="default" round>已回滚</n-tag>
                    <n-tag v-if="log.moved" size="tiny" type="info" round>路径移动</n-tag>
                    <n-tag v-if="log.cover_changed" size="tiny" type="warning" round>封面变更</n-tag>
                  </div>

                  <div v-if="log.moved" class="font-mono text-[11px] space-y-0.5 break-all">
                    <div class="opacity-65 line-through">{{ log.old_path }}</div>
                    <div style="color: var(--ok)">→ {{ log.new_path }}</div>
                  </div>

                  <div v-if="log.cover_changed" class="text-[11px] opacity-70">
                    内嵌封面已更新。
                  </div>

                  <div v-if="log.diff.length > 0" class="space-y-1 pt-1 border-t tf-line-soft">
                    <div v-for="d in log.diff" :key="d.field" class="flex flex-wrap items-baseline gap-1.5">
                      <span class="px-1.5 py-0.5 rounded text-[11px] shrink-0 opacity-75">
                        {{ fieldLabel(d.field) }}
                      </span>
                      <span class="text-rose-500 line-through break-all">{{ truncateVal(d.before) }}</span>
                      <span class="opacity-50">→</span>
                      <span class="break-all" style="color: var(--ok)">{{ truncateVal(d.after) }}</span>
                    </div>
                  </div>
                </div>
              </div>

              <div v-if="detailTotal > detailPageSize" class="pt-2 flex justify-center">
                <n-pagination
                  :page="detailPage"
                  :page-size="detailPageSize"
                  :item-count="detailTotal"
                  size="small"
                  @update:page="onDetailPageChange"
                />
              </div>
            </template>
          </div>
        </div>
      </n-modal>
    </div>
  </div>
</template>
