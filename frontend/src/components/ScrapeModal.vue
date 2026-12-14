<script setup lang="ts">
import { ref, watch } from 'vue'
import { useMessage } from 'naive-ui'
import { Search, Check, Bot } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useSettingsStore } from '@/stores/settings'
import LlmReviewModal from '@/components/LlmReviewModal.vue'
import type { LlmToolTraceItem, ScrapedCandidate, Track } from '@/types'

const props = defineProps<{
  show: boolean
  track: Track | null
}>()

const emit = defineEmits<{
  (e: 'update:show', val: boolean): void
  (e: 'applied'): void
}>()

const message = useMessage()
const settings = useSettingsStore()
const searching = ref(false)
const applying = ref(false)
const llmLoading = ref(false)
const showLlmModal = ref(false)
const llmCandidate = ref<ScrapedCandidate | null>(null)
const llmCurrentMeta = ref<Record<string, unknown> | null>(null)
const llmReasoning = ref('')
const llmModel = ref('')
const llmElapsedMs = ref(0)
const llmEnriched = ref(false)
const llmToolTrace = ref<LlmToolTraceItem[]>([])
const llmApplying = ref(false)
const title = ref('')
const artist = ref('')
const album = ref('')
const candidates = ref<ScrapedCandidate[]>([])
const selectedIndex = ref(0)
const errors = ref<Record<string, string>>({})
const mode = ref<'fill_missing' | 'overwrite_selected' | 'overwrite_all'>('fill_missing')
const organizeAfter = ref(true)
const selectedFields = ref<string[]>([
  'title',
  'artist',
  'album',
  'album_artist',
  'date',
  'year',
  'track_number',
  'lyrics',
  'cover',
])

const fieldOptions = [
  { label: '标题', value: 'title' },
  { label: '艺术家', value: 'artist' },
  { label: '专辑', value: 'album' },
  { label: '专辑艺术家', value: 'album_artist' },
  { label: '发行日期', value: 'date' },
  { label: '音轨号', value: 'track_number' },
  { label: '歌词', value: 'lyrics' },
  { label: '封面', value: 'cover' },
]

watch(
  () => props.show,
  (visible) => {
    if (visible && props.track) {
      title.value = props.track.title || ''
      artist.value = props.track.artist || ''
      album.value = props.track.album || ''
      candidates.value = []
      selectedIndex.value = 0
      errors.value = {}
      void runSearch()
    }
  },
)

async function runSearch(forceRefresh = false) {
  if (!props.track) return
  searching.value = true
  try {
    const res = await apiRequest<{
      candidates: ScrapedCandidate[]
      best: ScrapedCandidate | null
      errors: Record<string, string>
    }>('/scrape/search', {
      method: 'POST',
      body: JSON.stringify({
        track_id: props.track.id,
        title: title.value,
        artist: artist.value,
        album: album.value,
        force_refresh: forceRefresh,
      }),
    })
    const list = res.candidates || []
    if (res.best && list.length > 0) {
      // Show fused best as first choice
      candidates.value = [res.best, ...list.filter((c) => !(c.provider === res.best!.provider && c.source_id === res.best!.source_id))]
    } else {
      candidates.value = list
    }
    errors.value = res.errors || {}
    selectedIndex.value = 0
  } catch (err) {
    message.error(String(err))
  } finally {
    searching.value = false
  }
}

async function applySelected() {
  if (!props.track || !candidates.value[selectedIndex.value]) return
  applying.value = true
  try {
    await apiRequest('/scrape/apply', {
      method: 'POST',
      body: JSON.stringify({
        track_id: props.track.id,
        candidate: candidates.value[selectedIndex.value],
        mode: mode.value,
        selected_fields: mode.value === 'overwrite_selected' ? selectedFields.value : null,
        organize_after: organizeAfter.value,
      }),
    })
    message.success('刮削结果已应用')
    emit('update:show', false)
    emit('applied')
  } catch (err) {
    message.error(String(err))
  } finally {
    applying.value = false
  }
}

