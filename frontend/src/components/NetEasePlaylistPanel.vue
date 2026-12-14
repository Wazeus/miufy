<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useMessage } from 'naive-ui'
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  ListMusic,
  Play,
  RefreshCw,
  Search,
  Trash2,
  XCircle,
} from '@/components/icons'
import { apiDownload, apiRequest } from '@/api/client'
import { useLibraryStore } from '@/stores/library'
import { usePlayerStore } from '@/stores/player'
import { useTasksStore } from '@/stores/tasks'
import { useThemeStore } from '@/stores/theme'
import type { TaskItem, Track } from '@/types'

interface MatchedItem {
  track_id: string
  path: string
  rel_path: string
  title: string
  artist: string
  album: string
  format: string
  bitrate_kbps: number
  sample_rate_hz: number
  bit_depth: number
  duration_ms: number
  file_size: number
  lossless: boolean
  has_cover: boolean
  has_embedded_lyrics: boolean
  has_sidecar_lrc: boolean
  local_quality_tier: string
  local_quality_rank: number
  local_quality_label: string
  match_score: number
  netease_id: string
  netease_title: string
  netease_artist: string
  netease_artists: string[]
  netease_album: string
  netease_duration_ms: number
  netease_fee: number
  netease_fee_type: string
  netease_max_kbps: number
  netease_quality_tier: string
  netease_quality_rank: number
  netease_quality_label: string
  can_upgrade: boolean
  netease_url: string
}

interface NoCopyrightItem {
  track_id: string
  path: string
  rel_path: string
  title: string
  artist: string
  local_quality_label: string
  match_score: number
  netease_id: string
  netease_title: string
  netease_artist: string
  netease_quality_label: string
  netease_url: string
  reason: string
}

interface NotFoundItem {
  track_id: string
  path: string
  rel_path: string
  title: string
  artist: string
  local_quality_label: string
  reason: string
  best_score?: number
  best_candidate_title?: string
  best_candidate_artist?: string
  error?: string
}

interface PlaylistReport {
  generated_at: number | null
  partial: boolean
  scope: string
  quality_filter: string
  min_score: number
  scanned_tracks: number
  matched_count: number
  upgradeable_count: number
  no_copyright_count: number
  not_found_count: number
  matched: MatchedItem[]
  no_copyright: NoCopyrightItem[]
  not_found: NotFoundItem[]
  active_task?: TaskItem | null
}

interface ExportChunk {
  index: number
  start: number
  end: number
  count: number
  text: string
}

interface ExportPreview {
  format: string
  count: number
  total_before_dedup: number
  duplicate_removed: number
  filename: string
  text: string
  chunks: ExportChunk[]
}

const route = useRoute()
const library = useLibraryStore()
const player = usePlayerStore()
const tasks = useTasksStore()
const theme = useThemeStore()
const message = useMessage()

const NE_PREFS_KEY = 'miufy_netease_playlist_prefs'
const VALID_QUALITY_FILTERS = ['all', 'non_lossless', 'below_320', 'below_192'] as const
const VALID_EXPORT_FORMATS = ['numbered_space', 'title_dash_artist', 'artist_dash_title', 'title_space_artist', 'netease_links', 'csv'] as const
const VALID_MIN_NE_QUALITIES = ['any', 'exhigh', 'lossless', 'hires'] as const
const VALID_CHUNK_SIZES = new Set([0, 100, 200, 300, 500])

interface NetEasePrefs {
  qualityFilter?: 'all' | 'non_lossless' | 'below_320' | 'below_192'
  minScore?: number
  forceRefresh?: boolean
  exportFormat?: 'numbered_space' | 'title_dash_artist' | 'artist_dash_title' | 'title_space_artist' | 'netease_links' | 'csv'
  useNeteaseNames?: boolean
  dedupByNeteaseId?: boolean
  excludePaidAlbum?: boolean
  onlyUpgrade?: boolean
  minNeteaseQuality?: 'any' | 'exhigh' | 'lossless' | 'hires'
  chunkSize?: number
}

function loadNetEasePrefs(): NetEasePrefs {
  try {
    const raw = localStorage.getItem(NE_PREFS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as NetEasePrefs) : {}
  } catch {
    return {}
  }
}

const savedNePrefs = loadNetEasePrefs()

// Scope & scan config
const scope = ref<'all' | 'selected'>('all')
const qualityFilter = ref<'all' | 'non_lossless' | 'below_320' | 'below_192'>(
  savedNePrefs.qualityFilter && (VALID_QUALITY_FILTERS as readonly string[]).includes(savedNePrefs.qualityFilter)
    ? savedNePrefs.qualityFilter
    : 'non_lossless',
)
const minScore = ref<number>(
  typeof savedNePrefs.minScore === 'number' && savedNePrefs.minScore >= 50 && savedNePrefs.minScore <= 98
    ? savedNePrefs.minScore
    : 80,
)
const forceRefresh = ref(typeof savedNePrefs.forceRefresh === 'boolean' ? savedNePrefs.forceRefresh : false)
const scopeCounts = ref({ all: 0, non_lossless: 0, below_320: 0, below_192: 0 })
const neteaseQps = ref(2.0)
const neteaseHasCookie = ref(false)
const scanSubmitting = ref(false)

