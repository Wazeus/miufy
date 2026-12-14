<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useDialog, useMessage } from 'naive-ui'
import { Eye, Play, FolderGit2, Fingerprint, RefreshCw, Scissors, Copy, Trash2, KeyRound, XCircle } from '@/components/icons'
import NetEasePlaylistPanel from '@/components/NetEasePlaylistPanel.vue'
import CoverOptimizePanel from '@/components/CoverOptimizePanel.vue'
import { apiRequest } from '@/api/client'
import { useLibraryStore } from '@/stores/library'
import { usePlayerStore } from '@/stores/player'
import { useTasksStore } from '@/stores/tasks'
import { useThemeStore } from '@/stores/theme'
import type { TaskItem, Track } from '@/types'

interface DiffItem {
  track_id: string
  rel_path: string
  changes: { field: string; before: string; after: string }[]
}

interface CaseConflict {
  group_id: string
  parent_dir: string
  rel_parent: string
  level: string
  variants: { name: string; path: string; track_count: number; total_size: number }[]
  recommended_target: string
}

interface CueSheetItem {
  cue_path: string
  encoding: string
  album: string
  album_artist: string
  genre: string
  date: string
  audio_file_ref: string
  audio_path: string | null
  audio_exists: boolean
  track_count: number
  tracks: { track_number: number; title: string; performer: string; start_sec: number }[]
}

interface DedupMember {
  track_id: string
  path: string
  rel_path: string
  title: string
  artist: string
  album: string
  format: string
  lossless: boolean
  bitrate_kbps: number
  sample_rate_hz: number
  bit_depth: number
  duration_ms: number
  file_size: number
  has_cover: boolean
  has_embedded_lyrics: boolean
  has_sidecar_lrc: boolean
  quality_score: number
  quality_label: string
  recommended_keep: boolean
}

interface DedupGroup {
  group_id: string
  match_reasons: string[]
  manual_review?: boolean
  reclaimable_bytes: number
  members: DedupMember[]
}

interface LibraryNcmItem {
  path: string
  rel_path: string
  file_size: number
  has_cover: boolean
  cover_size: number
  meta: {
    music_id: string
    title: string
    artist: string
    album: string
    hint_format: string
    duration_ms: number
    bitrate_kbps: number
  }
}

const route = useRoute()
const library = useLibraryStore()
const player = usePlayerStore()
const tasks = useTasksStore()
const theme = useThemeStore()
const message = useMessage()
const dialog = useDialog()

const TOOLBOX_PREFS_KEY = 'miufy_toolbox_prefs'
const VALID_TABS = ['opencc', 'regex', 'case', 'fingerprint', 'ffmpeg', 'netease_playlist', 'ncm', 'dedup', 'cover_optimize']
const VALID_FIELDS = new Set(['title', 'artist', 'album', 'album_artist', 'genre', 'comment', 'lyrics'])
const VALID_DEDUP_MODES = new Set(['hash', 'metadata', 'fingerprint', 'variants'])

interface ToolboxPrefs {
  activeTab?: string
  openccMode?: string
  openccFields?: string[]
  openccSkipJapanese?: boolean
  selectedPresets?: string[]
  customPattern?: string
  customReplacement?: string
  regexFields?: string[]
  fpAutoApply?: boolean
  fpEnrichCn?: boolean
  cueTargetFormat?: string
  cueTrashSource?: boolean
  transcodeTarget?: string
  transcodeTrashSource?: boolean
  dedupModes?: string[]
  dedupExtractFp?: boolean
  dedupInheritMetadata?: boolean
  dedupInheritMode?: 'fill_missing' | 'prefer_discarded'
  ncmAutoMp3?: boolean
  ncmTrashSource?: boolean
  ncmOrganize?: boolean
}

function loadToolboxPrefs(): ToolboxPrefs {
  try {
    const raw = localStorage.getItem(TOOLBOX_PREFS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as ToolboxPrefs) : {}
  } catch {
    return {}
  }
}

function filterStringArray(val: unknown, fallback: string[], allow?: Set<string>): string[] {
  if (!Array.isArray(val)) return fallback
  const out = val.filter((v): v is string => typeof v === 'string' && (!allow || allow.has(v)))
  return out
}

const savedPrefs = loadToolboxPrefs()

const activeTab = ref(
  savedPrefs.activeTab && VALID_TABS.includes(savedPrefs.activeTab) ? savedPrefs.activeTab : 'opencc',
)

// OpenCC
const openccModes = ref<{ id: string; name: string }[]>([
  { id: 't2s', name: '繁体转简体' },
  { id: 's2t', name: '简体转繁体' },
])
const openccMode = ref(typeof savedPrefs.openccMode === 'string' && savedPrefs.openccMode ? savedPrefs.openccMode : 't2s')
const openccFields = ref<string[]>(
  filterStringArray(savedPrefs.openccFields, ['title', 'artist', 'album', 'album_artist'], VALID_FIELDS),
)
const openccScope = ref<'all' | 'selected'>('all')
const openccSkipJapanese = ref(
  typeof savedPrefs.openccSkipJapanese === 'boolean' ? savedPrefs.openccSkipJapanese : true,
)
const openccDiff = ref<DiffItem[]>([])
const openccSelectedIds = ref<string[]>([])
const openccLoading = ref(false)
const openccSelectedSet = computed(() => new Set(openccSelectedIds.value))
const allOpenccSelected = computed(
  () => openccDiff.value.length > 0 && openccSelectedIds.value.length === openccDiff.value.length,
)
const someOpenccSelected = computed(
  () => openccSelectedIds.value.length > 0 && !allOpenccSelected.value,
)

// Regex
const regexPresets = ref<{ id: string; name: string; description: string }[]>([])
const selectedPresets = ref<string[]>(
  filterStringArray(savedPrefs.selectedPresets, ['strip_site_ads', 'normalize_whitespace']),
)
const customPattern = ref(typeof savedPrefs.customPattern === 'string' ? savedPrefs.customPattern : '')
const customReplacement = ref(typeof savedPrefs.customReplacement === 'string' ? savedPrefs.customReplacement : '')
const regexFields = ref<string[]>(
  filterStringArray(savedPrefs.regexFields, ['title', 'artist', 'album', 'album_artist'], VALID_FIELDS),
)
const regexScope = ref<'all' | 'selected'>('all')
const regexDiff = ref<DiffItem[]>([])
const regexSelectedIds = ref<string[]>([])
const regexLoading = ref(false)
const regexSelectedSet = computed(() => new Set(regexSelectedIds.value))
const allRegexSelected = computed(
  () => regexDiff.value.length > 0 && regexSelectedIds.value.length === regexDiff.value.length,
)
const someRegexSelected = computed(
  () => regexSelectedIds.value.length > 0 && !allRegexSelected.value,
)

// Case conflicts
const conflicts = ref<CaseConflict[]>([])
const conflictLoading = ref(false)
const chosenTarget = ref<Record<string, string>>({})

// Fingerprint
const fpStatus = ref<{ fpcalc_available: boolean; has_api_key: boolean }>({
  fpcalc_available: false,
  has_api_key: false,
})
const fpAutoApply = ref(typeof savedPrefs.fpAutoApply === 'boolean' ? savedPrefs.fpAutoApply : false)
const fpEnrichCn = ref(typeof savedPrefs.fpEnrichCn === 'boolean' ? savedPrefs.fpEnrichCn : true)

