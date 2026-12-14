<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import { Image as ImageIcon, RefreshCw, Trash2, XCircle, Sparkles } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useLibraryStore } from '@/stores/library'
import { useTasksStore } from '@/stores/tasks'
import { useThemeStore } from '@/stores/theme'
import type { TaskItem } from '@/types'

interface CoverIssueItem {
  track_id: string
  rel_path: string
  title: string
  artist: string
  album: string
  format_audio: string
  width: number
  height: number
  format: string
  mode: string
  size_bytes: number
  is_progressive: boolean
  reasons: string[]
  corrupted: boolean
  can_optimize: boolean
}

interface CoverReport {
  generated_at: number | null
  partial: boolean
  scope: 'all' | 'selected'
  max_side: number
  max_size_kb: number
  quality: number
  convert_non_jpeg: boolean
  scanned_tracks: number
  with_cover_count: number
  affected_count: number
  total_cover_bytes: number
  items: CoverIssueItem[]
  active_task?: TaskItem | null
}

const PREFS_KEY = 'miufy_cover_optimize_prefs'
const PAGE_SIZE = 50

interface CoverPrefs {
  maxSide?: number
  maxSizeKb?: number
  quality?: number
  convertNonJpeg?: boolean
  syncSidecar?: boolean
}

function loadPrefs(): CoverPrefs {
  try {
    const raw = localStorage.getItem(PREFS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as CoverPrefs) : {}
  } catch {
    return {}
  }
}

const library = useLibraryStore()
const tasks = useTasksStore()
const theme = useThemeStore()
const message = useMessage()
const dialog = useDialog()

const saved = loadPrefs()
const scope = ref<'all' | 'selected'>('all')
const maxSide = ref<number>(
  [800, 1000, 1200, 1600].includes(Number(saved.maxSide)) ? Number(saved.maxSide) : 1200,
)
const maxSizeKb = ref<number>(
  [300, 500, 800, 1024].includes(Number(saved.maxSizeKb)) ? Number(saved.maxSizeKb) : 500,
)
const quality = ref<number>(
  [82, 85, 88, 92].includes(Number(saved.quality)) ? Number(saved.quality) : 88,
)
const convertNonJpeg = ref<boolean>(
  typeof saved.convertNonJpeg === 'boolean' ? saved.convertNonJpeg : true,
)
const syncSidecar = ref<boolean>(
  typeof saved.syncSidecar === 'boolean' ? saved.syncSidecar : true,
)

const maxSideOptions = [
  { label: '800 px（最省空间）', value: 800 },
  { label: '1000 px（均衡）', value: 1000 },
  { label: '1200 px（推荐）', value: 1200 },
  { label: '1600 px（高清）', value: 1600 },
]
const maxSizeOptions = [
  { label: '300 KB', value: 300 },
  { label: '500 KB（推荐）', value: 500 },
  { label: '800 KB', value: 800 },
  { label: '1024 KB (1 MB)', value: 1024 },
]
const qualityOptions = [
  { label: '82（更小体积）', value: 82 },
  { label: '85', value: 85 },
  { label: '88（推荐）', value: 88 },
  { label: '92（高画质）', value: 92 },
]

const loading = ref(false)
const report = ref<CoverReport | null>(null)
const activeTaskFromReport = ref<TaskItem | null>(null)
const selectedIds = ref<string[]>([])
const selectedSet = computed(() => new Set(selectedIds.value))
const reasonFilter = ref<'all' | 'oversize_dim' | 'oversize_bytes' | 'non_standard'>('all')
const searchText = ref('')
const currentPage = ref(1)

const activeTask = computed<TaskItem | null>(() => {
  const fromStore = tasks.items.find(
    (t) =>
      (t.type === 'cover_scan' || t.type === 'cover_optimize') &&
      (t.status === 'queued' || t.status === 'running'),
  )
  if (fromStore) return fromStore
  const fr = activeTaskFromReport.value
  if (fr && (fr.status === 'queued' || fr.status === 'running')) return fr
  return null
})

function pct(cur: number, tot: number): number {
  if (!tot || tot <= 0) return 0
  return Math.min(100, Math.round((cur / tot) * 100))
}

function fmtSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

