<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import { RotateCcw, RefreshCw, Search } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useLibraryStore } from '@/stores/library'

interface TrackGroup {
  group_key: string
  track_id: string | null
  lookup_path: string
  title: string
  artist: string
  album: string
  rel_path: string
  current_path: string
  format: string
  op_count: number
  active_count: number
  op_types: string[]
  last_op_type: string
  last_created_at: number
}

interface BatchGroup {
  batch_task_id: string
  task_type: string
  task_status: string
  task_message: string
  op_types: string[]
  total_logs: number
  track_count: number
  revertible_count: number
  reverted_count: number
  created_at: number
  sample_tracks: string[]
}

interface LogEntry {
  id: string
  batch_task_id: string | null
  track_id: string | null
  title?: string
  artist?: string
  album?: string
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

type HistoryTab = 'tracks' | 'batches'

const library = useLibraryStore()
const message = useMessage()
const dialog = useDialog()

const activeTab = ref<HistoryTab>('tracks')

// ---- Track History tab state ----
const search = ref('')
const page = ref(1)
const pageSize = 30

const groups = ref<TrackGroup[]>([])
const totalTracks = ref(0)
const totalLogs = ref(0)
const groupsLoading = ref(false)
const tracksDirty = ref(false)

const selectedKey = ref<string>('')
const trackLogs = ref<LogEntry[]>([])
const logsLoading = ref(false)

const selectedGroup = computed<TrackGroup | null>(
  () => groups.value.find((g) => g.group_key === selectedKey.value) ?? null,
)

// ---- Batch History tab state ----
const batchSearch = ref('')
const batchStatus = ref('')
const batchTypeFilter = ref('')
const batchPage = ref(1)
const batchPageSize = 30

const batches = ref<BatchGroup[]>([])
const totalBatches = ref(0)
const totalBatchRevertible = ref(0)
const batchesLoading = ref(false)
const batchesLoaded = ref(false)
const batchesDirty = ref(false)

const selectedBatchId = ref('')
const batchLogs = ref<LogEntry[]>([])
const batchLogsTotal = ref(0)
const batchLogsPage = ref(1)
const batchLogsPageSize = 50
const batchLogsLoading = ref(false)

const selectedBatch = computed<BatchGroup | null>(
  () => batches.value.find((b) => b.batch_task_id === selectedBatchId.value) ?? null,
)

const batchTypeOptions = [
  { label: '全部类型', value: '' },
  { label: '目录整理', value: 'organize' },
  { label: '批量刮削', value: 'scrape_batch' },
  { label: '声纹识别', value: 'fingerprint' },
  { label: '繁简转换', value: 'clean_opencc' },
  { label: '正则清洗', value: 'clean_regex' },
  { label: '封面压缩', value: 'cover_optimize' },
  { label: '批量编辑', value: 'batch_edit' },
  { label: '音频转码', value: 'transcode' },
  { label: '隔离重复文件', value: 'dedup_quarantine' },
  { label: '标签写入', value: 'tag_write' },
]

const batchStatusOptions = [
  { label: '全部批次', value: '' },
  { label: '可回滚', value: 'revertible' },
  { label: '已全部回滚', value: 'reverted' },
]

const BATCH_TYPE_LABELS: Record<string, string> = {
  organize: '目录整理',
  scrape_batch: '批量刮削',
  fingerprint: '声纹识别',
  clean_opencc: '繁简转换',
  clean_regex: '正则清洗',
  cover_optimize: '封面压缩',
  transcode: '音频转码',
  dedup_quarantine: '隔离重复文件',
  batch_edit: '批量编辑',
  tag_write: '标签写入',
  move: '目录整理',
  clean: '标签清洗',
}

function batchTypeLabel(t: string): string {
  return BATCH_TYPE_LABELS[t] || t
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

function truncateVal(val: string, limit = 120): string {
  const s = (val || '').replace(/\s+/g, ' ').trim()
  if (!s) return '（空）'
  return s.length > limit ? `${s.slice(0, limit)}...` : s
}

function fmtTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function fmtShortTime(ts: number): string {
  const d = new Date(ts * 1000)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function trackLineLabel(artist?: string, title?: string): string {
  const a = (artist || '').trim()
  const t = (title || '').trim() || '未知曲目'
  return a ? `${a} · ${t}` : t
}

function groupTooltip(g: TrackGroup): string {
  const parts = [trackLineLabel(g.artist, g.title)]
  if (g.album) parts.push(`专辑：${g.album}`)
  if (g.rel_path) parts.push(g.rel_path)
  return parts.join('\n')
}

// ---- Track History loaders ----
async function loadTrackLogs(g: TrackGroup | null) {
  if (!g) {
    trackLogs.value = []
    return
  }
  logsLoading.value = true
  try {
    const params = new URLSearchParams({ page: '1', page_size: '100' })
    if (g.track_id) params.set('track_id', g.track_id)
    else if (g.lookup_path) params.set('path', g.lookup_path)
    const res = await apiRequest<{ items: LogEntry[] }>(`/history?${params.toString()}`)
    trackLogs.value = res.items
  } finally {
    logsLoading.value = false
  }
}

async function selectGroup(g: TrackGroup) {
  selectedKey.value = g.group_key
  await loadTrackLogs(g)
}

async function loadGroups() {
  groupsLoading.value = true
  try {
    const params = new URLSearchParams({
      page: String(page.value),
      page_size: String(pageSize),
    })
    if (search.value.trim()) params.set('search', search.value.trim())

    const res = await apiRequest<{
      items: TrackGroup[]
      total: number
      total_logs: number
    }>(`/history/tracks?${params.toString()}`)

    groups.value = res.items
    totalTracks.value = res.total
    totalLogs.value = res.total_logs
    tracksDirty.value = false

    const stillExists = res.items.find((g) => g.group_key === selectedKey.value)
    if (stillExists) {
      await loadTrackLogs(stillExists)
    } else if (res.items.length > 0) {
      selectedKey.value = res.items[0].group_key
      await loadTrackLogs(res.items[0])
    } else {
      selectedKey.value = ''
      trackLogs.value = []
    }
  } finally {
    groupsLoading.value = false
  }
}

let searchTimer: ReturnType<typeof setTimeout> | null = null
function onSearchInput() {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    page.value = 1
    void loadGroups()
  }, 250)
}

function onPageChange(p: number) {
  page.value = p
  void loadGroups()
}

// ---- Batch History loaders ----
async function loadBatchLogs(batchTaskId: string) {
  if (!batchTaskId) {
    batchLogs.value = []
    batchLogsTotal.value = 0
    return
  }
  batchLogsLoading.value = true
  try {
    const params = new URLSearchParams({
      batch_task_id: batchTaskId,
      page: String(batchLogsPage.value),
      page_size: String(batchLogsPageSize),
    })
    const res = await apiRequest<{ items: LogEntry[]; total: number }>(
      `/history?${params.toString()}`,
    )
    batchLogs.value = res.items.filter((it) => it.op_type !== 'rollback')
    batchLogsTotal.value = res.total
  } finally {
    batchLogsLoading.value = false
  }
}

async function selectBatch(b: BatchGroup) {
  selectedBatchId.value = b.batch_task_id
  batchLogsPage.value = 1
  await loadBatchLogs(b.batch_task_id)
}

async function loadBatches() {
  batchesLoading.value = true
  try {
    const params = new URLSearchParams({
      page: String(batchPage.value),
      page_size: String(batchPageSize),
    })
    if (batchSearch.value.trim()) params.set('search', batchSearch.value.trim())
    if (batchStatus.value) params.set('status', batchStatus.value)
    if (batchTypeFilter.value) params.set('task_type', batchTypeFilter.value)

    const res = await apiRequest<{
      items: BatchGroup[]
      total: number
      total_revertible: number
      total_logs: number
    }>(`/history/batches?${params.toString()}`)

    batches.value = res.items
    totalBatches.value = res.total
    totalBatchRevertible.value = res.total_revertible
    batchesLoaded.value = true
    batchesDirty.value = false

    const stillExists = res.items.find((b) => b.batch_task_id === selectedBatchId.value)
    if (stillExists) {
      await loadBatchLogs(stillExists.batch_task_id)
    } else if (res.items.length > 0) {
      selectedBatchId.value = res.items[0].batch_task_id
      batchLogsPage.value = 1
      await loadBatchLogs(res.items[0].batch_task_id)
    } else {
      selectedBatchId.value = ''
      batchLogs.value = []
      batchLogsTotal.value = 0
    }
  } finally {
    batchesLoading.value = false
  }
}

let batchSearchTimer: ReturnType<typeof setTimeout> | null = null
function onBatchSearchInput() {
  if (batchSearchTimer) clearTimeout(batchSearchTimer)
  batchSearchTimer = setTimeout(() => {
    batchPage.value = 1
    void loadBatches()
  }, 250)
}

function onBatchStatusChange() {
  batchPage.value = 1
  void loadBatches()
}

function onBatchTypeChange() {
  batchPage.value = 1
  void loadBatches()
}

function onBatchPageChange(p: number) {
  batchPage.value = p
  void loadBatches()
}

function onBatchLogsPageChange(p: number) {
  batchLogsPage.value = p
  if (selectedBatchId.value) {
    void loadBatchLogs(selectedBatchId.value)
  }
}

function switchTab(tab: HistoryTab) {
  activeTab.value = tab
  if (tab === 'batches' && (!batchesLoaded.value || batchesDirty.value)) {
    void loadBatches()
  } else if (tab === 'tracks' && tracksDirty.value) {
    void loadGroups()
  }
}

function refreshActive() {
  if (activeTab.value === 'tracks') {
    void loadGroups()
  } else {
    void loadBatches()
  }
}

// ---- Rollback actions ----
function rollbackOne(log: LogEntry) {
  dialog.warning({
    title: '确认回滚该条操作？',
    content: '将从快照恢复旧标签、旧封面与原文件路径。',
    positiveText: '确认回滚',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiRequest(`/history/${log.id}/rollback`, { method: 'POST' })
        message.success('已回滚')
        batchesDirty.value = true
        await Promise.all([loadGroups(), library.refreshAll()])
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

function rollbackBatch(batch: BatchGroup) {
  dialog.warning({
    title: '确认整批回滚？',
    content: `将按逆序回滚「${batchTypeLabel(batch.task_type)}」批次下 ${batch.revertible_count} 条未回滚操作。`,
    positiveText: '整批回滚',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const res = await apiRequest<{ reverted: number; errors: unknown[] }>(
          `/history/batch/${batch.batch_task_id}/rollback`,
          { method: 'POST' },
        )
        message.success(`已回滚 ${res.reverted} 条操作`)
        tracksDirty.value = true
        await Promise.all([loadBatches(), library.refreshAll()])
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

onMounted(() => {
  void loadGroups()
})
</script>

<template>
  <div class="h-full flex flex-col overflow-y-auto md:overflow-hidden miufy-scrollbar px-4 md:px-8 pt-6 md:pt-8 pb-4">
    <div class="max-w-5xl w-full mx-auto flex-1 min-h-0 flex flex-col gap-5">
      <!-- Page Header (matches 审核 / 任务) -->
      <div class="shrink-0 flex flex-wrap items-end justify-between gap-3">
        <div class="space-y-1">
          <h1 class="text-2xl font-semibold tracking-tight" style="color: var(--ink-bright)">
            历史
          </h1>
          <div class="text-xs opacity-65">
            {{
              activeTab === 'tracks'
                ? '按歌曲查看变更历史，支持搜索与单曲回滚。'
                : '查看批量操作批次的变更明细，支持一键整批回滚。'
            }}
          </div>
        </div>
        <n-button
          size="small"
          :loading="activeTab === 'tracks' ? groupsLoading : batchesLoading"
          @click="refreshActive"
        >
          <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
          刷新
        </n-button>
      </div>

      <!-- Unified Tag Bar Row (matches 审核 / 任务) -->
      <div class="shrink-0 flex flex-wrap items-center justify-between gap-3">
        <div class="inline-flex rounded-xl p-1 text-xs tf-seg-track">
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="activeTab === 'tracks' ? 'tf-seg-btn-active' : ''"
            @click="switchTab('tracks')"
          >
            歌曲历史
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="activeTab === 'batches' ? 'tf-seg-btn-active' : ''"
            @click="switchTab('batches')"
          >
            操作历史
          </button>
        </div>
        <div class="text-xs opacity-65 tabular-nums whitespace-nowrap">
          <template v-if="activeTab === 'tracks'">
            共 <b>{{ totalTracks }}</b> 首歌曲 · <b>{{ totalLogs }}</b> 条变更
          </template>
          <template v-else>
            共 <b>{{ totalBatches }}</b> 次批量操作 · 可回滚 <b>{{ totalBatchRevertible }}</b> 条
          </template>
        </div>
      </div>

      <!-- TAB 1: 歌曲历史 (Per-song history + single-entry rollback only) -->
      <div v-if="activeTab === 'tracks'" class="flex-1 min-h-0 flex flex-col gap-3.5">
        <div class="shrink-0 flex flex-wrap items-center gap-2.5">
          <n-input
            v-model:value="search"
            size="small"
            round
            clearable
            style="max-width: 340px; min-width: 200px; flex: 1 1 220px"
            placeholder="搜索歌名 / 歌手 / 专辑 / 路径..."
            @input="onSearchInput"
            @clear="onSearchInput"
          >
            <template #prefix><Search class="w-3.5 h-3.5 opacity-55" /></template>
          </n-input>
        </div>

        <div v-if="!groupsLoading && groups.length === 0" class="py-16 text-center text-sm opacity-55">
          {{ search.trim() ? '没有匹配的变更历史记录。' : '暂无操作记录。' }}
        </div>

        <div v-else class="flex-1 min-h-0 grid grid-cols-1 md:grid-cols-[310px_1fr] gap-5">
          <!-- Left Pane: Compact single-line song list with independent scroll -->
          <div class="flex flex-col min-h-0 max-h-[42vh] md:max-h-none">
            <div class="tf-surface flex-1 min-h-0 flex flex-col overflow-hidden">
              <div class="flex-1 min-h-0 overflow-y-auto miufy-scrollbar">
                <button
                  v-for="g in groups"
                  :key="g.group_key"
                  type="button"
                  :title="groupTooltip(g)"
                  class="w-full text-left px-3 py-2.5 flex items-center justify-between gap-2 transition-colors tf-row border-l-2"
                  :class="selectedKey === g.group_key ? 'tf-row-active border-l-[var(--accent)]' : 'border-l-transparent'"
                  @click="selectGroup(g)"
                >
                  <span class="text-[13px] truncate" style="color: var(--ink-bright)">
                    {{ trackLineLabel(g.artist, g.title) }}
                  </span>
                  <span class="text-[11px] tabular-nums shrink-0 px-1.5 py-0.5 rounded-full tf-well">
                    {{ g.op_count }} 次
                  </span>
                </button>
              </div>
            </div>

            <div v-if="totalTracks > pageSize" class="shrink-0 pt-2.5 flex justify-center">
              <n-pagination
                :page="page"
                :page-size="pageSize"
                :item-count="totalTracks"
                size="small"
                @update:page="onPageChange"
              />
            </div>
          </div>

          <!-- Right Pane: Fixed song header + independent scrollable timeline -->
          <div class="min-w-0 min-h-0 flex flex-col gap-3 md:overflow-hidden">
            <div v-if="!selectedGroup" class="tf-surface p-10 text-center text-sm opacity-55">
              在左侧选择一首歌曲查看变更历史。
            </div>

            <template v-else>
              <div class="tf-surface p-4 space-y-1.5 shrink-0">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-2 min-w-0">
                    <span class="text-base font-semibold truncate" style="color: var(--ink-bright)">
                      {{ selectedGroup.title }}
                    </span>
                    <span
                      v-if="selectedGroup.format"
                      class="text-[10px] uppercase px-1.5 py-0.5 rounded-full tf-well shrink-0"
                    >
                      {{ selectedGroup.format }}
                    </span>
                  </div>
                  <span class="text-xs opacity-65 tabular-nums shrink-0">
                    共 {{ trackLogs.length }} 条记录
                    <template v-if="selectedGroup.active_count > 0">
                      （可回滚 {{ selectedGroup.active_count }} 条）
                    </template>
                  </span>
                </div>
                <div class="text-xs opacity-70 truncate">
                  {{ selectedGroup.artist || '未知歌手' }}
                  <template v-if="selectedGroup.album"> · {{ selectedGroup.album }}</template>
                </div>
                <div class="text-[11px] font-mono opacity-55 break-all">
                  {{ selectedGroup.rel_path }}
                </div>
              </div>

              <div v-if="logsLoading" class="py-10 text-center text-xs opacity-55">
                正在加载变更记录...
              </div>
              <div v-else-if="trackLogs.length === 0" class="py-10 text-center text-xs opacity-55">
                暂无变更记录。
              </div>
              <div v-else class="flex-1 min-h-0 md:overflow-y-auto miufy-scrollbar space-y-2.5 md:pr-1 pb-2">
                <div
                  v-for="log in trackLogs"
                  :key="log.id"
                  class="tf-surface p-4 text-xs space-y-2.5"
                >
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <n-tag size="tiny" round>{{ opTypeLabel(log.op_type) }}</n-tag>
                      <n-tag v-if="log.reverted" size="tiny" type="default" round>已回滚</n-tag>
                      <n-tag v-if="log.moved" size="tiny" type="info" round>路径移动</n-tag>
                      <n-tag v-if="log.cover_changed" size="tiny" type="warning" round>封面变更</n-tag>
                      <span class="opacity-55 tabular-nums ml-1">{{ fmtTime(log.created_at) }}</span>
                    </div>
                    <n-button
                      v-if="!log.reverted && log.op_type !== 'rollback'"
                      size="tiny"
                      type="warning"
                      @click="rollbackOne(log)"
                    >
                      <template #icon><RotateCcw class="w-3 h-3" /></template>
                      回滚
                    </n-button>
                  </div>

                  <div v-if="log.moved" class="rounded-lg p-2.5 tf-well space-y-1 font-mono text-[11px] break-all">
                    <div class="opacity-65 line-through">{{ log.old_path }}</div>
                    <div style="color: var(--ok)">→ {{ log.new_path }}</div>
                  </div>

                  <div v-if="log.cover_changed" class="text-[11px] opacity-70">
                    内嵌封面已更新（已留快照，支持回滚恢复原封面）。
                  </div>

                  <div v-if="log.diff.length > 0" class="space-y-1.5 pt-1 border-t tf-line-soft">
                    <div v-for="d in log.diff" :key="d.field" class="flex flex-wrap items-baseline gap-1.5">
                      <span class="px-1.5 py-0.5 rounded tf-well text-[11px] shrink-0">
                        {{ fieldLabel(d.field) }}
                      </span>
                      <span class="text-rose-500 line-through break-all">{{ truncateVal(d.before) }}</span>
                      <span class="opacity-50">→</span>
                      <span class="break-all" style="color: var(--ok)">{{ truncateVal(d.after) }}</span>
                    </div>
                  </div>
                </div>
              </div>
            </template>
          </div>
        </div>
      </div>

      <!-- TAB 2: 操作历史 (Batch operation history + batch rollback) -->
      <div v-else class="flex-1 min-h-0 flex flex-col gap-3.5">
        <div class="shrink-0 flex flex-wrap items-center gap-2.5">
          <n-input
            v-model:value="batchSearch"
            size="small"
            round
            clearable
            style="max-width: 320px; min-width: 180px; flex: 1 1 200px"
            placeholder="搜索操作类型 / 歌名 / 歌手..."
            @input="onBatchSearchInput"
            @clear="onBatchSearchInput"
          >
            <template #prefix><Search class="w-3.5 h-3.5 opacity-55" /></template>
          </n-input>
          <n-select
            v-model:value="batchTypeFilter"
            size="small"
            style="width: 132px"
            :options="batchTypeOptions"
            @update:value="onBatchTypeChange"
          />
          <n-select
            v-model:value="batchStatus"
            size="small"
            style="width: 120px"
            :options="batchStatusOptions"
            @update:value="onBatchStatusChange"
          />
        </div>

        <div v-if="!batchesLoading && batches.length === 0" class="py-16 text-center text-sm opacity-55">
          {{ batchSearch.trim() || batchStatus || batchTypeFilter ? '没有匹配的批量操作记录。' : '暂无批量操作记录。' }}
        </div>

        <div v-else class="flex-1 min-h-0 grid grid-cols-1 md:grid-cols-[310px_1fr] gap-5">
          <!-- Left Pane: Batch list with independent scroll -->
          <div class="flex flex-col min-h-0 max-h-[42vh] md:max-h-none">
            <div class="tf-surface flex-1 min-h-0 flex flex-col overflow-hidden">
              <div class="flex-1 min-h-0 overflow-y-auto miufy-scrollbar">
                <button
                  v-for="b in batches"
                  :key="b.batch_task_id"
                  type="button"
                  class="w-full text-left px-3.5 py-2.5 space-y-1 transition-colors tf-row border-l-2"
                  :class="selectedBatchId === b.batch_task_id ? 'tf-row-active border-l-[var(--accent)]' : 'border-l-transparent'"
                  @click="selectBatch(b)"
                >
                  <div class="flex items-center justify-between gap-2">
                    <span class="text-[13px] font-medium truncate" style="color: var(--ink-bright)">
                      {{ batchTypeLabel(b.task_type) }}
                    </span>
                    <span
                      v-if="b.revertible_count > 0"
                      class="text-[11px] tabular-nums shrink-0 px-1.5 py-0.5 rounded-full"
                      style="background: color-mix(in srgb, var(--warn) 16%, transparent); color: var(--warn)"
                    >
                      可回滚 {{ b.revertible_count }}
                    </span>
                    <span
                      v-else
                      class="text-[11px] tabular-nums shrink-0 px-1.5 py-0.5 rounded-full tf-well opacity-65"
                    >
                      已回滚
                    </span>
                  </div>
                  <div class="flex items-center justify-between gap-2 text-[11px] opacity-60 tabular-nums">
                    <span class="truncate">涉及 {{ b.track_count }} 首</span>
                    <span class="shrink-0">{{ fmtShortTime(b.created_at) }}</span>
                  </div>
                </button>
              </div>
            </div>

            <div v-if="totalBatches > batchPageSize" class="shrink-0 pt-2.5 flex justify-center">
              <n-pagination
                :page="batchPage"
                :page-size="batchPageSize"
                :item-count="totalBatches"
                size="small"
                @update:page="onBatchPageChange"
              />
            </div>
          </div>

          <!-- Right Pane: Fixed batch header + batch rollback + independent scrollable details -->
          <div class="min-w-0 min-h-0 flex flex-col gap-3 md:overflow-hidden">
            <div v-if="!selectedBatch" class="tf-surface p-10 text-center text-sm opacity-55">
              在左侧选择一次批量操作查看变更明细。
            </div>

            <template v-else>
              <div class="tf-surface p-4 shrink-0 flex flex-wrap items-start justify-between gap-3">
                <div class="space-y-1.5 min-w-0 flex-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="text-base font-semibold" style="color: var(--ink-bright)">
                      {{ batchTypeLabel(selectedBatch.task_type) }}
                    </span>
                    <n-tag size="tiny" round :bordered="false">
                      涉及 {{ selectedBatch.track_count }} 首
                    </n-tag>
                    <n-tag size="tiny" round :bordered="false">
                      共 {{ selectedBatch.total_logs }} 条变更
                    </n-tag>
                    <n-tag
                      v-if="selectedBatch.revertible_count > 0"
                      size="tiny"
                      round
                      :bordered="false"
                      type="warning"
                    >
                      可回滚 {{ selectedBatch.revertible_count }} 条
                    </n-tag>
                    <n-tag v-else size="tiny" round :bordered="false" type="default">
                      已全部回滚
                    </n-tag>
                  </div>
                  <div class="text-xs opacity-65 tabular-nums">
                    {{ fmtTime(selectedBatch.created_at) }}
                    <template v-if="selectedBatch.task_message">
                      · {{ selectedBatch.task_message }}
                    </template>
                  </div>
                </div>
                <n-button
                  v-if="selectedBatch.revertible_count > 0"
                  size="small"
                  type="warning"
                  @click="rollbackBatch(selectedBatch)"
                >
                  <template #icon><RotateCcw class="w-3.5 h-3.5" /></template>
                  整批回滚
                </n-button>
              </div>

              <div v-if="batchLogsLoading" class="py-10 text-center text-xs opacity-55">
                正在加载批次明细...
              </div>
              <div v-else-if="batchLogs.length === 0" class="py-10 text-center text-xs opacity-55">
                暂无变更明细。
              </div>
              <div v-else class="flex-1 min-h-0 md:overflow-y-auto miufy-scrollbar space-y-2.5 md:pr-1 pb-2">
                <div
                  v-for="log in batchLogs"
                  :key="log.id"
                  class="tf-surface p-4 text-xs space-y-2"
                >
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex flex-wrap items-center gap-1.5 min-w-0">
                      <span class="font-medium truncate" style="color: var(--ink-bright)">
                        {{ trackLineLabel(log.artist, log.title) }}
                      </span>
                      <n-tag size="tiny" round>{{ opTypeLabel(log.op_type) }}</n-tag>
                      <n-tag v-if="log.reverted" size="tiny" type="default" round>已回滚</n-tag>
                      <n-tag v-if="log.moved" size="tiny" type="info" round>路径移动</n-tag>
                      <n-tag v-if="log.cover_changed" size="tiny" type="warning" round>封面变更</n-tag>
                    </div>
                    <span class="opacity-50 tabular-nums shrink-0">{{ fmtShortTime(log.created_at) }}</span>
                  </div>

                  <div v-if="log.moved" class="rounded-lg p-2.5 tf-well space-y-1 font-mono text-[11px] break-all">
                    <div class="opacity-65 line-through">{{ log.old_path }}</div>
                    <div style="color: var(--ok)">→ {{ log.new_path }}</div>
                  </div>

                  <div v-if="log.cover_changed" class="text-[11px] opacity-70">
                    内嵌封面已更新。
                  </div>

                  <div v-if="log.diff.length > 0" class="space-y-1.5 pt-1 border-t tf-line-soft">
                    <div v-for="d in log.diff" :key="d.field" class="flex flex-wrap items-baseline gap-1.5">
                      <span class="px-1.5 py-0.5 rounded tf-well text-[11px] shrink-0">
                        {{ fieldLabel(d.field) }}
                      </span>
                      <span class="text-rose-500 line-through break-all">{{ truncateVal(d.before) }}</span>
                      <span class="opacity-50">→</span>
                      <span class="break-all" style="color: var(--ok)">{{ truncateVal(d.after) }}</span>
                    </div>
                  </div>
                </div>
              </div>

              <div v-if="batchLogsTotal > batchLogsPageSize" class="shrink-0 pt-1 flex justify-center">
                <n-pagination
                  :page="batchLogsPage"
                  :page-size="batchLogsPageSize"
                  :item-count="batchLogsTotal"
                  size="small"
                  @update:page="onBatchLogsPageChange"
                />
              </div>
            </template>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