// FFmpeg CUE & Transcode
const cues = ref<CueSheetItem[]>([])
const cuesLoading = ref(false)
const cueTargetFormat = ref(
  typeof savedPrefs.cueTargetFormat === 'string' && savedPrefs.cueTargetFormat ? savedPrefs.cueTargetFormat : 'flac',
)
const cueTrashSource = ref(typeof savedPrefs.cueTrashSource === 'boolean' ? savedPrefs.cueTrashSource : true)
const transcodeProfiles = ref<{ id: string; name: string; ext: string }[]>([
  { id: 'flac', name: 'FLAC 无损', ext: '.flac' },
  { id: 'mp3_320', name: 'MP3 320 kbps', ext: '.mp3' },
  { id: 'm4a_aac', name: 'M4A (AAC 256 kbps)', ext: '.m4a' },
  { id: 'opus_192', name: 'Opus 192 kbps', ext: '.opus' },
])
const transcodeTarget = ref(
  typeof savedPrefs.transcodeTarget === 'string' && savedPrefs.transcodeTarget ? savedPrefs.transcodeTarget : 'flac',
)
const transcodeTrashSource = ref(
  typeof savedPrefs.transcodeTrashSource === 'boolean' ? savedPrefs.transcodeTrashSource : true,
)

// Dedup
const savedDedupModes = filterStringArray(savedPrefs.dedupModes, ['hash', 'metadata'], VALID_DEDUP_MODES)
const dedupModes = ref<string[]>(savedDedupModes.length > 0 ? savedDedupModes : ['hash', 'metadata'])
const dedupExtractFp = ref(typeof savedPrefs.dedupExtractFp === 'boolean' ? savedPrefs.dedupExtractFp : false)
const dedupGroups = ref<DedupGroup[]>([])
const dedupReclaimBytes = ref(0)
const dedupScannedTracks = ref(0)
const dedupLoading = ref(false)
const dedupSelectedIds = ref<string[]>([])
const dedupSelectedSet = computed(() => new Set(dedupSelectedIds.value))
const dedupFilter = ref<'all' | 'exact' | 'variants'>('all')
const dedupSearch = ref('')
const dedupExactCount = computed(() => dedupGroups.value.filter((g) => !g.manual_review).length)
const dedupVariantCount = computed(() => dedupGroups.value.filter((g) => Boolean(g.manual_review)).length)
const filteredDedupGroups = computed(() => {
  const kw = dedupSearch.value.trim().toLowerCase()
  return dedupGroups.value.filter((g) => {
    if (dedupFilter.value === 'exact' && g.manual_review) return false
    if (dedupFilter.value === 'variants' && !g.manual_review) return false
    if (!kw) return true
    return g.members.some(
      (m) =>
        (m.title || '').toLowerCase().includes(kw) ||
        (m.artist || '').toLowerCase().includes(kw) ||
        (m.album || '').toLowerCase().includes(kw) ||
        (m.rel_path || '').toLowerCase().includes(kw),
    )
  })
})
const dedupActiveTaskFromReport = ref<TaskItem | null>(null)
const dedupInheritMetadata = ref(
  typeof savedPrefs.dedupInheritMetadata === 'boolean' ? savedPrefs.dedupInheritMetadata : true,
)
const dedupInheritMode = ref<'fill_missing' | 'prefer_discarded'>(
  savedPrefs.dedupInheritMode === 'prefer_discarded' ? 'prefer_discarded' : 'fill_missing',
)
const dedupInheritModeOptions = [
  { label: '补全缺失字段（推荐）', value: 'fill_missing' },
  { label: '以淘汰副本完整标签为准', value: 'prefer_discarded' },
]

const activeDedupTask = computed<TaskItem | null>(() => {
  const fromStore = tasks.items.find(
    (t) =>
      (t.type === 'dedup' || t.type === 'dedup_quarantine') &&
      (t.status === 'queued' || t.status === 'running'),
  )
  if (fromStore) return fromStore
  const fromReport = dedupActiveTaskFromReport.value
  if (fromReport && (fromReport.status === 'queued' || fromReport.status === 'running')) {
    return fromReport
  }
  return null
})

function dedupPct(cur: number, tot: number): number {
  if (!tot || tot <= 0) return 0
  return Math.min(100, Math.round((cur / tot) * 100))
}

async function cancelActiveDedupTask() {
  if (!activeDedupTask.value) return
  try {
    await tasks.cancel(activeDedupTask.value.id)
    message.info('已发送取消指令，稍后停止并保存已处理的进度')
  } catch (err) {
    message.error(String(err))
  }
}

// NCM Decrypt
const ncmItems = ref<LibraryNcmItem[]>([])
const ncmLoading = ref(false)
const ncmSelectedPaths = ref<string[]>([])
const ncmAutoMp3 = ref(typeof savedPrefs.ncmAutoMp3 === 'boolean' ? savedPrefs.ncmAutoMp3 : false)
const ncmTrashSource = ref(typeof savedPrefs.ncmTrashSource === 'boolean' ? savedPrefs.ncmTrashSource : true)
const ncmOrganize = ref(typeof savedPrefs.ncmOrganize === 'boolean' ? savedPrefs.ncmOrganize : false)
const ncmFfmpegAvailable = ref(true)
const ncmDecrypting = ref(false)
const allNcmSelected = computed(
  () => ncmItems.value.length > 0 && ncmSelectedPaths.value.length === ncmItems.value.length,
)

const fieldOptions = [
  { label: '标题', value: 'title' },
  { label: '艺术家', value: 'artist' },
  { label: '专辑', value: 'album' },
  { label: '专辑艺术家', value: 'album_artist' },
  { label: '流派', value: 'genre' },
  { label: '备注', value: 'comment' },
  { label: '歌词', value: 'lyrics' },
]

function fieldLabel(fld: string): string {
  return fieldOptions.find((f) => f.value === fld)?.label || fld
}

function toggleAllOpencc(checked: boolean) {
  openccSelectedIds.value = checked ? openccDiff.value.map((i) => i.track_id) : []
}

function toggleOpenccId(trackId: string, checked: boolean) {
  if (checked) {
    if (!openccSelectedSet.value.has(trackId)) openccSelectedIds.value.push(trackId)
  } else {
    openccSelectedIds.value = openccSelectedIds.value.filter((id) => id !== trackId)
  }
}

function invertOpenccSelection() {
  const cur = openccSelectedSet.value
  openccSelectedIds.value = openccDiff.value
    .map((i) => i.track_id)
    .filter((id) => !cur.has(id))
}

function toggleAllRegex(checked: boolean) {
  regexSelectedIds.value = checked ? regexDiff.value.map((i) => i.track_id) : []
}

function toggleRegexId(trackId: string, checked: boolean) {
  if (checked) {
    if (!regexSelectedSet.value.has(trackId)) regexSelectedIds.value.push(trackId)
  } else {
    regexSelectedIds.value = regexSelectedIds.value.filter((id) => id !== trackId)
  }
}

function invertRegexSelection() {
  const cur = regexSelectedSet.value
  regexSelectedIds.value = regexDiff.value
    .map((i) => i.track_id)
    .filter((id) => !cur.has(id))
}

function scopeTrackIds(scope: 'all' | 'selected'): string[] | null {
  if (scope === 'selected') {
    if (library.checkedIds.length === 0) {
      message.warning('当前没有在工作台勾选任何曲目，请先勾选或切换为「全部曲目」')
      return null
    }
    return library.checkedIds
  }
  return null
}