function fmtTime(ts: number | null | undefined): string {
  if (!ts) return ''
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function reasonBadge(reason: string): { label: string; cls: string } {
  switch (reason) {
    case 'oversize_dim':
      return { label: '分辨率超限', cls: 'bg-amber-500/15 text-amber-500 border-amber-500/30' }
    case 'oversize_bytes':
      return { label: '体积超限', cls: 'bg-orange-500/15 text-orange-500 border-orange-500/30' }
    case 'non_jpeg':
      return { label: '非 JPEG', cls: 'bg-sky-500/15 text-sky-500 border-sky-500/30' }
    case 'non_rgb_mode':
      return { label: '色彩模式', cls: 'bg-purple-500/15 text-purple-500 border-purple-500/30' }
    case 'progressive_jpeg':
      return { label: '渐进式 JPG', cls: 'bg-indigo-500/15 text-indigo-500 border-indigo-500/30' }
    case 'unreadable':
      return { label: '封面损坏', cls: 'bg-rose-500/15 text-rose-500 border-rose-500/30' }
    default:
      return { label: reason, cls: 'bg-slate-500/15 text-slate-400 border-slate-500/30' }
  }
}

const allItems = computed<CoverIssueItem[]>(() => report.value?.items || [])

const countDim = computed(() => allItems.value.filter((i) => i.reasons.includes('oversize_dim')).length)
const countBytes = computed(() => allItems.value.filter((i) => i.reasons.includes('oversize_bytes')).length)
const countNonStd = computed(() =>
  allItems.value.filter((i) =>
    i.reasons.some((r) => r === 'non_jpeg' || r === 'non_rgb_mode' || r === 'progressive_jpeg' || r === 'unreadable'),
  ).length,
)

const filteredItems = computed<CoverIssueItem[]>(() => {
  const kw = searchText.value.trim().toLowerCase()
  return allItems.value.filter((it) => {
    if (reasonFilter.value === 'oversize_dim' && !it.reasons.includes('oversize_dim')) return false
    if (reasonFilter.value === 'oversize_bytes' && !it.reasons.includes('oversize_bytes')) return false
    if (
      reasonFilter.value === 'non_standard' &&
      !it.reasons.some((r) => r === 'non_jpeg' || r === 'non_rgb_mode' || r === 'progressive_jpeg' || r === 'unreadable')
    ) {
      return false
    }
    if (!kw) return true
    return (
      (it.title || '').toLowerCase().includes(kw) ||
      (it.artist || '').toLowerCase().includes(kw) ||
      (it.album || '').toLowerCase().includes(kw) ||
      (it.rel_path || '').toLowerCase().includes(kw)
    )
  })
})

const totalPages = computed(() => Math.max(1, Math.ceil(filteredItems.value.length / PAGE_SIZE)))
const pagedItems = computed(() => {
  const start = (currentPage.value - 1) * PAGE_SIZE
  return filteredItems.value.slice(start, start + PAGE_SIZE)
})

const optimizableFilteredIds = computed(() =>
  filteredItems.value.filter((it) => it.can_optimize).map((it) => it.track_id),
)

watch([reasonFilter, searchText], () => {
  currentPage.value = 1
})

function toggleId(tid: string) {
  const idx = selectedIds.value.indexOf(tid)
  if (idx >= 0) selectedIds.value.splice(idx, 1)
  else selectedIds.value.push(tid)
}

function selectAllFiltered() {
  const next = new Set(selectedIds.value)
  for (const id of optimizableFilteredIds.value) next.add(id)
  selectedIds.value = Array.from(next)
}

function invertFiltered() {
  const next = new Set(selectedIds.value)
  for (const id of optimizableFilteredIds.value) {
    if (next.has(id)) next.delete(id)
    else next.add(id)
  }
  selectedIds.value = Array.from(next)
}

function clearSelection() {
  selectedIds.value = []
}

async function loadReport() {
  loading.value = true
  try {
    const rep = await apiRequest<CoverReport>('/covers/report')
    report.value = rep
    activeTaskFromReport.value = rep.active_task || null
    selectedIds.value = (rep.items || []).filter((i) => i.can_optimize).map((i) => i.track_id)
    currentPage.value = 1
  } catch (err) {
    message.error(String(err))
  } finally {
    loading.value = false
  }
}

async function clearReport() {
  try {
    await apiRequest('/covers/report', { method: 'DELETE' })
    report.value = null
    selectedIds.value = []
    message.success('已清空封面扫描结果')
  } catch (err) {
    message.error(String(err))
  }
}

async function startScan() {
  if (scope.value === 'selected' && library.checkedIds.length === 0) {
    message.warning('工作台当前未勾选任何曲目')
    return
  }
  try {
    await apiRequest('/covers/scan', {
      method: 'POST',
      body: JSON.stringify({
        scope: scope.value,
        track_ids: scope.value === 'selected' ? library.checkedIds : undefined,
        max_side: maxSide.value,
        max_size_kb: maxSizeKb.value,
        quality: quality.value,
        convert_non_jpeg: convertNonJpeg.value,
      }),
    })
    message.success('已提交内嵌封面扫描任务')
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  }
}

async function cancelActiveTask() {
  if (!activeTask.value) return
  try {
    await tasks.cancel(activeTask.value.id)
    message.info('已发送取消指令，稍后停止并保存已处理的进度')
  } catch (err) {
    message.error(String(err))
  }
}

function confirmOptimize() {
  if (selectedIds.value.length === 0) return
  const count = selectedIds.value.length
  const sidecarHint = syncSidecar.value
    ? '并同步更新同目录已有的 cover.jpg / album.jpg。'
    : '仅压缩音频文件内嵌封面，不修改同目录图片。'
  dialog.warning({
    title: '确认批量压缩内嵌封面？',
    content: `将选中的 ${count} 首曲目的内嵌封面优化为 ≤ ${maxSide.value}px、目标 ≤ ${maxSizeKb.value}KB 的 Baseline RGB JPEG（质量 ${quality.value}），${sidecarHint}优化前会自动保存原始封面快照，可在「历史」单条或整批一键回滚。`,
    positiveText: '开始压缩',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const res = await apiRequest<{ ok: boolean; task_id: string; total: number }>('/covers/optimize', {
          method: 'POST',
          body: JSON.stringify({
            track_ids: selectedIds.value,
            max_side: maxSide.value,
            max_size_kb: maxSizeKb.value,
            quality: quality.value,
            convert_non_jpeg: convertNonJpeg.value,
            sync_sidecar: syncSidecar.value,
          }),
        })
        message.success(`已提交后台封面压缩任务（共 ${res.total} 首）`)
        await tasks.load()
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

const prevStatus = ref<Map<string, string>>(new Map())
watch(
  () => tasks.items,
  (list) => {
    for (const t of list) {
      if (t.type !== 'cover_scan' && t.type !== 'cover_optimize') continue
      const prev = prevStatus.value.get(t.id)
      const isActive = t.status === 'queued' || t.status === 'running'
      const wasActive = prev === 'queued' || prev === 'running'
      if (wasActive && !isActive) {
        if (t.type === 'cover_scan') {
          const sum = (t.result_summary || {}) as { affected_count?: number; partial?: boolean }
          if (t.status === 'succeeded') {
            message.success(`封面扫描完成：发现 ${Number(sum.affected_count || 0)} 首待优化`)
          } else if (t.status === 'cancelled' || sum.partial) {
            message.info('封面扫描已取消，已保留部分结果')
          }
          void loadReport()
        } else {
          const sum = (t.result_summary || {}) as {
            optimized?: number
            saved_cover_bytes?: number
            saved_file_bytes?: number
            sidecars_updated?: number
            cancelled?: boolean
          }
          const opt = Number(sum.optimized || 0)
          const savedCov = Number(sum.saved_cover_bytes || 0)
          const savedFile = Number(sum.saved_file_bytes || 0)
          const sc = Number(sum.sidecars_updated || 0)
          const scMsg = sc > 0 ? `，同步更新 ${sc} 个侧车封面` : ''
          if (sum.cancelled || t.status === 'cancelled') {
            message.info(`封面压缩已取消：已完成 ${opt} 首（封面省 ${fmtSize(savedCov)} / 文件省 ${fmtSize(savedFile)}）${scMsg}`)
          } else if (t.status === 'succeeded') {
            message.success(`封面压缩完成：已优化 ${opt} 首（封面省 ${fmtSize(savedCov)} / 文件省 ${fmtSize(savedFile)}）${scMsg}，可在「历史」一键回滚`)
          }
          void Promise.all([loadReport(), library.refreshAll()])
        }
      }
      prevStatus.value.set(t.id, t.status)
    }
  },
  { deep: true },
)

watch([maxSide, maxSizeKb, quality, convertNonJpeg, syncSidecar], () => {
  try {
    const payload: CoverPrefs = {
      maxSide: maxSide.value,
      maxSizeKb: maxSizeKb.value,
      quality: quality.value,
      convertNonJpeg: convertNonJpeg.value,
      syncSidecar: syncSidecar.value,
    }
    localStorage.setItem(PREFS_KEY, JSON.stringify(payload))
  } catch {
    // ignore
  }
})

onMounted(() => {
  void loadReport()
})
</script>

<template>
  <div class="space-y-4">
    <!-- Config Card -->
    <div class="tf-surface p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="space-y-0.5">
          <div class="flex items-center gap-1.5 text-sm font-medium">
            <ImageIcon class="w-4 h-4 tf-accent-text" />
            <span>内嵌封面优化 / 批量压缩</span>
          </div>
          <div class="text-xs opacity-65">
            检出分辨率过大（如 5906×5906）、体积过大（如 3–5MB PNG）或非标准格式/渐进式 JPG 的内嵌封面，批量压成兼容性最佳的 Baseline RGB JPEG，保留快照支持一键回滚。
          </div>
        </div>
        <div class="flex items-center gap-2">
          <n-button size="small" :loading="loading" @click="loadReport">
            <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
            刷新结果
          </n-button>
          <n-button
            v-if="report?.generated_at"
            size="small"
            quaternary
            type="error"
            :disabled="Boolean(activeTask)"
            @click="clearReport"
          >
            <template #icon><Trash2 class="w-3.5 h-3.5" /></template>
            清空结果
          </n-button>
          <n-button size="small" type="primary" :disabled="Boolean(activeTask)" @click="startScan">
            <template #icon><Sparkles class="w-3.5 h-3.5" /></template>
            开始扫描内嵌封面
          </n-button>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-4 text-xs pt-2 border-t border-slate-500/20">
        <div class="flex items-center gap-1.5">
          <span class="opacity-65 whitespace-nowrap">扫描范围：</span>
          <n-button-group size="tiny">
            <n-button :type="scope === 'all' ? 'primary' : 'default'" @click="scope = 'all'">全部曲目</n-button>
            <n-button :type="scope === 'selected' ? 'primary' : 'default'" @click="scope = 'selected'">
              工作台已勾选 ({{ library.checkedIds.length }})
            </n-button>
          </n-button-group>
        </div>

        <div class="flex items-center gap-1.5">
          <span class="opacity-65 whitespace-nowrap">最大边长：</span>
          <n-select v-model:value="maxSide" size="tiny" class="w-40" :options="maxSideOptions" />
        </div>

        <div class="flex items-center gap-1.5">
          <span class="opacity-65 whitespace-nowrap">体积上限：</span>
          <n-select v-model:value="maxSizeKb" size="tiny" class="w-36" :options="maxSizeOptions" />
        </div>

        <div class="flex items-center gap-1.5">
          <span class="opacity-65 whitespace-nowrap">JPEG 质量：</span>
          <n-select v-model:value="quality" size="tiny" class="w-32" :options="qualityOptions" />
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-5 text-xs">
        <n-checkbox v-model:checked="convertNonJpeg" size="small">
          转换非标准格式（PNG / WebP / CMYK / 渐进式 JPG）
        </n-checkbox>
        <n-checkbox v-model:checked="syncSidecar" size="small">
          同步压缩同目录已有 cover.jpg / album.jpg
        </n-checkbox>
      </div>

      <div
        v-if="activeTask"
        class="rounded-lg border border-[var(--accent)]/35 bg-[var(--accent-soft)] p-3 space-y-2 text-xs"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2 min-w-0">
            <n-tag size="tiny" round type="info">{{ activeTask.type === 'cover_optimize' ? '后台压缩中' : '封面扫描中' }}</n-tag>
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

    <!-- Report Summary & Actions -->
    <div
      v-if="report?.generated_at"
      class="tf-surface p-4 space-y-3 text-xs"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="opacity-75">
          已扫描 <b>{{ report.scanned_tracks }}</b> 首 · 含内嵌封面 <b>{{ report.with_cover_count }}</b> 首 ·
          待优化 <b>{{ report.affected_count }}</b> 首 · 原始封面合计 <b>{{ fmtSize(report.total_cover_bytes) }}</b>
          <span v-if="report.partial" class="ml-1 text-amber-500">（部分扫描结果）</span>
        </div>
        <div class="opacity-50">{{ fmtTime(report.generated_at) }}</div>
      </div>

      <div v-if="allItems.length > 0" class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-500/20">
        <div class="inline-flex rounded-lg p-0.5 text-xs tf-seg-track">
          <button
            type="button"
            class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
            :class="reasonFilter === 'all' ? 'tf-seg-btn-active' : ''"
            @click="reasonFilter = 'all'"
          >
            全部 ({{ allItems.length }})
          </button>
          <button
            type="button"
            class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
            :class="reasonFilter === 'oversize_dim' ? 'tf-seg-btn-active' : ''"
            @click="reasonFilter = 'oversize_dim'"
          >
            分辨率超限 ({{ countDim }})
          </button>
          <button
            type="button"
            class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
            :class="reasonFilter === 'oversize_bytes' ? 'tf-seg-btn-active' : ''"
            @click="reasonFilter = 'oversize_bytes'"
          >
            体积超限 ({{ countBytes }})
          </button>
          <button
            type="button"
            class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
            :class="reasonFilter === 'non_standard' ? 'tf-seg-btn-active' : ''"
            @click="reasonFilter = 'non_standard'"
          >
            非标准格式 ({{ countNonStd }})
          </button>
        </div>

        <n-input
          v-model:value="searchText"
          size="small"
          clearable
          placeholder="筛选歌手 / 歌名 / 专辑 / 路径..."
          class="max-w-xs"
        />
      </div>

      <div v-if="allItems.length > 0" class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-500/20">
        <div class="flex items-center gap-1.5">
          <n-button size="tiny" quaternary @click="selectAllFiltered">全选当前列表</n-button>
          <n-button size="tiny" quaternary @click="invertFiltered">反选</n-button>
          <n-button v-if="selectedIds.length > 0" size="tiny" quaternary @click="clearSelection">清空勾选</n-button>
          <span class="opacity-60">已选 {{ selectedIds.length }} / {{ allItems.length }}</span>
        </div>

        <n-button
          size="small"
          type="primary"
          :disabled="selectedIds.length === 0 || Boolean(activeTask)"
          @click="confirmOptimize"
        >
          压缩选中封面（{{ selectedIds.length }} 首）
        </n-button>
      </div>
    </div>

    <!-- Empty / List -->
    <div v-if="!loading && (!report?.generated_at || allItems.length === 0)" class="py-12 text-center text-sm opacity-55">
      {{ report?.generated_at ? '当前阈值下没有需要优化的内嵌封面。' : '点击「开始扫描内嵌封面」检测曲库中分辨率过大或格式不兼容的封面。' }}
    </div>

    <div
      v-else-if="allItems.length > 0"
      class="tf-surface divide-y text-xs overflow-hidden"
      style="border-color: var(--line-soft)"
    >
      <div
        v-for="item in pagedItems"
        :key="item.track_id"
        class="flex items-start gap-2.5 px-3.5 py-2.5"
      >
        <n-checkbox
          class="mt-0.5"
          :disabled="!item.can_optimize"
          :checked="selectedSet.has(item.track_id)"
          @update:checked="() => toggleId(item.track_id)"
        />
        <div class="flex-1 min-w-0 space-y-0.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="font-medium">{{ item.artist }} - {{ item.title }}</span>
            <span v-if="item.album" class="opacity-55">· {{ item.album }}</span>
            <span class="px-1.5 py-0.5 rounded border text-[11px] tabular-nums bg-slate-500/10 border-slate-500/20">
              {{ item.width > 0 ? `${item.width}×${item.height}` : '未知尺寸' }}
            </span>
            <span class="px-1.5 py-0.5 rounded border text-[11px] tabular-nums bg-slate-500/10 border-slate-500/20">
              {{ fmtSize(item.size_bytes) }}
            </span>
            <span class="px-1.5 py-0.5 rounded border text-[11px] bg-slate-500/10 border-slate-500/20">
              {{ item.format }} · {{ item.mode }}
            </span>
            <span
              v-for="r in item.reasons"
              :key="r"
              class="px-1.5 py-0.5 rounded border text-[11px]"
              :class="reasonBadge(r).cls"
            >
              {{ reasonBadge(r).label }}
            </span>
          </div>
          <div class="font-mono opacity-55 truncate">{{ item.rel_path }}</div>
        </div>
      </div>

      <div v-if="totalPages > 1" class="flex justify-center py-3">
        <n-pagination v-model:page="currentPage" :page-count="totalPages" size="small" />
      </div>
    </div>
  </div>
</template>