async function runLlmScrape(userHint = '') {
  if (!props.track) return
  if (!settings.config) {
    await settings.load()
  }
  if (!settings.config?.llm_api_key) {
    message.warning('请先在「系统设置 → 大模型 AI 辅助刮削」中填写 API Key 并保存')
    return
  }
  llmLoading.value = true
  try {
    const res = await apiRequest<{
      track_id: string
      candidate: ScrapedCandidate
      reasoning: string
      model: string
      elapsed_ms: number
      enriched_online: boolean
      tool_trace?: LlmToolTraceItem[]
      current_meta: Record<string, unknown>
    }>('/scrape/llm', {
      method: 'POST',
      body: JSON.stringify({
        track_id: props.track.id,
        title: title.value,
        artist: artist.value,
        album: album.value,
        existing_candidates: candidates.value.slice(0, 6),
        user_hint: userHint,
        enrich_online: true,
      }),
    })
    llmCandidate.value = res.candidate
    llmCurrentMeta.value = res.current_meta
    llmReasoning.value = res.reasoning
    llmModel.value = res.model
    llmElapsedMs.value = res.elapsed_ms
    llmEnriched.value = res.enriched_online
    llmToolTrace.value = res.tool_trace || []
    showLlmModal.value = true
  } catch (err) {
    message.error(String(err))
  } finally {
    llmLoading.value = false
  }
}

async function confirmLlmApply(payload: {
  candidate: ScrapedCandidate
  mode: 'overwrite_selected' | 'fill_missing' | 'overwrite_all'
  selectedFields: string[]
  moveFile: boolean
}) {
  if (!props.track) return
  llmApplying.value = true
  try {
    await apiRequest('/scrape/apply', {
      method: 'POST',
      body: JSON.stringify({
        track_id: props.track.id,
        candidate: payload.candidate,
        mode: payload.mode,
        selected_fields: payload.mode === 'overwrite_selected' ? payload.selectedFields : null,
        organize_after: payload.moveFile,
      }),
    })
    message.success('人工审核通过，已应用大模型刮削结果')
    showLlmModal.value = false
    emit('update:show', false)
    emit('applied')
  } catch (err) {
    message.error(String(err))
  } finally {
    llmApplying.value = false
  }
}