async function previewOpencc() {
  const ids = scopeTrackIds(openccScope.value)
  if (openccScope.value === 'selected' && !ids) return
  openccLoading.value = true
  try {
    const res = await apiRequest<{ items: DiffItem[]; total_affected: number }>('/clean/opencc/preview', {
      method: 'POST',
      body: JSON.stringify({
        track_ids: ids,
        mode: openccMode.value,
        fields: openccFields.value,
        skip_japanese: openccSkipJapanese.value,
      }),
    })
    openccDiff.value = res.items
    openccSelectedIds.value = res.items.map((i) => i.track_id)
    if (res.items.length === 0) message.info('没有检测到需要转换的字段')
  } catch (err) {
    message.error(String(err))
  } finally {
    openccLoading.value = false
  }
}

async function executeOpencc() {
  if (openccSelectedIds.value.length === 0) {
    message.warning('请至少勾选一首需要转换的曲目')
    return
  }
  try {
    await apiRequest('/clean/opencc/execute', {
      method: 'POST',
      body: JSON.stringify({
        track_ids: openccSelectedIds.value,
        mode: openccMode.value,
        fields: openccFields.value,
        skip_japanese: openccSkipJapanese.value,
      }),
    })
    message.success(`已提交 ${openccSelectedIds.value.length} 首繁简转换任务（执行后可在「历史」一键回滚）`)
    openccDiff.value = []
    openccSelectedIds.value = []
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  }
}

async function previewRegex() {
  const ids = scopeTrackIds(regexScope.value)
  if (regexScope.value === 'selected' && !ids) return
  regexLoading.value = true
  try {
    const res = await apiRequest<{ items: DiffItem[]; total_affected: number }>('/clean/regex/preview', {
      method: 'POST',
      body: JSON.stringify({
        track_ids: ids,
        preset_ids: selectedPresets.value,
        custom_pattern: customPattern.value,
        custom_replacement: customReplacement.value,
        fields: regexFields.value,
      }),
    })
    regexDiff.value = res.items
    regexSelectedIds.value = res.items.map((i) => i.track_id)
    if (res.items.length === 0) message.info('没有检测到需要清洗的字段')
  } catch (err) {
    message.error(String(err))
  } finally {
    regexLoading.value = false
  }
}

async function executeRegex() {
  if (regexSelectedIds.value.length === 0) {
    message.warning('请至少勾选一首需要清洗的曲目')
    return
  }
  try {
    await apiRequest('/clean/regex/execute', {
      method: 'POST',
      body: JSON.stringify({
        track_ids: regexSelectedIds.value,
        preset_ids: selectedPresets.value,
        custom_pattern: customPattern.value,
        custom_replacement: customReplacement.value,
        fields: regexFields.value,
      }),
    })
    message.success(`已提交 ${regexSelectedIds.value.length} 首正则清洗任务（执行后可在「历史」一键回滚）`)
    regexDiff.value = []
    regexSelectedIds.value = []
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  }
}

async function scanCaseConflicts() {
  conflictLoading.value = true
  try {
    const res = await apiRequest<{ items: CaseConflict[]; total: number }>('/clean/case-conflicts')
    conflicts.value = res.items
    for (const c of res.items) {
      if (!chosenTarget.value[c.group_id]) {
        chosenTarget.value[c.group_id] = c.recommended_target
      }
    }
    if (res.items.length === 0) message.success('未发现大小写同名冲突目录')
  } catch (err) {
    message.error(String(err))
  } finally {
    conflictLoading.value = false
  }
}