// Report & active task
const report = ref<PlaylistReport | null>(null)
const reportLoading = ref(false)
const clearingReport = ref(false)
const showDetails = ref(false)
const detailTab = ref<'matched' | 'no_copyright' | 'not_found'>('matched')
const detailSearch = ref('')
const detailPage = ref(1)
const DETAIL_PAGE_SIZE = 50
const selectedMatchedIds = ref<string[]>([])
let suppressExportWatch = false

// Export options
const exportFormat = ref<
  'numbered_space' | 'title_dash_artist' | 'artist_dash_title' | 'title_space_artist' | 'netease_links' | 'csv'
>(
  savedNePrefs.exportFormat && (VALID_EXPORT_FORMATS as readonly string[]).includes(savedNePrefs.exportFormat)
    ? savedNePrefs.exportFormat
    : 'numbered_space',
)
const useNeteaseNames = ref(typeof savedNePrefs.useNeteaseNames === 'boolean' ? savedNePrefs.useNeteaseNames : true)
const dedupByNeteaseId = ref(typeof savedNePrefs.dedupByNeteaseId === 'boolean' ? savedNePrefs.dedupByNeteaseId : true)
const excludePaidAlbum = ref(typeof savedNePrefs.excludePaidAlbum === 'boolean' ? savedNePrefs.excludePaidAlbum : true)
const onlyUpgrade = ref(typeof savedNePrefs.onlyUpgrade === 'boolean' ? savedNePrefs.onlyUpgrade : false)
const minNeteaseQuality = ref<'any' | 'exhigh' | 'lossless' | 'hires'>(
  savedNePrefs.minNeteaseQuality && (VALID_MIN_NE_QUALITIES as readonly string[]).includes(savedNePrefs.minNeteaseQuality)
    ? savedNePrefs.minNeteaseQuality
    : 'any',
)
const chunkSize = ref<number>(
  typeof savedNePrefs.chunkSize === 'number' && VALID_CHUNK_SIZES.has(savedNePrefs.chunkSize)
    ? savedNePrefs.chunkSize
    : 0,
)

const exportPreview = ref<ExportPreview | null>(null)
const exportLoading = ref(false)
const downloading = ref(false)
const copiedChunks = ref<Set<number>>(new Set())

const formatOptions = [
  { label: '序号. 歌名 歌手（网易云文字导入推荐）', value: 'numbered_space' },
  { label: '歌名 - 歌手', value: 'title_dash_artist' },
  { label: '歌手 - 歌名', value: 'artist_dash_title' },
  { label: '歌名 歌手', value: 'title_space_artist' },
  { label: '网易云单曲链接', value: 'netease_links' },
  { label: '完整明细 (.csv)', value: 'csv' },
]

const nameSourceOptions = [
  { label: '网易云官方名称（推荐）', value: true },
  { label: '本地曲库标签', value: false },
]

const minQualityOptions = [
  { label: '不限音质', value: 'any' },
  { label: '极高 320k+', value: 'exhigh' },
  { label: '无损 FLAC+', value: 'lossless' },
  { label: 'Hi-Res', value: 'hires' },
]

const chunkSizeOptions = [
  { label: '不分组', value: 0 },
  { label: '每批 100 首', value: 100 },
  { label: '每批 200 首', value: 200 },
  { label: '每批 300 首', value: 300 },
  { label: '每批 500 首', value: 500 },
]

const targetCount = computed(() => scopeCounts.value[qualityFilter.value] ?? 0)

const activeTask = computed<TaskItem | null>(() => {
  const fromStore = tasks.items.find(
    (t) => t.type === 'netease_playlist_scan' && (t.status === 'queued' || t.status === 'running'),
  )
  if (fromStore) return fromStore
  const fromReport = report.value?.active_task
  if (fromReport && (fromReport.status === 'queued' || fromReport.status === 'running')) {
    return fromReport
  }
  return null
})

function pct(cur: number, tot: number): number {
  if (!tot || tot <= 0) return 0
  return Math.min(100, Math.round((cur / tot) * 100))
}

function fmtTime(ts: number | null): string {
  if (!ts) return ''
  return new Date(ts * 1000).toLocaleString()
}

function feeLabel(feeType: string): { text: string; type: 'success' | 'warning' | 'error' | 'default' } {
  switch (feeType) {
    case 'free':
      return { text: '免费', type: 'success' }
    case 'vip':
      return { text: 'VIP', type: 'warning' }
    case 'vip_hq':
      return { text: '高音质VIP', type: 'warning' }
    case 'paid_album':
      return { text: '数字专辑', type: 'error' }
    default:
      return { text: '受限', type: 'default' }
  }
}

function notFoundReason(item: NotFoundItem): string {
  switch (item.reason) {
    case 'missing_title':
      return '缺少歌名标签'
    case 'search_error':
      return item.error ? `请求失败：${item.error}` : '搜索请求失败'
    case 'no_results':
      return '网易云无搜索结果'
    case 'below_threshold': {
      const cand = item.best_candidate_title
        ? `（最接近：${item.best_candidate_artist || '未知'} - ${item.best_candidate_title}）`
        : ''
      return `最高分 ${item.best_score ?? 0} 低于阈值${cand}`
    }
    default:
      return item.reason || '未匹配'
  }
}