function fmtDur(ms: number) {
  if (!ms) return '--:--'
  const s = Math.floor(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    title="多源在线刮削"
    class="w-[92vw] max-w-3xl"
    @update:show="(v: boolean) => emit('update:show', v)"
  >
    <div class="space-y-4">
      <div class="grid grid-cols-1 md:grid-cols-[1fr_1fr_1fr_auto_auto] gap-2">
        <n-input v-model:value="title" size="small" placeholder="标题" @keyup.enter="runSearch(true)" />
        <n-input v-model:value="artist" size="small" placeholder="艺术家" @keyup.enter="runSearch(true)" />
        <n-input v-model:value="album" size="small" placeholder="专辑（可选）" @keyup.enter="runSearch(true)" />
        <n-button size="small" type="primary" :loading="searching" @click="runSearch(true)">
          <template #icon><Search class="w-3.5 h-3.5" /></template>
          搜索
        </n-button>
        <n-button size="small" type="info" secondary :loading="llmLoading" @click="runLlmScrape('')">
          <template #icon><Bot class="w-3.5 h-3.5" /></template>
          AI 辅助刮削
        </n-button>
      </div>

      <div v-if="Object.keys(errors).length > 0" class="text-xs text-amber-500">
        部分源异常：{{ Object.keys(errors).join(', ') }}
      </div>

      <div class="max-h-72 overflow-y-auto miufy-scrollbar space-y-2 pr-1">
        <div v-if="searching" class="py-10 text-center text-sm opacity-60">正在检索多源数据库...</div>
        <div v-else-if="candidates.length === 0" class="py-10 text-center text-sm opacity-60">
          未找到候选结果，请调整关键词重试
        </div>
        <div
          v-for="(c, idx) in candidates"
          :key="`${c.provider}-${c.source_id}-${idx}`"
          class="flex gap-3 p-2.5 rounded-xl border cursor-pointer transition-colors"
          :class="
            selectedIndex === idx
              ? 'border-[var(--accent)] bg-[var(--accent-soft)]'
              : 'border-slate-500/20 hover:border-slate-500/40'
          "
          @click="selectedIndex = idx"
        >
          <img
            v-if="c.cover_url"
            :src="c.cover_url"
            class="w-12 h-12 rounded-lg object-cover shrink-0 bg-slate-500/10"
          />
          <div v-else class="w-12 h-12 rounded-lg bg-slate-500/10 shrink-0" />
          <div class="flex-1 min-w-0">
            <div class="flex items-center justify-between gap-2">
              <div class="font-medium text-sm truncate">
                {{ c.title }}
                <span v-if="idx === 0 && c.sources_used.length > 1" class="text-[11px] tf-accent-text ml-1">
                  （多源融合）
                </span>
              </div>
              <n-tag
                size="small"
                round
                :type="c.score >= 85 ? 'success' : c.score >= 65 ? 'warning' : 'default'"
              >
                {{ c.score.toFixed(1) }} 分
              </n-tag>
            </div>
            <div class="text-xs opacity-75 truncate">{{ c.artist }} · {{ c.album || '未知专辑' }}</div>
            <div class="flex flex-wrap items-center gap-1.5 mt-1 text-[11px] opacity-60">
              <span>{{ (c.sources_used?.length ? c.sources_used : [c.provider]).join('+') }}</span>
              <span>· {{ fmtDur(c.duration_ms) }}</span>
              <span v-if="c.year">· {{ c.year }}</span>
              <span v-if="c.lyrics_original">· 含歌词</span>
              <span v-if="c.lyrics_translation">（双语）</span>
            </div>
          </div>
          <div v-if="selectedIndex === idx" class="self-center tf-accent-text">
            <Check class="w-4 h-4" />
          </div>
        </div>
      </div>

      <div class="border-t border-slate-500/20 pt-3 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <n-radio-group v-model:value="mode" size="small">
            <n-radio-button value="fill_missing">智能补全（默认）</n-radio-button>
            <n-radio-button value="overwrite_selected">按字段覆盖</n-radio-button>
            <n-radio-button value="overwrite_all">全量覆盖</n-radio-button>
          </n-radio-group>
          <n-checkbox v-model:checked="organizeAfter">写入后按模板整理目录</n-checkbox>
        </div>
        <div v-if="mode === 'overwrite_selected'">
          <n-checkbox-group v-model:value="selectedFields">
            <div class="flex flex-wrap gap-3">
              <n-checkbox v-for="f in fieldOptions" :key="f.value" :value="f.value" :label="f.label" />
            </div>
          </n-checkbox-group>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <n-button size="small" @click="emit('update:show', false)">取消</n-button>
        <n-button
          size="small"
          type="primary"
          :disabled="candidates.length === 0"
          :loading="applying"
          @click="applySelected"
        >
          应用选中候选
        </n-button>
      </div>
    </template>
  </n-modal>

  <LlmReviewModal
    v-model:show="showLlmModal"
    :candidate="llmCandidate"
    :current-meta="llmCurrentMeta"
    :reasoning="llmReasoning"
    :model="llmModel"
    :elapsed-ms="llmElapsedMs"
    :enriched-online="llmEnriched"
    :tool-trace="llmToolTrace"
    :retrying="llmLoading"
    :applying="llmApplying"
    @retry="(hint: string) => runLlmScrape(hint)"
    @confirm="confirmLlmApply"
  />
</template>
