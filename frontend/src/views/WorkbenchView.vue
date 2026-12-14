<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useVirtualizer } from '@tanstack/vue-virtual'
import { useMessage } from 'naive-ui'
import { Search, Sparkles, Edit3, FolderInput, Play, Scissors, ListMusic, RefreshCw } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useLibraryStore } from '@/stores/library'
import { usePlayerStore } from '@/stores/player'
import { useTasksStore } from '@/stores/tasks'
import { useThemeStore } from '@/stores/theme'
import FolderTree from '@/components/FolderTree.vue'
import TrackInspector from '@/components/TrackInspector.vue'
import ScrapeModal from '@/components/ScrapeModal.vue'
import OrganizePreviewModal from '@/components/OrganizePreviewModal.vue'
import BatchEditModal from '@/components/BatchEditModal.vue'
import type { Track } from '@/types'

const router = useRouter()
const library = useLibraryStore()
const player = usePlayerStore()
const tasks = useTasksStore()
const theme = useThemeStore()
const message = useMessage()

const scanning = ref(false)
async function handleScan() {
  scanning.value = true
  try {
    await library.triggerScan(false)
    message.info('已启动增量扫描任务')
    await tasks.load()
  } catch (err) {
    message.error(String(err))
  } finally {
    scanning.value = false
  }
}

const scrollParent = ref<HTMLElement | null>(null)
const showScrapeModal = ref(false)
const scrapeTarget = ref<Track | null>(null)
const showOrganizeModal = ref(false)
const organizeIds = ref<string[]>([])
const showBatchEdit = ref(false)

const filterChips = computed(() => [
  { key: 'all', label: '全部', count: library.stats.total },
  { key: 'missing_tags', label: '缺标签', count: library.stats.missing_tags },
  { key: 'missing_cover', label: '缺封面', count: library.stats.missing_cover },
  { key: 'missing_lyrics', label: '缺歌词', count: library.stats.missing_lyrics },
  { key: 'review', label: '待审核', count: library.stats.review },
])

const rowVirtualizer = useVirtualizer(
  computed(() => ({
    count: library.tracks.length,
    getScrollElement: () => scrollParent.value,
    estimateSize: () => 48,
    overscan: 12,
  })),
)

const checkedIdSet = computed(() => new Set(library.checkedIds))

const allChecked = computed(
  () => library.total > 0 && library.checkedIds.length >= library.total,
)

const someChecked = computed(
  () => library.checkedIds.length > 0 && !allChecked.value,
)

async function toggleAll(val: boolean) {
  if (!val) {
    library.clearChecked()
    return
  }
  try {
    await library.selectAllMatching()
  } catch (err) {
    message.error(String(err))
  }
}

function toggleCheck(id: string) {
  const idx = library.checkedIds.indexOf(id)
  if (idx >= 0) library.checkedIds.splice(idx, 1)
  else library.checkedIds.push(id)
}

async function selectFolder(key: string) {
  library.folder = key
  library.page = 1
  library.clearChecked()
  if (scrollParent.value) scrollParent.value.scrollTop = 0
  await library.loadTracks()
}

async function selectFilter(key: string) {
  library.filterType = key
  library.page = 1
  library.clearChecked()
  if (scrollParent.value) scrollParent.value.scrollTop = 0
  await library.loadTracks()
}

let searchTimer: ReturnType<typeof setTimeout> | null = null
function onSearchInput() {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    library.page = 1
    library.clearChecked()
    if (scrollParent.value) scrollParent.value.scrollTop = 0
    void library.loadTracks()
  }, 250)
}

watch(
  () => rowVirtualizer.value.getVirtualItems(),
  (items) => {
    if (!items.length) return
    const last = items[items.length - 1]
    if (
      last &&
      last.index >= library.tracks.length - 30 &&
      library.hasMore &&
      !library.loading &&
      !library.loadingMore
    ) {
      void library.loadMoreTracks()
    }
  },
)

onUnmounted(() => {
  if (searchTimer) clearTimeout(searchTimer)
})

function openScrape(track: Track) {
  scrapeTarget.value = track
  showScrapeModal.value = true
}

function openOrganizeSingle(track: Track) {
  organizeIds.value = [track.id]
  showOrganizeModal.value = true
}

function openOrganizeBatch() {
  if (library.checkedIds.length === 0) return
  organizeIds.value = [...library.checkedIds]
  showOrganizeModal.value = true
}

async function batchScrape() {
  if (library.checkedIds.length === 0) return
  try {
    await apiRequest('/scrape/batch', {
      method: 'POST',
      body: JSON.stringify({ track_ids: library.checkedIds, organize_after: true }),
    })
    message.success(`已提交 ${library.checkedIds.length} 首批量刮削任务`)
    library.checkedIds = []
  } catch (err) {
    message.error(String(err))
  }
}