const filteredMatched = computed(() => {
  const kw = detailSearch.value.trim().toLowerCase()
  const list = report.value?.matched || []
  if (!kw) return list
  return list.filter(
    (it) =>
      it.title.toLowerCase().includes(kw) ||
      it.artist.toLowerCase().includes(kw) ||
      it.netease_title.toLowerCase().includes(kw) ||
      it.netease_artist.toLowerCase().includes(kw) ||
      it.rel_path.toLowerCase().includes(kw),
  )
})

const filteredNoCopyright = computed(() => {
  const kw = detailSearch.value.trim().toLowerCase()
  const list = report.value?.no_copyright || []
  if (!kw) return list
  return list.filter(
    (it) =>
      it.title.toLowerCase().includes(kw) ||
      it.artist.toLowerCase().includes(kw) ||
      it.netease_title.toLowerCase().includes(kw) ||
      it.rel_path.toLowerCase().includes(kw),
  )
})

const filteredNotFound = computed(() => {
  const kw = detailSearch.value.trim().toLowerCase()
  const list = report.value?.not_found || []
  if (!kw) return list
  return list.filter(
    (it) =>
      it.title.toLowerCase().includes(kw) ||
      it.artist.toLowerCase().includes(kw) ||
      it.rel_path.toLowerCase().includes(kw),
  )
})

function feeBadgeClass(feeType: string): string {
  switch (feeType) {
    case 'free':
      return 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
    case 'vip':
    case 'vip_hq':
      return 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
    case 'paid_album':
      return 'bg-rose-500/15 text-rose-600 dark:text-rose-400'
    default:
      return 'bg-slate-500/15 text-slate-600 dark:text-slate-300'
  }
}

const previewDisplayText = computed(() => {
  if (exportLoading.value) return '正在生成预览...'
  const txt = exportPreview.value?.text || ''
  if (!txt) return '当前筛选条件下没有可导出的歌曲。'
  const lines = txt.split('\n')
  if (lines.length <= 100) return txt
  const totalCount = exportPreview.value?.count ?? lines.length
  return `${lines.slice(0, 100).join('\n')}\n...（预览仅展示前 100 行，共 ${totalCount} 首；点击上方「一键复制」或「下载」可获取完整歌单）`
})

const pagedMatched = computed(() => {
  const start = (detailPage.value - 1) * DETAIL_PAGE_SIZE
  return filteredMatched.value.slice(start, start + DETAIL_PAGE_SIZE)
})

const pagedNoCopyright = computed(() => {
  const start = (detailPage.value - 1) * DETAIL_PAGE_SIZE
  return filteredNoCopyright.value.slice(start, start + DETAIL_PAGE_SIZE)
})

const pagedNotFound = computed(() => {
  const start = (detailPage.value - 1) * DETAIL_PAGE_SIZE
  return filteredNotFound.value.slice(start, start + DETAIL_PAGE_SIZE)
})

const activeDetailTotal = computed(() => {
  if (detailTab.value === 'matched') return filteredMatched.value.length
  if (detailTab.value === 'no_copyright') return filteredNoCopyright.value.length
  return filteredNotFound.value.length
})

watch([detailTab, detailSearch], () => {
  detailPage.value = 1
})

const selectedSet = computed(() => new Set(selectedMatchedIds.value))

const allFilteredMatchedSelected = computed(() => {
  const list = filteredMatched.value
  return list.length > 0 && list.every((it) => selectedSet.value.has(it.track_id))
})

function toggleMatchedId(trackId: string, checked: boolean) {
  if (checked) {
    if (!selectedSet.value.has(trackId)) {
      selectedMatchedIds.value.push(trackId)
    }
  } else {
    selectedMatchedIds.value = selectedMatchedIds.value.filter((id) => id !== trackId)
  }
}

function toggleAllFilteredMatched(checked: boolean) {
  const ids = new Set(filteredMatched.value.map((it) => it.track_id))
  if (checked) {
    const merged = new Set(selectedMatchedIds.value)
    for (const id of ids) merged.add(id)
    selectedMatchedIds.value = Array.from(merged)
  } else {
    selectedMatchedIds.value = selectedMatchedIds.value.filter((id) => !ids.has(id))
  }
}

function buildExportPayload(overrideFormat?: string) {
  return {
    track_ids: selectedMatchedIds.value,
    format: overrideFormat || exportFormat.value,
    use_netease_names: useNeteaseNames.value,
    dedup_by_netease_id: dedupByNeteaseId.value,
    exclude_paid_album: excludePaidAlbum.value,
    only_upgrade: onlyUpgrade.value,
    min_netease_quality: minNeteaseQuality.value,
    chunk_size: chunkSize.value,
  }
}

async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // Fallback below for HTTP LAN / NAS environments
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.left = '-9999px'
    ta.style.top = '0'
    ta.setAttribute('readonly', '')
    document.body.appendChild(ta)
    ta.focus()
    ta.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}