function confirmMerge(c: CaseConflict) {
  const targetName = chosenTarget.value[c.group_id] || c.recommended_target
  const sourceNames = c.variants.map((v) => v.name).filter((n) => n !== targetName)
  dialog.warning({
    title: '确认安全归并目录？',
    content: `将 ${sourceNames.join(', ')} 合并至 ${targetName}。同名冲突音频会自动移入 /data/trash 隔离区，不会直接删除。`,
    positiveText: '确认归并',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const res = await apiRequest<{ moved_files: number; trashed_conflicts: number; sidecars_merged: number }>(
          '/clean/case-merge',
          {
            method: 'POST',
            body: JSON.stringify({
              parent_dir: c.parent_dir,
              source_names: sourceNames,
              target_name: targetName,
            }),
          },
        )
        message.success(
          `归并完成：移动 ${res.moved_files} 首，合并附属文件 ${res.sidecars_merged} 个，冲突隔离 ${res.trashed_conflicts} 首`,
        )
        await Promise.all([scanCaseConflicts(), library.refreshAll()])
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

async function runBatchFingerprint() {
  if (library.checkedIds.length === 0) {
    message.warning('请先在「曲库工作台」勾选需要识别声纹的曲目')
    return
  }
  try {
    await apiRequest('/fingerprint/batch', {
      method: 'POST',
      body: JSON.stringify({
        track_ids: library.checkedIds,
        enrich_cn: fpEnrichCn.value,
        auto_apply: fpAutoApply.value,
      }),
    })
    message.success(`已提交 ${library.checkedIds.length} 首音频指纹识别任务`)
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  }
}

function fmtSize(bytes: number) {
  if (!bytes) return '0 B'
  const mb = bytes / (1024 * 1024)
  return mb >= 1 ? `${mb.toFixed(2)} MB` : `${(bytes / 1024).toFixed(1)} KB`
}

async function scanCues() {
  cuesLoading.value = true
  try {
    const res = await apiRequest<{ items: CueSheetItem[] }>('/ffmpeg/cues')
    cues.value = res.items
    if (res.items.length === 0) message.info('未扫描到整轨 .cue 文件')
  } catch (err) {
    message.error(String(err))
  } finally {
    cuesLoading.value = false
  }
}

function splitCue(cue: CueSheetItem) {
  dialog.warning({
    title: '确认开始 CUE 无损分轨？',
    content: `将 ${cue.cue_path} 按 ${cue.track_count} 首曲目切割为 ${cueTargetFormat.value}。${cueTrashSource.value ? '完成后源整轨和 .cue 将移入 /data/trash 隔离区。' : ''}`,
    positiveText: '开始分轨',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiRequest('/ffmpeg/cue-split', {
          method: 'POST',
          body: JSON.stringify({
            cue_path: cue.cue_path,
            target_format: cueTargetFormat.value,
            trash_source: cueTrashSource.value,
          }),
        })
        message.success('已提交 CUE 分轨任务，请在任务中心查看进度')
        await tasks.load()
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

async function runBatchTranscode() {
  if (library.checkedIds.length === 0) {
    message.warning('请先在「曲库工作台」勾选需要转码的曲目')
    return
  }
  try {
    await apiRequest('/ffmpeg/transcode', {
      method: 'POST',
      body: JSON.stringify({
        track_ids: library.checkedIds,
        target_format: transcodeTarget.value,
        trash_source: transcodeTrashSource.value,
      }),
    })
    message.success(`已提交 ${library.checkedIds.length} 首转码任务`)
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  }
}

async function loadDedupReport() {
  dedupLoading.value = true
  try {
    const rep = await apiRequest<{
      groups: DedupGroup[]
      total_reclaimable_bytes: number
      scanned_tracks: number
      active_task?: TaskItem | null
    }>('/dedup/groups')
    dedupGroups.value = rep.groups || []
    dedupReclaimBytes.value = rep.total_reclaimable_bytes || 0
    dedupScannedTracks.value = rep.scanned_tracks || 0
    dedupActiveTaskFromReport.value = rep.active_task || null
    const preselect: string[] = []
    for (const g of dedupGroups.value) {
      if (g.manual_review) continue
      for (const m of g.members) {
        if (!m.recommended_keep) preselect.push(m.track_id)
      }
    }
    dedupSelectedIds.value = preselect
    if (
      (dedupFilter.value === 'exact' && dedupExactCount.value === 0 && dedupVariantCount.value > 0) ||
      (dedupFilter.value === 'variants' && dedupVariantCount.value === 0 && dedupExactCount.value > 0)
    ) {
      dedupFilter.value = 'all'
    }
  } finally {
    dedupLoading.value = false
  }
}

async function startDedupScan() {
  if (dedupModes.value.length === 0) {
    message.warning('请至少选择一种去重检测维度')
    return
  }
  try {
    await apiRequest('/dedup/scan', {
      method: 'POST',
      body: JSON.stringify({ modes: dedupModes.value, extract_missing_fp: dedupExtractFp.value }),
    })
    message.success('已提交去重扫描任务，完成后点击「刷新结果」查看')
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  }
}

function toggleDedupId(tid: string) {
  const idx = dedupSelectedIds.value.indexOf(tid)
  if (idx >= 0) dedupSelectedIds.value.splice(idx, 1)
  else dedupSelectedIds.value.push(tid)
}

function dedupReasonLabel(reason: string): string {
  switch (reason) {
    case 'hash':
      return '文件哈希一致'
    case 'metadata':
      return '元数据+时长一致'
    case 'fingerprint':
      return '音频指纹一致'
    case 'variants':
      return '同歌手多版本'
    default:
      return reason
  }
}

function fmtDuration(ms: number): string {
  if (!ms || ms <= 0) return ''
  const totalSec = Math.round(ms / 1000)
  const m = Math.floor(totalSec / 60)
  const s = totalSec % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

function selectGroupNonBest(g: DedupGroup) {
  const next = new Set(dedupSelectedIds.value)
  for (const m of g.members) {
    if (!m.recommended_keep) next.add(m.track_id)
  }
  dedupSelectedIds.value = Array.from(next)
}

function clearGroupSelection(g: DedupGroup) {
  const drop = new Set(g.members.map((m) => m.track_id))
  dedupSelectedIds.value = dedupSelectedIds.value.filter((id) => !drop.has(id))
}

function groupHasSelected(g: DedupGroup): boolean {
  return g.members.some((m) => dedupSelectedSet.value.has(m.track_id))
}

function clearAllDedupSelection() {
  dedupSelectedIds.value = []
}

function confirmQuarantineDuplicates() {
  if (dedupSelectedIds.value.length === 0) return
  const inheritHint = dedupInheritMetadata.value
    ? dedupInheritMode.value === 'prefer_discarded'
      ? '隔离前会先以淘汰副本的完整标签/封面/歌词覆盖补全至保留版本（已留快照，可在「历史」一键回滚）。'
      : '隔离前会先将淘汰副本的标签/封面/歌词补全至保留版本的缺失字段（已留快照，可在「历史」一键回滚）。'
    : '本次不会将淘汰副本的元数据合并到保留版本。'
  dialog.warning({
    title: '确认隔离重复文件？',
    content: `将选中的 ${dedupSelectedIds.value.length} 个重复文件移入 /data/trash 隔离回收区（不会直接删除，可在「回收」中随时还原）。${inheritHint}`,
    positiveText: '移入隔离区',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const res = await apiRequest<{
          ok: boolean
          task_id: string
          total: number
        }>('/dedup/quarantine', {
          method: 'POST',
          body: JSON.stringify({
            track_ids: dedupSelectedIds.value,
            inherit_metadata: dedupInheritMetadata.value,
            inherit_mode: dedupInheritMode.value,
          }),
        })
        message.success(`已提交后台隔离任务（共 ${res.total} 首），可在下方查看实时进度`)
        await tasks.load()
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

function previewDedupMember(m: DedupMember) {
  void player.playTrack({
    id: m.track_id,
    path: m.path,
    rel_path: m.rel_path,
    library_root: '',
    file_size: m.file_size,
    mtime_ns: 0,
    format: m.format,
    duration_ms: m.duration_ms,
    bitrate_kbps: m.bitrate_kbps,
    sample_rate_hz: m.sample_rate_hz,
    bit_depth: m.bit_depth,
    channels: 2,
    lossless: m.lossless,
    title: m.title,
    artist: m.artist,
    album: m.album,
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
    has_cover: m.has_cover,
    has_embedded_lyrics: m.has_embedded_lyrics,
    has_sidecar_lrc: m.has_sidecar_lrc,
    scrape_status: 'pending',
    updated_at: 0,
  } as Track)
}

async function scanNcm() {
  ncmLoading.value = true
  try {
    const res = await apiRequest<{ items: LibraryNcmItem[]; total: number; ffmpeg_available: boolean }>('/ncm/scan')
    ncmItems.value = res.items || []
    ncmFfmpegAvailable.value = res.ffmpeg_available
    ncmSelectedPaths.value = ncmItems.value.map((i) => i.path)
    if (ncmItems.value.length === 0) {
      message.info('挂载目录（/music 与 /inbox）中未发现 .ncm 文件')
    }
  } catch (err) {
    message.error(String(err))
  } finally {
    ncmLoading.value = false
  }
}

function toggleSelectAllNcm(checked: boolean) {
  ncmSelectedPaths.value = checked ? ncmItems.value.map((i) => i.path) : []
}

function toggleNcmPath(path: string, checked: boolean) {
  if (checked) {
    if (!ncmSelectedPaths.value.includes(path)) ncmSelectedPaths.value.push(path)
  } else {
    ncmSelectedPaths.value = ncmSelectedPaths.value.filter((p) => p !== path)
  }
}

function confirmDecryptNcm() {
  if (ncmSelectedPaths.value.length === 0) return
  dialog.warning({
    title: '确认批量解密曲库 .ncm 文件？',
    content: `将解密选中的 ${ncmSelectedPaths.value.length} 个 .ncm 文件。${
      ncmTrashSource.value ? '完成后原始 .ncm 将移入 /data/trash 隔离区。' : '完成后保留原始 .ncm 文件。'
    }`,
    positiveText: '开始解密',
    negativeText: '取消',
    onPositiveClick: async () => {
      ncmDecrypting.value = true
      try {
        await apiRequest('/ncm/decrypt', {
          method: 'POST',
          body: JSON.stringify({
            paths: ncmSelectedPaths.value,
            auto_mp3: ncmAutoMp3.value,
            trash_source: ncmTrashSource.value,
            organize: ncmOrganize.value,
          }),
        })
        message.success('已提交后台 NCM 批量解密任务，请在「任务中心」查看进度')
        await tasks.load()
      } catch (err) {
        message.error(String(err))
      } finally {
        ncmDecrypting.value = false
      }
    },
  })
}

const prevDedupTaskStatus = ref<Map<string, string>>(new Map())
watch(
  () =>
    tasks.items.map((t) => ({
      id: t.id,
      type: t.type,
      status: t.status,
      result_summary: t.result_summary,
    })),
  (list) => {
    for (const t of list) {
      if (t.type !== 'dedup' && t.type !== 'dedup_quarantine') continue
      const prev = prevDedupTaskStatus.value.get(t.id)
      if (
        (prev === 'queued' || prev === 'running') &&
        (t.status === 'succeeded' || t.status === 'cancelled' || t.status === 'failed')
      ) {
        if (t.type === 'dedup') {
          if (t.status === 'succeeded') {
            message.success('去重扫描完成，已刷新结果')
          }
          void loadDedupReport()
        } else {
          const sum = (t.result_summary || {}) as {
            quarantined?: number
            freed_bytes?: number
            metadata_inherited?: number
            cancelled?: boolean
          }
          const q = Number(sum.quarantined || 0)
          const fb = Number(sum.freed_bytes || 0)
          const inh = Number(sum.metadata_inherited || 0)
          const inhMsg = inh > 0 ? `，已为 ${inh} 首保留版本继承元数据/封面/歌词` : ''
          if (sum.cancelled || t.status === 'cancelled') {
            message.info(`隔离任务已取消，已处理 ${q} 个重复文件（${fmtSize(fb)}）${inhMsg}`)
          } else if (t.status === 'succeeded') {
            message.success(`隔离完成：已隔离 ${q} 个重复文件（${fmtSize(fb)}）${inhMsg}`)
          }
          void Promise.all([loadDedupReport(), library.refreshAll()])
        }
      }
      prevDedupTaskStatus.value.set(t.id, t.status)
    }
  },
  { deep: true },
)

function saveToolboxPrefs() {
  try {
    const payload: ToolboxPrefs = {
      activeTab: activeTab.value,
      openccMode: openccMode.value,
      openccFields: openccFields.value,
      openccSkipJapanese: openccSkipJapanese.value,
      selectedPresets: selectedPresets.value,
      customPattern: customPattern.value,
      customReplacement: customReplacement.value,
      regexFields: regexFields.value,
      fpAutoApply: fpAutoApply.value,
      fpEnrichCn: fpEnrichCn.value,
      cueTargetFormat: cueTargetFormat.value,
      cueTrashSource: cueTrashSource.value,
      transcodeTarget: transcodeTarget.value,
      transcodeTrashSource: transcodeTrashSource.value,
      dedupModes: dedupModes.value,
      dedupExtractFp: dedupExtractFp.value,
      dedupInheritMetadata: dedupInheritMetadata.value,
      dedupInheritMode: dedupInheritMode.value,
      ncmAutoMp3: ncmAutoMp3.value,
      ncmTrashSource: ncmTrashSource.value,
      ncmOrganize: ncmOrganize.value,
    }
    localStorage.setItem(TOOLBOX_PREFS_KEY, JSON.stringify(payload))
  } catch {
    // ignore storage quota / privacy mode errors
  }
}

watch(
  [
    activeTab,
    openccMode,
    openccFields,
    openccSkipJapanese,
    selectedPresets,
    customPattern,
    customReplacement,
    regexFields,
    fpAutoApply,
    fpEnrichCn,
    cueTargetFormat,
    cueTrashSource,
    transcodeTarget,
    transcodeTrashSource,
    dedupModes,
    dedupExtractFp,
    dedupInheritMetadata,
    dedupInheritMode,
    ncmAutoMp3,
    ncmTrashSource,
    ncmOrganize,
  ],
  saveToolboxPrefs,
  { deep: true },
)

onMounted(async () => {
  const qTab = String(route.query.tab || '')
  if (VALID_TABS.includes(qTab)) {
    activeTab.value = qTab
  }
  try {
    const [p, fp, prof] = await Promise.all([
      apiRequest<{ opencc_modes: { id: string; name: string }[]; regex_presets: { id: string; name: string; description: string }[] }>('/clean/presets'),
      apiRequest<{ fpcalc_available: boolean; has_api_key: boolean }>('/fingerprint/status'),
      apiRequest<{ items: { id: string; name: string; ext: string }[] }>('/ffmpeg/profiles'),
    ])
    openccModes.value = p.opencc_modes
    regexPresets.value = p.regex_presets
    fpStatus.value = fp
    transcodeProfiles.value = prof.items
    await loadDedupReport()
  } catch {
    // ignore
  }
})
</script>

<template>
  <div class="h-full overflow-y-auto miufy-scrollbar px-4 md:px-8 py-6 md:py-8">
    <div class="max-w-5xl mx-auto space-y-5 pb-10">
      <h1 class="text-2xl font-semibold tracking-tight" style="color: var(--ink-bright)">
        工具
      </h1>
      <n-tabs v-model:value="activeTab" type="line">
        <!-- Tab 1: OpenCC -->
        <n-tab-pane name="opencc" tab="繁简转换">
          <div class="tf-surface p-4 space-y-4">
            <div class="flex flex-wrap items-center gap-4">
              <n-radio-group v-model:value="openccScope" size="small">
                <n-radio-button value="all">全部曲目</n-radio-button>
                <n-radio-button value="selected">工作台已勾选 ({{ library.checkedIds.length }})</n-radio-button>
              </n-radio-group>
              <n-select v-model:value="openccMode" size="small" class="w-48" :options="openccModes.map((m) => ({ label: m.name, value: m.id }))" />
              <n-checkbox v-model:checked="openccSkipJapanese">
                自动跳过日语歌曲（保留日文假名与汉字）
              </n-checkbox>
            </div>

            <n-checkbox-group v-model:value="openccFields">
              <div class="flex flex-wrap gap-3">
                <n-checkbox v-for="f in fieldOptions" :key="f.value" :value="f.value" :label="f.label" />
              </div>
            </n-checkbox-group>

            <div class="flex gap-2">
              <n-button size="small" :loading="openccLoading" @click="previewOpencc">
                <template #icon><Eye class="w-3.5 h-3.5" /></template>
                预览差异 (Dry-Run)
              </n-button>
              <n-button size="small" type="primary" :disabled="openccSelectedIds.length === 0" @click="executeOpencc">
                <template #icon><Play class="w-3.5 h-3.5" /></template>
                确认执行（已选 {{ openccSelectedIds.length }} 首）
              </n-button>
            </div>

            <div v-if="openccDiff.length > 0" class="space-y-2 border-t border-slate-500/20 pt-3">
              <div class="flex flex-wrap items-center justify-between gap-2 text-xs pb-1">
                <div class="flex items-center gap-3">
                  <n-checkbox
                    :checked="allOpenccSelected"
                    :indeterminate="someOpenccSelected"
                    @update:checked="toggleAllOpencc"
                  >
                    全选（已选 {{ openccSelectedIds.length }} / {{ openccDiff.length }} 首）
                  </n-checkbox>
                  <n-button size="tiny" quaternary @click="invertOpenccSelection">反选</n-button>
                </div>
                <span class="opacity-55">勾选需要转换的曲目，取消勾选的将跳过</span>
              </div>
              <div
                v-for="item in openccDiff"
                :key="item.track_id"
                class="flex items-start gap-2.5 p-2.5 rounded-lg border text-xs transition-opacity"
                :class="openccSelectedSet.has(item.track_id) ? 'border-emerald-500/35 bg-emerald-500/5' : 'border-slate-500/20 opacity-50'"
              >
                <n-checkbox
                  class="mt-0.5 shrink-0"
                  :checked="openccSelectedSet.has(item.track_id)"
                  @update:checked="(v: boolean) => toggleOpenccId(item.track_id, v)"
                />
                <div class="flex-1 min-w-0 space-y-1">
                  <div class="font-mono opacity-65 break-all">{{ item.rel_path }}</div>
                  <div v-for="ch in item.changes" :key="ch.field" class="flex flex-wrap gap-1.5">
                    <span class="px-1.5 rounded bg-slate-500/15">{{ fieldLabel(ch.field) }}</span>
                    <span class="text-rose-500 line-through break-all">{{ ch.before }}</span>
                    <span>→</span>
                    <span class="text-emerald-500 font-medium break-all">{{ ch.after }}</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 2: Regex -->
        <n-tab-pane name="regex" tab="正则清洗">
          <div class="tf-surface p-4 space-y-4">
            <div class="flex flex-wrap items-center gap-4">
              <n-radio-group v-model:value="regexScope" size="small">
                <n-radio-button value="all">全部曲目</n-radio-button>
                <n-radio-button value="selected">工作台已勾选 ({{ library.checkedIds.length }})</n-radio-button>
              </n-radio-group>
            </div>

            <n-checkbox-group v-model:value="selectedPresets">
              <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
                <label
                  v-for="p in regexPresets"
                  :key="p.id"
                  class="flex items-start gap-2 p-2.5 rounded-lg border border-slate-500/20 cursor-pointer"
                >
                  <n-checkbox :value="p.id" class="mt-0.5" />
                  <div class="text-xs">
                    <div class="font-medium">{{ p.name }}</div>
                    <div class="opacity-65">{{ p.description }}</div>
                  </div>
                </label>
              </div>
            </n-checkbox-group>

            <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
              <n-input v-model:value="customPattern" size="small" placeholder="自定义正则（可选），例如：\(Live\)" />
              <n-input v-model:value="customReplacement" size="small" placeholder="替换为（留空表示删除）" />
            </div>

            <n-checkbox-group v-model:value="regexFields">
              <div class="flex flex-wrap gap-3">
                <n-checkbox v-for="f in fieldOptions" :key="f.value" :value="f.value" :label="f.label" />
              </div>
            </n-checkbox-group>

            <div class="flex gap-2">
              <n-button size="small" :loading="regexLoading" @click="previewRegex">
                <template #icon><Eye class="w-3.5 h-3.5" /></template>
                预览差异 (Dry-Run)
              </n-button>
              <n-button size="small" type="primary" :disabled="regexSelectedIds.length === 0" @click="executeRegex">
                <template #icon><Play class="w-3.5 h-3.5" /></template>
                确认执行（已选 {{ regexSelectedIds.length }} 首）
              </n-button>
            </div>

            <div v-if="regexDiff.length > 0" class="space-y-2 border-t border-slate-500/20 pt-3">
              <div class="flex flex-wrap items-center justify-between gap-2 text-xs pb-1">
                <div class="flex items-center gap-3">
                  <n-checkbox
                    :checked="allRegexSelected"
                    :indeterminate="someRegexSelected"
                    @update:checked="toggleAllRegex"
                  >
                    全选（已选 {{ regexSelectedIds.length }} / {{ regexDiff.length }} 首）
                  </n-checkbox>
                  <n-button size="tiny" quaternary @click="invertRegexSelection">反选</n-button>
                </div>
                <span class="opacity-55">勾选需要清洗的曲目，取消勾选的将跳过</span>
              </div>
              <div
                v-for="item in regexDiff"
                :key="item.track_id"
                class="flex items-start gap-2.5 p-2.5 rounded-lg border text-xs transition-opacity"
                :class="regexSelectedSet.has(item.track_id) ? 'border-emerald-500/35 bg-emerald-500/5' : 'border-slate-500/20 opacity-50'"
              >
                <n-checkbox
                  class="mt-0.5 shrink-0"
                  :checked="regexSelectedSet.has(item.track_id)"
                  @update:checked="(v: boolean) => toggleRegexId(item.track_id, v)"
                />
                <div class="flex-1 min-w-0 space-y-1">
                  <div class="font-mono opacity-65 break-all">{{ item.rel_path }}</div>
                  <div v-for="ch in item.changes" :key="ch.field" class="flex flex-wrap gap-1.5">
                    <span class="px-1.5 rounded bg-slate-500/15">{{ fieldLabel(ch.field) }}</span>
                    <span class="text-rose-500 line-through break-all">{{ ch.before }}</span>
                    <span>→</span>
                    <span class="text-emerald-500 font-medium break-all">{{ ch.after }}</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 3: Case conflicts -->
        <n-tab-pane name="case" tab="大小写归并">
          <div class="tf-surface p-4 space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="text-xs opacity-70">
                检测 Linux 下仅大小写不同的重复歌手/专辑目录（如 <code>Beyond</code> 与 <code>BEYOND</code>），安全合并并避免覆盖。
              </div>
              <n-button size="small" type="primary" :loading="conflictLoading" @click="scanCaseConflicts">
                <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
                扫描冲突目录
              </n-button>
            </div>

            <div v-if="conflicts.length === 0" class="py-12 text-center text-sm opacity-55">
              点击右上角「扫描冲突目录」进行检测
            </div>

            <div class="space-y-3">
              <div
                v-for="c in conflicts"
                :key="c.group_id"
                class="p-3.5 rounded-lg border border-slate-500/25 space-y-3"
              >
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-2 text-xs font-medium">
                    <FolderGit2 class="w-4 h-4 text-amber-500" />
                    <n-tag size="tiny" round>{{ c.level === 'artist' ? '歌手目录' : '专辑目录' }}</n-tag>
                    <span class="font-mono opacity-70">{{ c.rel_parent || '/music' }}</span>
                  </div>
                  <n-button size="tiny" type="primary" @click="confirmMerge(c)">安全归并</n-button>
                </div>

                <n-radio-group v-model:value="chosenTarget[c.group_id]" size="small">
                  <div class="flex flex-wrap gap-3">
                    <n-radio v-for="v in c.variants" :key="v.name" :value="v.name">
                      <span class="font-mono font-medium">{{ v.name }}</span>
                      <span class="opacity-60 ml-1">({{ v.track_count }} 首)</span>
                    </n-radio>
                  </div>
                </n-radio-group>
              </div>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 4: Fingerprint -->
        <n-tab-pane name="fingerprint" tab="音频指纹">
          <div class="tf-surface p-4 space-y-4">
            <div class="flex flex-wrap items-center gap-2">
              <n-tag size="small" :type="fpStatus.fpcalc_available ? 'success' : 'error'" round>
                fpcalc：{{ fpStatus.fpcalc_available ? '已安装' : '未检测到' }}
              </n-tag>
              <n-tag size="small" :type="fpStatus.has_api_key ? 'success' : 'warning'" round>
                AcoustID Key：{{ fpStatus.has_api_key ? '已配置' : '未配置（请前往系统设置填写）' }}
              </n-tag>
            </div>

            <div class="text-xs opacity-75 leading-relaxed">
              针对无标签或乱文件名的音频，使用 Chromaprint（<code>fpcalc</code>）提取声纹查询 AcoustID / MusicBrainz，并可选联动网易云 / QQ / 酷狗补全中文专辑、高清封面与双语歌词。
            </div>

            <div class="flex flex-wrap items-center gap-6">
              <n-checkbox v-model:checked="fpEnrichCn">识别后联动中文源补全封面与歌词</n-checkbox>
              <n-checkbox v-model:checked="fpAutoApply">高置信度自动写入并整理（否则进待审核队列）</n-checkbox>
            </div>

            <div>
              <n-button
                size="small"
                type="primary"
                :disabled="!fpStatus.fpcalc_available || !fpStatus.has_api_key || library.checkedIds.length === 0"
                @click="runBatchFingerprint"
              >
                <template #icon><Fingerprint class="w-3.5 h-3.5" /></template>
                识别工作台已勾选曲目（{{ library.checkedIds.length }} 首）
              </n-button>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 5: FFmpeg CUE split & Batch transcode -->
        <n-tab-pane name="ffmpeg" tab="CUE与转码">
          <div class="space-y-4">
            <div class="tf-surface p-4 space-y-3">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 class="font-semibold text-sm">整轨 FLAC / APE + CUE 无损分轨</h3>
                  <p class="text-[11px] opacity-65">自动识别 UTF-8 / GB18030 / Big5 / Shift-JIS 编码并写入标签与封面。</p>
                </div>
                <div class="flex items-center gap-2">
                  <n-select v-model:value="cueTargetFormat" size="small" class="w-40" :options="transcodeProfiles.map((p) => ({ label: p.name, value: p.id }))" />
                  <n-checkbox v-model:checked="cueTrashSource">源文件入回收区</n-checkbox>
                  <n-button size="small" type="primary" :loading="cuesLoading" @click="scanCues">
                    <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
                    扫描 CUE
                  </n-button>
                </div>
              </div>

              <div v-if="cues.length === 0" class="py-8 text-center text-xs opacity-55">
                未发现 .cue 整轨文件，点击「扫描 CUE」检测。
              </div>

              <div v-for="cue in cues" :key="cue.cue_path" class="p-3 rounded-lg border border-slate-500/20 space-y-2 text-xs">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-2 min-w-0">
                    <Scissors class="w-4 h-4 text-emerald-500 shrink-0" />
                    <span class="font-medium truncate">{{ cue.album_artist || '未知歌手' }} - {{ cue.album || '未知专辑' }}</span>
                    <n-tag size="tiny" round>{{ cue.encoding }}</n-tag>
                    <n-tag size="tiny" round>{{ cue.track_count }} 首</n-tag>
                    <n-tag size="tiny" round :type="cue.audio_exists ? 'success' : 'error'">
                      {{ cue.audio_exists ? '已匹配整轨' : '缺失整轨' }}
                    </n-tag>
                  </div>
                  <n-button size="tiny" type="primary" :disabled="!cue.audio_exists" @click="splitCue(cue)">
                    开始分轨
                  </n-button>
                </div>
                <div class="font-mono opacity-65 break-all">{{ cue.cue_path }}</div>
              </div>
            </div>

            <div class="tf-surface p-4 space-y-3">
              <h3 class="font-semibold text-sm">批量格式转码</h3>
              <p class="text-xs opacity-65">完整保留原有元数据标签、内嵌封面与歌词，源文件默认移入 <code>/data/trash</code>。</p>
              <div class="flex flex-wrap items-center gap-3">
                <n-select v-model:value="transcodeTarget" size="small" class="w-48" :options="transcodeProfiles.map((p) => ({ label: p.name, value: p.id }))" />
                <n-checkbox v-model:checked="transcodeTrashSource">转码后将原文件移入回收区</n-checkbox>
                <n-button size="small" type="primary" :disabled="library.checkedIds.length === 0" @click="runBatchTranscode">
                  开始转码（已勾选 {{ library.checkedIds.length }} 首）
                </n-button>
              </div>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 6: NetEase Download Playlist Export -->
        <n-tab-pane name="netease_playlist" tab="网易云歌单" display-directive="show:lazy">
          <NetEasePlaylistPanel />
        </n-tab-pane>

        <!-- Tab 7: NCM Decrypt (mounted dirs only) -->
        <n-tab-pane name="ncm" tab="NCM解密">
          <div class="space-y-4">
            <div class="tf-surface p-4 space-y-3">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 class="font-semibold text-sm">网易云 .ncm 扫描与批量解密</h3>
                  <p class="text-[11px] opacity-65">仅扫描挂载目录（/music 与 /inbox）中的 .ncm 文件，无损还原并自动嵌入封面与元数据。</p>
                </div>
                <n-button size="small" type="primary" :loading="ncmLoading" @click="scanNcm">
                  <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
                  扫描 .ncm
                </n-button>
              </div>

              <div class="flex flex-wrap items-center gap-x-6 gap-y-2 text-xs">
                <n-checkbox v-model:checked="ncmAutoMp3" :disabled="!ncmFfmpegAvailable">
                  自动将无损转为 MP3 (320kbps)
                </n-checkbox>
                <n-checkbox v-model:checked="ncmTrashSource">
                  原始 .ncm 移入 <code>/data/trash</code> 隔离区
                </n-checkbox>
                <n-checkbox v-model:checked="ncmOrganize">
                  解密后按整理模板归档
                </n-checkbox>
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-500/20 text-xs">
                <n-checkbox
                  :checked="allNcmSelected"
                  :disabled="ncmItems.length === 0"
                  @update:checked="toggleSelectAllNcm"
                >
                  全选（已选 {{ ncmSelectedPaths.length }} / {{ ncmItems.length }}）
                </n-checkbox>
                <n-button
                  size="small"
                  type="success"
                  :loading="ncmDecrypting"
                  :disabled="ncmSelectedPaths.length === 0"
                  @click="confirmDecryptNcm"
                >
                  <template #icon><KeyRound class="w-3.5 h-3.5" /></template>
                  批量解密入库 ({{ ncmSelectedPaths.length }})
                </n-button>
              </div>
            </div>

            <div v-if="!ncmLoading && ncmItems.length === 0" class="py-10 text-center text-xs opacity-55">
              未发现 .ncm 文件，点击右上角「扫描 .ncm」检测挂载目录。
            </div>

            <div class="space-y-2">
              <div
                v-for="it in ncmItems"
                :key="it.path"
                class="tf-surface p-3 flex flex-wrap items-center justify-between gap-3 text-xs"
              >
                <div class="flex items-start gap-2.5 min-w-0 flex-1">
                  <n-checkbox
                    class="mt-0.5"
                    :checked="ncmSelectedPaths.includes(it.path)"
                    @update:checked="(v: boolean) => toggleNcmPath(it.path, v)"
                  />
                  <div class="min-w-0 flex-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <KeyRound class="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                      <span class="font-medium">{{ it.meta.title || it.rel_path }}</span>
                      <n-tag v-if="it.meta.hint_format" size="tiny" round>{{ it.meta.hint_format.toUpperCase() }}</n-tag>
                      <n-tag v-if="it.has_cover" size="tiny" round type="success" :bordered="false">含封面</n-tag>
                    </div>
                    <div class="opacity-70 mt-0.5 truncate">
                      {{ it.meta.artist || '未知歌手' }}
                      <span v-if="it.meta.album"> · {{ it.meta.album }}</span>
                    </div>
                    <div class="font-mono opacity-50 mt-0.5 break-all">{{ it.rel_path }}</div>
                  </div>
                </div>
                <span class="opacity-60 shrink-0">{{ fmtSize(it.file_size) }}</span>
              </div>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 8: Dedup & Quality Analysis -->
        <n-tab-pane name="dedup" tab="曲库去重" display-directive="show:lazy">
          <div class="space-y-4">
            <div class="tf-surface p-4 space-y-3">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-4">
                  <n-checkbox-group v-model:value="dedupModes">
                    <div class="flex flex-wrap gap-3">
                      <n-checkbox value="hash" label="文件哈希精确去重" />
                      <n-checkbox value="metadata" label="元数据 + 时长去重" />
                      <n-checkbox value="fingerprint" label="音频指纹去重" />
                      <n-checkbox value="variants" label="同歌手同曲目多版本（人工去重）" />
                    </div>
                  </n-checkbox-group>
                  <n-checkbox v-if="dedupModes.includes('fingerprint')" v-model:checked="dedupExtractFp">自动补提取缺失声纹</n-checkbox>
                </div>

                <div class="flex gap-2">
                  <n-button size="small" :loading="dedupLoading" @click="loadDedupReport">
                    <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
                    刷新结果
                  </n-button>
                  <n-button size="small" type="primary" :disabled="Boolean(activeDedupTask)" @click="startDedupScan">
                    <template #icon><Copy class="w-3.5 h-3.5" /></template>
                    开始去重扫描
                  </n-button>
                </div>
              </div>

              <div v-if="dedupModes.includes('variants')" class="text-xs opacity-65">
                多版本检索会匹配同一歌手下不同时长、Live/重制/OST 后缀、简繁或合作歌手版本的同一曲目，默认不自动勾选，需人工核对后再隔离。
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2 text-xs pt-2 border-t border-slate-500/20">
                <div class="flex flex-wrap items-center gap-3">
                  <n-checkbox v-model:checked="dedupInheritMetadata" size="small">
                    隔离前自动继承淘汰副本元数据（标签 / 封面 / 歌词）
                  </n-checkbox>
                  <n-select
                    v-if="dedupInheritMetadata"
                    v-model:value="dedupInheritMode"
                    size="tiny"
                    class="w-48"
                    :options="dedupInheritModeOptions"
                  />
                </div>
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2 text-xs pt-2 border-t border-slate-500/20">
                <span class="opacity-70">
                  已扫描 {{ dedupScannedTracks }} 首 · 发现 <b>{{ dedupGroups.length }}</b> 组<template v-if="dedupGroups.length > 0">（精确重复 <b>{{ dedupExactCount }}</b> 组 · 多版本人工核对 <b>{{ dedupVariantCount }}</b> 组）</template> · 预计可释放 <b>{{ fmtSize(dedupReclaimBytes) }}</b>（绝不自动删除）
                </span>
                <div class="flex items-center gap-2">
                  <n-button
                    v-if="dedupSelectedIds.length > 0"
                    size="tiny"
                    quaternary
                    @click="clearAllDedupSelection"
                  >
                    清空勾选
                  </n-button>
                  <n-button
                    size="tiny"
                    type="error"
                    :disabled="dedupSelectedIds.length === 0 || Boolean(activeDedupTask)"
                    @click="confirmQuarantineDuplicates"
                  >
                    <template #icon><Trash2 class="w-3 h-3" /></template>
                    隔离勾选副本（{{ dedupSelectedIds.length }} 首）
                  </n-button>
                </div>
              </div>

              <div
                v-if="activeDedupTask"
                class="rounded-lg border border-[var(--accent)]/35 bg-[var(--accent-soft)] p-3 space-y-2 text-xs"
              >
                <div class="flex items-center justify-between gap-2">
                  <div class="flex items-center gap-2 min-w-0">
                    <n-tag size="tiny" round type="info">{{ activeDedupTask.type === 'dedup_quarantine' ? '后台隔离中' : '去重扫描中' }}</n-tag>
                    <span class="truncate">{{ activeDedupTask.message }}</span>
                  </div>
                  <n-button size="tiny" quaternary type="error" @click="cancelActiveDedupTask">
                    <template #icon><XCircle class="w-3.5 h-3.5" /></template>
                    取消
                  </n-button>
                </div>
                <n-progress
                  type="line"
                  :percentage="dedupPct(activeDedupTask.progress_current, activeDedupTask.progress_total)"
                  status="info"
                  :processing="activeDedupTask.status === 'running'"
                />
              </div>
            </div>

            <div v-if="dedupGroups.length > 0" class="flex flex-wrap items-center justify-between gap-2">
              <div class="inline-flex rounded-lg p-0.5 text-xs tf-seg-track">
                <button
                  type="button"
                  class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
                  :class="dedupFilter === 'all' ? 'tf-seg-btn-active' : ''"
                  @click="dedupFilter = 'all'"
                >
                  全部 ({{ dedupGroups.length }})
                </button>
                <button
                  type="button"
                  class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
                  :class="dedupFilter === 'exact' ? 'tf-seg-btn-active' : ''"
                  @click="dedupFilter = 'exact'"
                >
                  精确重复 ({{ dedupExactCount }})
                </button>
                <button
                  type="button"
                  class="px-2.5 py-1 rounded-md whitespace-nowrap tf-seg-btn"
                  :class="dedupFilter === 'variants' ? 'tf-seg-btn-active' : ''"
                  @click="dedupFilter = 'variants'"
                >
                  多版本人工核对 ({{ dedupVariantCount }})
                </button>
              </div>
              <n-input
                v-model:value="dedupSearch"
                size="small"
                clearable
                placeholder="筛选歌手 / 歌名 / 专辑 / 路径..."
                class="max-w-xs"
              />
            </div>

            <div v-if="!dedupLoading && dedupGroups.length === 0" class="py-12 text-center text-sm opacity-55">
              暂无重复曲目报告。
            </div>
            <div v-else-if="!dedupLoading && filteredDedupGroups.length === 0" class="py-10 text-center text-sm opacity-55">
              当前筛选条件下没有匹配的分组。
            </div>

            <div
              v-for="g in filteredDedupGroups"
              :key="g.group_id"
              class="tf-surface p-3.5 space-y-2 text-xs"
              :style="g.manual_review ? 'border-color: rgba(56, 189, 248, 0.35)' : undefined"
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-1.5">
                  <n-tag v-if="g.manual_review" size="tiny" round type="info">需人工核对</n-tag>
                  <n-tag
                    v-for="r in g.match_reasons"
                    :key="r"
                    size="tiny"
                    round
                    :type="r === 'variants' ? 'info' : 'warning'"
                  >
                    {{ dedupReasonLabel(r) }}
                  </n-tag>
                  <span class="opacity-65">{{ g.members.length }} 个版本 · 可释放 {{ fmtSize(g.reclaimable_bytes) }}</span>
                </div>
                <div class="flex items-center gap-1">
                  <n-button size="tiny" quaternary @click="selectGroupNonBest(g)">勾选非最高音质</n-button>
                  <n-button v-if="groupHasSelected(g)" size="tiny" quaternary @click="clearGroupSelection(g)">取消本组勾选</n-button>
                </div>
              </div>

              <div
                v-for="m in g.members"
                :key="m.track_id"
                class="flex items-center gap-2 p-2 rounded-lg border"
                :class="m.recommended_keep ? 'border-[var(--accent)]/40 bg-[var(--accent-soft)]' : 'tf-line-soft'"
              >
                <n-checkbox :checked="dedupSelectedSet.has(m.track_id)" @update:checked="() => toggleDedupId(m.track_id)" />
                <button
                  type="button"
                  class="w-5 h-5 rounded-full hover:bg-emerald-500/20 hover:text-emerald-500 flex items-center justify-center shrink-0"
                  title="试听对比"
                  @click="previewDedupMember(m)"
                >
                  <Play class="w-3 h-3" />
                </button>
                <div class="flex-1 min-w-0">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <n-tag v-if="m.recommended_keep" size="tiny" type="success" round>{{ g.manual_review ? '音质最高' : '推荐保留' }}</n-tag>
                    <n-tag size="tiny" round>{{ m.quality_score }} 分</n-tag>
                    <span class="font-medium">{{ m.artist }} - {{ m.title }}</span>
                    <span v-if="m.album" class="opacity-55">· {{ m.album }}</span>
                    <span v-if="fmtDuration(m.duration_ms)" class="opacity-55 tabular-nums">{{ fmtDuration(m.duration_ms) }}</span>
                    <span class="opacity-65">{{ m.quality_label }}</span>
                    <n-tag v-if="m.has_cover" size="tiny" round type="info" :bordered="false">封面</n-tag>
                    <n-tag v-if="m.has_embedded_lyrics || m.has_sidecar_lrc" size="tiny" round type="info" :bordered="false">歌词</n-tag>
                    <span class="opacity-55">{{ fmtSize(m.file_size) }}</span>
                  </div>
                  <div class="font-mono opacity-60 truncate">{{ m.rel_path }}</div>
                </div>
              </div>
            </div>
          </div>
        </n-tab-pane>

        <!-- Tab 9: Embedded Cover Optimizer -->
        <n-tab-pane name="cover_optimize" tab="封面优化" display-directive="show:lazy">
          <CoverOptimizePanel />
        </n-tab-pane>
      </n-tabs>
    </div>
  </div>
</template>