function statusMeta(status: string): { label: string; type: 'default' | 'success' | 'warning' | 'info' | 'error' } {
  switch (status) {
    case 'auto_done':
      return { label: '已整理', type: 'success' }
    case 'manual':
      return { label: '已编辑', type: 'info' }
    case 'review':
      return { label: '待审核', type: 'warning' }
    case 'error':
      return { label: '异常', type: 'error' }
    default:
      return { label: '待处理', type: 'default' }
  }
}

function fmtDur(ms: number): string {
  if (!ms) return '--:--'
  const s = Math.floor(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

function fmtSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '—'
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${bytes} B`
}

onMounted(async () => {
  await Promise.all([library.loadTree(), library.loadTracks()])
})
</script>

<template>
  <div class="h-full flex overflow-hidden">
    <!-- Left pane: Folder Tree & filters -->
    <aside class="hidden lg:flex w-60 shrink-0 flex-col border-r tf-surface-flat overflow-hidden">
      <div class="p-3 border-b tf-line-soft">
        <div class="flex flex-wrap gap-1.5">
          <button
            v-for="chip in filterChips"
            :key="chip.key"
            type="button"
            class="px-2.5 py-1 rounded-full text-[11px] flex items-center gap-1 tf-chip"
            :class="library.filterType === chip.key ? 'tf-chip-active' : ''"
            @click="selectFilter(chip.key)"
          >
            <span>{{ chip.label }}</span>
            <span class="opacity-75 tabular-nums">{{ chip.count }}</span>
          </button>
        </div>
      </div>

      <div class="flex-1 overflow-y-auto miufy-scrollbar p-2">
        <FolderTree :node="library.tree" :selected-key="library.folder" @select="selectFolder" />
      </div>
    </aside>

    <!-- Center pane: Virtual track table -->
    <section class="flex-1 min-w-0 flex flex-col overflow-hidden">
      <div class="p-3 border-b tf-line-soft flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div class="flex items-center gap-2 flex-1 min-w-[200px] max-w-md">
          <n-input
            v-model:value="library.search"
            size="small"
            round
            clearable
            placeholder="搜索歌名 / 歌手 / 专辑 / 路径..."
            @input="onSearchInput"
            @clear="onSearchInput"
          >
            <template #prefix><Search class="w-3.5 h-3.5 opacity-55" /></template>
          </n-input>
        </div>

        <div class="flex items-center gap-2">
          <template v-if="library.checkedIds.length > 0">
            <span class="text-xs opacity-70 tabular-nums">已选 {{ library.checkedIds.length }} / {{ library.total }} 首</span>
            <n-button size="tiny" quaternary @click="library.clearChecked()">
              取消选择
            </n-button>
            <n-button size="small" type="primary" @click="batchScrape">
              <template #icon><Sparkles class="w-3.5 h-3.5" /></template>
              批量刮削
            </n-button>
            <n-button size="small" @click="showBatchEdit = true">
              <template #icon><Edit3 class="w-3.5 h-3.5" /></template>
              批量编辑
            </n-button>
            <n-button size="small" @click="openOrganizeBatch">
              <template #icon><FolderInput class="w-3.5 h-3.5" /></template>
              整理预览
            </n-button>
            <n-button size="small" @click="router.push('/toolbox?tab=ffmpeg')">
              <template #icon><Scissors class="w-3.5 h-3.5" /></template>
              转码
            </n-button>
            <n-button size="small" @click="router.push('/toolbox?tab=netease_playlist&scope=selected')">
              <template #icon><ListMusic class="w-3.5 h-3.5" /></template>
              导出网易云歌单
            </n-button>
          </template>
          <span v-else class="text-xs opacity-60 tabular-nums">共 {{ library.total }} 首</span>
          <n-button size="small" :loading="scanning" @click="handleScan">
            <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
            扫描曲库
          </n-button>
        </div>
      </div>

      <!-- Table Header -->
      <div
        class="grid grid-cols-[36px_minmax(140px,2fr)_minmax(100px,1.2fr)_minmax(100px,1.3fr)_58px_60px_76px_74px] items-center pl-3 pr-[18px] h-9 text-[11px] font-medium opacity-65 border-b tf-line-soft shrink-0"
        style="background: var(--panel-subtle)"
      >
        <div>
          <n-checkbox
            :checked="allChecked"
            :indeterminate="someChecked"
            :disabled="library.selectingAll || library.total === 0"
            @update:checked="toggleAll"
          />
        </div>
        <div>标题</div>
        <div>艺术家</div>
        <div>专辑</div>
        <div>格式</div>
        <div>时长</div>
        <div>大小</div>
        <div>状态</div>
      </div>

      <!-- Virtual list -->
      <div ref="scrollParent" class="flex-1 overflow-y-auto miufy-scrollbar relative">
        <div v-if="!library.loading && library.tracks.length === 0" class="py-16 text-center text-sm opacity-55">
          暂无匹配曲目。点击「扫描曲库」索引音乐目录。
        </div>
        <div
          v-else
          :style="{ height: `${rowVirtualizer.getTotalSize()}px`, position: 'relative', width: '100%' }"
        >
          <div
            v-for="vRow in rowVirtualizer.getVirtualItems()"
            :key="library.tracks[vRow.index].id"
            :style="{
              position: 'absolute',
              top: 0,
              left: 0,
              width: '100%',
              height: `${vRow.size}px`,
              transform: `translateY(${vRow.start}px)`,
            }"
            class="grid grid-cols-[36px_minmax(140px,2fr)_minmax(100px,1.2fr)_minmax(100px,1.3fr)_58px_60px_76px_74px] items-center px-3 text-xs cursor-pointer transition-colors tf-row"
            :class="library.selectedTrackId === library.tracks[vRow.index].id ? 'tf-row-active' : ''"
            @click="library.selectTrack(library.tracks[vRow.index].id)"
          >
            <div @click.stop>
              <n-checkbox
                :checked="checkedIdSet.has(library.tracks[vRow.index].id)"
                @update:checked="() => toggleCheck(library.tracks[vRow.index].id)"
              />
            </div>
            <div class="truncate pr-2 font-medium flex items-center gap-1.5">
              <button
                type="button"
                class="w-5 h-5 rounded-full hover:bg-[var(--accent-soft)] hover:text-[var(--accent)] flex items-center justify-center shrink-0 opacity-60 hover:opacity-100 transition-colors"
                title="试听"
                @click.stop="player.playTrack(library.tracks[vRow.index])"
              >
                <Play class="w-3 h-3" />
              </button>
              <span class="truncate">{{ library.tracks[vRow.index].title || library.tracks[vRow.index].rel_path.split('/').pop() }}</span>
            </div>
            <div class="truncate pr-2 opacity-80">{{ library.tracks[vRow.index].artist || '—' }}</div>
            <div class="truncate pr-2 opacity-70">{{ library.tracks[vRow.index].album || '—' }}</div>
            <div class="uppercase opacity-70 font-mono text-[11px]">
              {{ library.tracks[vRow.index].format }}
            </div>
            <div class="tabular-nums opacity-70">{{ fmtDur(library.tracks[vRow.index].duration_ms) }}</div>
            <div class="tabular-nums opacity-70 whitespace-nowrap">{{ fmtSize(library.tracks[vRow.index].file_size) }}</div>
            <div>
              <n-tag size="tiny" round :bordered="false" :type="statusMeta(library.tracks[vRow.index].scrape_status).type">
                {{ statusMeta(library.tracks[vRow.index].scrape_status).label }}
              </n-tag>
            </div>
          </div>
        </div>
        <div
          v-if="library.tracks.length > 0 && (library.loadingMore || library.hasMore)"
          class="py-3 text-center text-xs opacity-65 tabular-nums border-t tf-line-soft"
        >
          <span v-if="library.loadingMore">正在加载更多曲目（已加载 {{ library.tracks.length }} / {{ library.total }} 首）...</span>
          <n-button v-else size="tiny" quaternary @click="library.loadMoreTracks()">
            加载更多（已加载 {{ library.tracks.length }} / {{ library.total }} 首）
          </n-button>
        </div>
      </div>
    </section>

    <!-- Right pane: Track inspector -->
    <aside class="hidden md:flex w-80 xl:w-96 shrink-0 flex-col border-l tf-surface-flat overflow-hidden">
      <TrackInspector
        :track="library.selectedTrackDetail"
        :cover-bust="library.coverBust"
        @saved="() => library.refreshAll()"
        @open-scrape="openScrape"
        @organize-one="openOrganizeSingle"
      />
    </aside>

    <!-- Modals -->
    <ScrapeModal
      v-model:show="showScrapeModal"
      :track="scrapeTarget"
      @applied="() => library.refreshAll()"
    />
    <OrganizePreviewModal
      v-model:show="showOrganizeModal"
      :track-ids="organizeIds"
      @executed="() => library.refreshAll()"
    />
    <BatchEditModal
      v-model:show="showBatchEdit"
      :track-ids="library.checkedIds"
      @saved="() => { library.checkedIds = []; library.refreshAll() }"
    />
  </div>
</template>