async function loadScopePreview() {
  try {
    const res = await apiRequest<{
      counts: { all: number; non_lossless: number; below_320: number; below_192: number }
      netease_qps: number
      netease_has_cookie: boolean
    }>('/netease-playlist/preview-scope', {
      method: 'POST',
      body: JSON.stringify({
        scope: scope.value,
        track_ids: scope.value === 'selected' ? library.checkedIds : null,
      }),
    })
    scopeCounts.value = res.counts
    neteaseQps.value = res.netease_qps
    neteaseHasCookie.value = res.netease_has_cookie
  } catch {
    // ignore transient errors
  }
}

async function loadReport() {
  reportLoading.value = true
  try {
    const data = await apiRequest<PlaylistReport>('/netease-playlist/report')
    suppressExportWatch = true
    report.value = data
    selectedMatchedIds.value = (data.matched || []).map((it) => it.track_id)
    copiedChunks.value = new Set()
    detailPage.value = 1
    if ((data.matched || []).length > 0) {
      await refreshExportPreview()
    } else {
      exportPreview.value = null
    }
  } catch (err) {
    message.error(String(err))
  } finally {
    suppressExportWatch = false
    reportLoading.value = false
  }
}

async function clearReport() {
  clearingReport.value = true
  try {
    await apiRequest('/netease-playlist/report', { method: 'DELETE' })
    suppressExportWatch = true
    report.value = null
    exportPreview.value = null
    selectedMatchedIds.value = []
    copiedChunks.value = new Set()
    showDetails.value = false
    detailPage.value = 1
    message.success('已清空匹配结果')
  } catch (err) {
    message.error(String(err))
  } finally {
    suppressExportWatch = false
    clearingReport.value = false
  }
}

let previewTimer: ReturnType<typeof setTimeout> | null = null
function scheduleExportPreview() {
  if (suppressExportWatch || !report.value?.matched?.length) return
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(() => {
    void refreshExportPreview()
  }, 120)
}

async function refreshExportPreview() {
  if (!report.value?.matched?.length) {
    exportPreview.value = null
    return
  }
  exportLoading.value = true
  try {
    const res = await apiRequest<ExportPreview>('/netease-playlist/export', {
      method: 'POST',
      body: JSON.stringify(buildExportPayload()),
    })
    exportPreview.value = res
    copiedChunks.value = new Set()
  } catch (err) {
    message.error(String(err))
  } finally {
    exportLoading.value = false
  }
}

async function startScan() {
  if (scope.value === 'selected' && library.checkedIds.length === 0) {
    message.warning('当前没有在曲库工作台勾选任何曲目，请先勾选或切换为「全部曲库」')
    return
  }
  if (targetCount.value === 0) {
    message.warning('当前筛选条件下没有可扫描的曲目')
    return
  }
  scanSubmitting.value = true
  try {
    const res = await apiRequest<{ task_id: string; target_count: number }>('/netease-playlist/scan', {
      method: 'POST',
      body: JSON.stringify({
        scope: scope.value,
        track_ids: scope.value === 'selected' ? library.checkedIds : null,
        quality_filter: qualityFilter.value,
        min_score: minScore.value,
        force_refresh: forceRefresh.value,
      }),
    })
    message.success(`已提交网易云曲库匹配任务（${res.target_count} 首）`)
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  } finally {
    scanSubmitting.value = false
  }
}

async function cancelActiveTask() {
  if (!activeTask.value) return
  try {
    await tasks.cancel(activeTask.value.id)
    message.info('已发送取消指令，稍后保存已匹配的结果')
  } catch (err) {
    message.error(String(err))
  }
}

async function copyFullText() {
  const txt = exportPreview.value?.text || ''
  if (!txt) {
    message.warning('当前没有可复制的歌单内容')
    return
  }
  const ok = await copyToClipboard(txt)
  if (ok) {
    message.success(`已复制 ${exportPreview.value?.count ?? 0} 首歌曲，可直接粘贴到网易云「文字导入」`)
  } else {
    message.error('复制失败，请手动选中预览文本复制')
  }
}

async function copyChunk(chunk: ExportChunk) {
  const ok = await copyToClipboard(chunk.text)
  if (ok) {
    const next = new Set(copiedChunks.value)
    next.add(chunk.index)
    copiedChunks.value = next
    message.success(`已复制第 ${chunk.index} 批（${chunk.start}-${chunk.end}，共 ${chunk.count} 首）`)
  } else {
    message.error('复制失败，请重试或下载 .txt 文件')
  }
}

async function downloadExport(overrideFormat?: string) {
  downloading.value = true
  try {
    const { blob, filename } = await apiDownload('/netease-playlist/export/download', {
      method: 'POST',
      body: JSON.stringify(buildExportPayload(overrideFormat)),
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    message.success(`已开始下载 ${filename}`)
  } catch (err) {
    message.error(String(err))
  } finally {
    downloading.value = false
  }
}

function previewTrack(m: MatchedItem | NoCopyrightItem | NotFoundItem) {
  void player.playTrack({
    id: m.track_id,
    path: m.path,
    rel_path: m.rel_path,
    library_root: '',
    file_size: 0,
    mtime_ns: 0,
    format: '',
    duration_ms: 0,
    bitrate_kbps: 0,
    sample_rate_hz: 0,
    bit_depth: 0,
    channels: 2,
    lossless: false,
    title: m.title,
    artist: m.artist,
    album: '',
    album_artist: '',
    date: '',
    year: '',
    track_number: '',
    track_total: '',
    disc_number: '',
    disc_total: '',
    genre: '',
    comment: '',
    isrc: '',
    musicbrainz_recording_id: '',
    has_cover: false,
    has_embedded_lyrics: false,
    has_sidecar_lrc: false,
    scrape_status: 'pending',
    updated_at: 0,
  } as Track)
}

watch(
  [scope, () => library.checkedIds.length],
  () => {
    void loadScopePreview()
  },
)

function saveNetEasePrefs() {
  try {
    const payload: NetEasePrefs = {
      qualityFilter: qualityFilter.value,
      minScore: minScore.value,
      forceRefresh: forceRefresh.value,
      exportFormat: exportFormat.value,
      useNeteaseNames: useNeteaseNames.value,
      dedupByNeteaseId: dedupByNeteaseId.value,
      excludePaidAlbum: excludePaidAlbum.value,
      onlyUpgrade: onlyUpgrade.value,
      minNeteaseQuality: minNeteaseQuality.value,
      chunkSize: chunkSize.value,
    }
    localStorage.setItem(NE_PREFS_KEY, JSON.stringify(payload))
  } catch {
    // ignore storage quota / privacy mode errors
  }
}

watch(
  [
    qualityFilter,
    minScore,
    forceRefresh,
    exportFormat,
    useNeteaseNames,
    dedupByNeteaseId,
    excludePaidAlbum,
    onlyUpgrade,
    minNeteaseQuality,
    chunkSize,
  ],
  saveNetEasePrefs,
)

watch(
  [
    exportFormat,
    useNeteaseNames,
    dedupByNeteaseId,
    excludePaidAlbum,
    onlyUpgrade,
    minNeteaseQuality,
    chunkSize,
    selectedMatchedIds,
  ],
  () => {
    scheduleExportPreview()
  },
  { deep: true },
)

const prevTaskStatus = ref<Map<string, string>>(new Map())
watch(
  () => tasks.items.map((t) => ({ id: t.id, type: t.type, status: t.status })),
  (list) => {
    for (const t of list) {
      if (t.type !== 'netease_playlist_scan') continue
      const prev = prevTaskStatus.value.get(t.id)
      if (
        (prev === 'queued' || prev === 'running') &&
        (t.status === 'succeeded' || t.status === 'cancelled' || t.status === 'failed')
      ) {
        if (t.status === 'succeeded') {
          message.success('网易云曲库匹配完成，已刷新结果')
        } else if (t.status === 'cancelled') {
          message.info('任务已取消，已加载部分匹配结果')
        }
        void loadReport()
      }
      prevTaskStatus.value.set(t.id, t.status)
    }
  },
  { deep: true },
)

onMounted(async () => {
  if (String(route.query.scope || '') === 'selected' && library.checkedIds.length > 0) {
    scope.value = 'selected'
  }
  await Promise.all([loadScopePreview(), loadReport(), tasks.load()])
})

onUnmounted(() => {
  if (previewTimer) clearTimeout(previewTimer)
})
</script>

<template>
  <div class="space-y-4">
    <!-- Card 1: Scan Configuration -->
    <div class="tf-surface p-4 space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 class="font-semibold text-sm flex items-center gap-1.5">
            <ListMusic class="w-4 h-4 tf-accent-text" />
            导出网易云下载歌单
          </h3>
          <p class="text-[11px] opacity-65 mt-0.5">
            检测曲库中网易云有版权且可下载的歌曲，导出为网易云「导入外部歌单 → 文字导入」格式（<code>1. 歌名 歌手</code>）。
          </p>
        </div>
        <div class="flex gap-2">
          <n-button
            v-if="report && report.generated_at && !activeTask"
            size="small"
            quaternary
            type="error"
            :loading="clearingReport"
            @click="clearReport"
          >
            <template #icon><Trash2 class="w-3.5 h-3.5" /></template>
            清空结果
          </n-button>
          <n-button size="small" :loading="reportLoading" @click="loadReport">
            <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
            刷新结果
          </n-button>
          <n-button
            size="small"
            type="primary"
            :loading="scanSubmitting"
            :disabled="Boolean(activeTask) || targetCount === 0"
            @click="startScan"
          >
            <template #icon><Search class="w-3.5 h-3.5" /></template>
            开始匹配网易云曲库（{{ targetCount }} 首）
          </n-button>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-4 text-xs">
        <div class="flex items-center gap-2">
          <span class="opacity-70">扫描范围：</span>
          <n-radio-group v-model:value="scope" size="small">
            <n-radio-button value="all">全部曲库</n-radio-button>
            <n-radio-button value="selected">工作台已勾选 ({{ library.checkedIds.length }})</n-radio-button>
          </n-radio-group>
        </div>

        <div class="flex items-center gap-2">
          <span class="opacity-70">本地音质筛选：</span>
          <n-radio-group v-model:value="qualityFilter" size="small">
            <n-radio-button value="all">全部 ({{ scopeCounts.all }})</n-radio-button>
            <n-radio-button value="non_lossless">仅非无损 ({{ scopeCounts.non_lossless }})</n-radio-button>
            <n-radio-button value="below_320">&lt; 320k ({{ scopeCounts.below_320 }})</n-radio-button>
            <n-radio-button value="below_192">&lt; 192k ({{ scopeCounts.below_192 }})</n-radio-button>
          </n-radio-group>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-x-6 gap-y-2 text-xs pt-2 border-t border-slate-500/20">
        <div class="flex items-center gap-2">
          <span class="opacity-70">最低匹配置信度：</span>
          <n-input-number v-model:value="minScore" size="tiny" :min="50" :max="98" :step="1" class="w-24" />
        </div>
        <n-checkbox v-model:checked="forceRefresh" size="small">忽略缓存重新查询</n-checkbox>
        <span class="opacity-55">
          速率 {{ neteaseQps }} req/s
          <template v-if="targetCount > 0">
            · 首次全量预计约 {{ Math.max(1, Math.ceil(targetCount / Math.max(0.1, neteaseQps))) }} 秒
          </template>
          <template v-if="neteaseHasCookie"> · 已配置 Cookie</template>
        </span>
      </div>

      <!-- Active task progress -->
      <div
        v-if="activeTask"
        class="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 space-y-2 text-xs"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2 min-w-0">
            <n-tag size="tiny" round type="info">{{ activeTask.status }}</n-tag>
            <span class="truncate">{{ activeTask.message }}</span>
          </div>
          <n-button size="tiny" quaternary type="error" @click="cancelActiveTask">
            <template #icon><XCircle class="w-3.5 h-3.5" /></template>
            取消
          </n-button>
        </div>
        <n-progress
          type="line"
          :percentage="pct(activeTask.progress_current, activeTask.progress_total)"
          status="info"
          :processing="activeTask.status === 'running'"
        />
      </div>
    </div>

    <!-- Card 2: Export & Preview -->
    <div
      v-if="report && report.matched && report.matched.length > 0"
      class="tf-surface p-4 space-y-3"
    >
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div class="flex flex-wrap items-center gap-2">
          <span>已扫描 <b>{{ report.scanned_tracks }}</b> 首</span>
          <span class="opacity-40">·</span>
          <span class="text-emerald-500 font-medium">可下载 <b>{{ report.matched_count }}</b></span>
          <span class="opacity-40">·</span>
          <span class="text-sky-500">可升级音质 <b>{{ report.upgradeable_count }}</b></span>
          <span class="opacity-40">·</span>
          <span class="text-amber-500">无版权 <b>{{ report.no_copyright_count }}</b></span>
          <span class="opacity-40">·</span>
          <span class="opacity-70">未匹配 <b>{{ report.not_found_count }}</b></span>
          <n-tag v-if="report.partial" size="tiny" type="warning" round>部分结果（已取消）</n-tag>
        </div>
        <span class="opacity-50">{{ fmtTime(report.generated_at) }}</span>
      </div>

      <!-- Live filters (no rescan needed) -->
      <div class="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs pt-2 border-t border-slate-500/20">
        <n-checkbox v-model:checked="onlyUpgrade" size="small">仅导出可提升音质</n-checkbox>
        <n-checkbox v-model:checked="excludePaidAlbum" size="small">排除需购数字专辑</n-checkbox>
        <n-checkbox v-model:checked="dedupByNeteaseId" size="small">按网易云 ID 去重</n-checkbox>
        <div class="flex items-center gap-1.5">
          <span class="opacity-70 whitespace-nowrap shrink-0">网易云最低音质：</span>
          <n-select v-model:value="minNeteaseQuality" size="tiny" class="w-32" :options="minQualityOptions" />
        </div>
      </div>

      <!-- Export format bar -->
      <div class="flex flex-wrap items-center gap-3 text-xs">
        <div class="flex items-center gap-1.5">
          <span class="opacity-70 whitespace-nowrap shrink-0">导出格式：</span>
          <n-select v-model:value="exportFormat" size="small" class="w-72" :options="formatOptions" />
        </div>
        <div v-if="exportFormat !== 'csv' && exportFormat !== 'netease_links'" class="flex items-center gap-1.5">
          <span class="opacity-70 whitespace-nowrap shrink-0">名称来源：</span>
          <n-select v-model:value="useNeteaseNames" size="small" class="w-48" :options="nameSourceOptions" />
        </div>
        <div v-if="exportFormat !== 'csv'" class="flex items-center gap-1.5">
          <span class="opacity-70 whitespace-nowrap shrink-0">分批导出：</span>
          <n-select v-model:value="chunkSize" size="small" class="w-32" :options="chunkSizeOptions" />
        </div>
      </div>

      <!-- Action buttons -->
      <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-500/20">
        <div class="text-xs opacity-70">
          当前导出 <b>{{ exportPreview?.count ?? 0 }}</b> 首
          <span v-if="(exportPreview?.duplicate_removed ?? 0) > 0">
            （已去重 {{ exportPreview?.duplicate_removed }} 首重复版本）
          </span>
        </div>
        <div class="flex flex-wrap gap-2">
          <n-button
            size="small"
            type="primary"
            :disabled="!exportPreview || exportPreview.count === 0"
            @click="copyFullText"
          >
            <template #icon><Copy class="w-3.5 h-3.5" /></template>
            一键复制歌单 ({{ exportPreview?.count ?? 0 }} 首)
          </n-button>
          <n-button
            size="small"
            :loading="downloading"
            :disabled="!exportPreview || exportPreview.count === 0"
            @click="downloadExport()"
          >
            <template #icon><Download class="w-3.5 h-3.5" /></template>
            下载 {{ exportFormat === 'csv' ? '.csv' : '.txt' }} 歌单
          </n-button>
          <n-button
            v-if="exportFormat !== 'csv'"
            size="small"
            quaternary
            :loading="downloading"
            :disabled="!exportPreview || exportPreview.count === 0"
            @click="downloadExport('csv')"
          >
            下载对照表 .csv
          </n-button>
        </div>
      </div>

      <!-- Batch chunk copy strip -->
      <div
        v-if="exportPreview && exportPreview.chunks.length > 1"
        class="flex flex-wrap items-center gap-2 text-xs pt-1"
      >
        <span class="opacity-65">分批复制（每批编号从 1. 开始，避免单次粘贴过长）：</span>
        <n-button
          v-for="ch in exportPreview.chunks"
          :key="ch.index"
          size="tiny"
          :type="copiedChunks.has(ch.index) ? 'success' : 'default'"
          secondary
          @click="copyChunk(ch)"
        >
          <template #icon>
            <CheckCircle2 v-if="copiedChunks.has(ch.index)" class="w-3 h-3" />
            <Copy v-else class="w-3 h-3" />
          </template>
          第 {{ ch.index }} 批 ({{ ch.start }}-{{ ch.end }})
        </n-button>
      </div>

      <!-- Text preview -->
      <div class="relative">
        <pre
          class="max-h-56 overflow-y-auto miufy-scrollbar rounded-xl border p-3 text-xs font-mono whitespace-pre-wrap break-all leading-relaxed tf-well"
        >{{ previewDisplayText }}</pre>
      </div>
    </div>

    <!-- Card 3: Detail Lists (collapsed by default + paginated + lightweight badges) -->
    <div
      v-if="report && report.generated_at"
      class="tf-surface p-4 space-y-3"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          class="flex items-center gap-2 text-xs font-medium hover:text-emerald-500 transition-colors cursor-pointer"
          @click="showDetails = !showDetails"
        >
          <ChevronDown v-if="showDetails" class="w-4 h-4 shrink-0" />
          <ChevronRight v-else class="w-4 h-4 shrink-0" />
          <span>
            匹配明细：可下载 <b>{{ report.matched_count }}</b> · 无版权 <b>{{ report.no_copyright_count }}</b> · 未匹配 <b>{{ report.not_found_count }}</b>
          </span>
        </button>
        <n-button size="tiny" quaternary @click="showDetails = !showDetails">
          {{ showDetails ? '收起明细' : '展开明细' }}
        </n-button>
      </div>

      <template v-if="showDetails">
        <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-500/20">
          <div class="inline-flex items-center gap-1 p-1 rounded-lg tf-seg-track text-xs">
            <button
              type="button"
              class="px-2.5 py-1 rounded-md transition-colors whitespace-nowrap cursor-pointer tf-seg-btn"
              :class="detailTab === 'matched' ? 'tf-seg-btn-active' : ''"
              @click="detailTab = 'matched'"
            >
              网易云可下载 ({{ report.matched_count }})
            </button>
            <button
              type="button"
              class="px-2.5 py-1 rounded-md transition-colors whitespace-nowrap cursor-pointer tf-seg-btn"
              :class="detailTab === 'no_copyright' ? 'tf-seg-btn-active' : ''"
              @click="detailTab = 'no_copyright'"
            >
              无版权灰歌 ({{ report.no_copyright_count }})
            </button>
            <button
              type="button"
              class="px-2.5 py-1 rounded-md transition-colors whitespace-nowrap cursor-pointer tf-seg-btn"
              :class="detailTab === 'not_found' ? 'tf-seg-btn-active' : ''"
              @click="detailTab = 'not_found'"
            >
              未匹配 ({{ report.not_found_count }})
            </button>
          </div>

          <n-input
            v-model:value="detailSearch"
            size="small"
            clearable
            placeholder="搜索结果..."
            class="w-56"
          >
            <template #prefix><Search class="w-3.5 h-3.5 opacity-55" /></template>
          </n-input>
        </div>

        <!-- Matched list -->
        <div v-if="detailTab === 'matched'" class="space-y-2">
          <div class="flex items-center justify-between text-xs pb-1 border-b border-slate-500/20">
            <n-checkbox
              :checked="allFilteredMatchedSelected"
              :disabled="filteredMatched.length === 0"
              @update:checked="toggleAllFilteredMatched"
            >
              全选当前列表（导出已勾选 {{ selectedMatchedIds.length }} / {{ report.matched_count }}）
            </n-checkbox>
          </div>

          <div v-if="filteredMatched.length === 0" class="py-10 text-center text-xs opacity-55">
            暂无匹配记录。
          </div>

          <div v-else class="space-y-1.5">
            <div
              v-for="item in pagedMatched"
              :key="item.track_id"
              class="flex items-start gap-2 p-2.5 rounded-lg border text-xs"
              :class="item.can_upgrade ? 'border-emerald-500/30 bg-emerald-500/5' : 'border-slate-500/20'"
            >
              <input
                type="checkbox"
                class="mt-1 accent-emerald-500 shrink-0 cursor-pointer"
                :checked="selectedSet.has(item.track_id)"
                @change="(e) => toggleMatchedId(item.track_id, (e.target as HTMLInputElement).checked)"
              />
              <button
                type="button"
                class="w-5 h-5 rounded-full hover:bg-emerald-500/20 hover:text-emerald-500 flex items-center justify-center shrink-0 mt-0.5 cursor-pointer"
                title="试听本地文件"
                @click="previewTrack(item)"
              >
                <Play class="w-3 h-3" />
              </button>
              <div class="flex-1 min-w-0 space-y-1">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="font-medium">{{ item.title }}</span>
                  <span class="opacity-65">{{ item.artist || '未知歌手' }}</span>
                  <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-slate-500/15">{{ item.local_quality_label }}</span>
                  <span class="opacity-45">→</span>
                  <span class="font-medium text-emerald-600 dark:text-emerald-400">
                    {{ item.netease_title }}
                  </span>
                  <span class="opacity-70">{{ item.netease_artist }}</span>
                  <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-sky-500/15 text-sky-600 dark:text-sky-400">{{ item.netease_quality_label }}</span>
                  <span v-if="item.can_upgrade" class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-emerald-500/15 text-emerald-600 dark:text-emerald-400">可升级</span>
                  <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none" :class="feeBadgeClass(item.netease_fee_type)">
                    {{ feeLabel(item.netease_fee_type).text }}
                  </span>
                  <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-slate-500/10 opacity-80">{{ item.match_score }} 分</span>
                </div>
                <div class="flex items-center justify-between gap-2 opacity-60">
                  <span class="font-mono truncate">{{ item.rel_path }}</span>
                  <a
                    :href="item.netease_url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="inline-flex items-center gap-1 shrink-0 hover:text-emerald-500"
                  >
                    网易云
                    <ExternalLink class="w-3 h-3" />
                  </a>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- No copyright list -->
        <div v-else-if="detailTab === 'no_copyright'" class="space-y-1.5">
          <div v-if="filteredNoCopyright.length === 0" class="py-10 text-center text-xs opacity-55">
            没有检测到无版权灰歌。
          </div>
          <div
            v-for="item in pagedNoCopyright"
            :key="item.track_id"
            class="flex items-start gap-2 p-2.5 rounded-lg border border-amber-500/25 bg-amber-500/5 text-xs"
          >
            <button
              type="button"
              class="w-5 h-5 rounded-full hover:bg-amber-500/20 flex items-center justify-center shrink-0 mt-0.5 cursor-pointer"
              title="试听本地文件"
              @click="previewTrack(item)"
            >
              <Play class="w-3 h-3" />
            </button>
            <div class="flex-1 min-w-0 space-y-0.5">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="font-medium">{{ item.title }}</span>
                <span class="opacity-65">{{ item.artist || '未知歌手' }}</span>
                <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-slate-500/15">{{ item.local_quality_label }}</span>
                <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-amber-500/15 text-amber-600 dark:text-amber-400">网易云无版权</span>
                <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-slate-500/10 opacity-80">{{ item.match_score }} 分</span>
              </div>
              <div class="font-mono opacity-60 truncate">{{ item.rel_path }}</div>
            </div>
          </div>
        </div>

        <!-- Not found list -->
        <div v-else class="space-y-1.5">
          <div v-if="filteredNotFound.length === 0" class="py-10 text-center text-xs opacity-55">
            全部曲目均已成功匹配。
          </div>
          <div
            v-for="item in pagedNotFound"
            :key="item.track_id"
            class="flex items-start gap-2 p-2.5 rounded-lg border border-slate-500/20 text-xs"
          >
            <button
              type="button"
              class="w-5 h-5 rounded-full hover:bg-slate-500/20 flex items-center justify-center shrink-0 mt-0.5 cursor-pointer"
              title="试听本地文件"
              @click="previewTrack(item)"
            >
              <Play class="w-3 h-3" />
            </button>
            <div class="flex-1 min-w-0 space-y-0.5">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="font-medium">{{ item.title || item.rel_path }}</span>
                <span class="opacity-65">{{ item.artist || '未知歌手' }}</span>
                <span class="px-1.5 py-0.5 rounded-full text-[10px] leading-none bg-slate-500/15">{{ item.local_quality_label }}</span>
                <span class="text-rose-500/90">{{ notFoundReason(item) }}</span>
              </div>
              <div class="font-mono opacity-60 truncate">{{ item.rel_path }}</div>
            </div>
          </div>
        </div>

        <div v-if="activeDetailTotal > DETAIL_PAGE_SIZE" class="flex justify-end pt-2 border-t border-slate-500/20">
          <n-pagination
            v-model:page="detailPage"
            :item-count="activeDetailTotal"
            :page-size="DETAIL_PAGE_SIZE"
            size="small"
          />
        </div>
      </template>
    </div>

    <div
      v-else-if="!reportLoading && !activeTask"
      class="py-12 text-center text-xs opacity-55"
    >
      尚未生成网易云歌单匹配报告。选择范围和音质条件后点击上方「开始匹配网易云曲库」。
    </div>
  </div>
</template>
