<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useMessage } from 'naive-ui'
import { Check, SkipForward, Search, Bot, Eye, RefreshCw } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useReviewsStore } from '@/stores/reviews'
import { useLibraryStore } from '@/stores/library'
import { useSettingsStore } from '@/stores/settings'
import { useThemeStore } from '@/stores/theme'
import ScrapeModal from '@/components/ScrapeModal.vue'
import LlmReviewModal from '@/components/LlmReviewModal.vue'
import type { LlmToolTraceItem, ReviewItem, ScrapedCandidate, Track } from '@/types'

const reviews = useReviewsStore()
const library = useLibraryStore()
const settings = useSettingsStore()
const theme = useThemeStore()
const message = useMessage()

const busyId = ref<string | null>(null)
const llmBusyId = ref<string | null>(null)
const selectedCandidate = ref<Record<string, number>>({})
const showRescrape = ref(false)
const rescrapeTrack = ref<Track | null>(null)

// Human verification modal for LLM-proposed metadata
const showLlmModal = ref(false)
const llmTargetReview = ref<ReviewItem | null>(null)
const llmCandidate = ref<ScrapedCandidate | null>(null)
const llmCurrentMeta = ref<Record<string, unknown> | null>(null)
const llmReasoning = ref('')
const llmModel = ref('')
const llmElapsedMs = ref(0)
const llmEnriched = ref(false)
const llmToolTrace = ref<LlmToolTraceItem[]>([])
const llmRetrying = ref(false)
const llmApplying = ref(false)

function reasonLabel(reason: string) {
  const map: Record<string, string> = {
    low_score: '置信度低于阈值',
    ambiguous: '候选歧义',
    no_match: '无匹配结果',
    path_conflict: '目标路径冲突',
    error: '处理异常',
  }
  return map[reason] || reason
}

async function approve(item: ReviewItem) {
  const idx = selectedCandidate.value[item.id] ?? 0
  const cand: ScrapedCandidate | undefined = item.candidates[idx]
  if (!cand) {
    message.warning('无可选候选，请点击「手动重搜」')
    return
  }
  busyId.value = item.id
  try {
    await apiRequest(`/reviews/${item.id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ candidate: cand, mode: 'fill_missing', move_file: true }),
    })
    message.success('已应用并整理归档')
    await Promise.all([reviews.load(), library.refreshAll()])
  } catch (err) {
    message.error(String(err))
  } finally {
    busyId.value = null
  }
}

async function skip(item: ReviewItem) {
  busyId.value = item.id
  try {
    await apiRequest(`/reviews/${item.id}/skip`, { method: 'POST' })
    message.info('已跳过')
    await Promise.all([reviews.load(), library.refreshAll()])
  } catch (err) {
    message.error(String(err))
  } finally {
    busyId.value = null
  }
}

async function openRescrape(item: ReviewItem) {
  if (!item.track_id) return
  try {
    rescrapeTrack.value = await apiRequest<Track>(`/tracks/${item.track_id}`)
    showRescrape.value = true
  } catch (err) {
    message.error(String(err))
  }
}

async function runLlmScrape(item: ReviewItem, userHint = '', isRetry = false) {
  if (!settings.config) {
    await settings.load()
  }
  if (!settings.config?.llm_api_key) {
    message.warning('请先在「系统设置 → 大模型 AI 辅助刮削」中填写 API Key 并保存')
    return
  }
  if (isRetry) llmRetrying.value = true
  else llmBusyId.value = item.id
  try {
    const res = await apiRequest<{
      review_id: string
      candidate: ScrapedCandidate
      reasoning: string
      model: string
      elapsed_ms: number
      enriched_online: boolean
      tool_trace?: LlmToolTraceItem[]
      current_meta: Record<string, unknown>
    }>(`/reviews/${item.id}/llm-scrape`, {
      method: 'POST',
      body: JSON.stringify({ user_hint: userHint, enrich_online: true }),
    })
    llmTargetReview.value = item
    llmCandidate.value = res.candidate
    llmCurrentMeta.value = res.current_meta
    llmReasoning.value = res.reasoning
    llmModel.value = res.model
    llmElapsedMs.value = res.elapsed_ms
    llmEnriched.value = res.enriched_online
    llmToolTrace.value = res.tool_trace || []
    showLlmModal.value = true
    await reviews.load()
  } catch (err) {
    message.error(String(err))
  } finally {
    llmBusyId.value = null
    llmRetrying.value = false
  }
}

function openExistingLlmCandidate(item: ReviewItem, cand: ScrapedCandidate) {
  llmTargetReview.value = item
  llmCandidate.value = cand
  llmCurrentMeta.value = (item.track as Record<string, unknown>) || null
  llmReasoning.value = cand.llm_reasoning || ''
  llmModel.value = settings.config?.llm_model || 'LLM'
  llmElapsedMs.value = 0
  llmEnriched.value = (cand.sources_used || []).length > 1
  llmToolTrace.value = []
  showLlmModal.value = true
}

async function confirmLlmApprove(payload: {
  candidate: ScrapedCandidate
  mode: 'overwrite_selected' | 'fill_missing' | 'overwrite_all'
  selectedFields: string[]
  moveFile: boolean
}) {
  if (!llmTargetReview.value) return
  llmApplying.value = true
  try {
    await apiRequest(`/reviews/${llmTargetReview.value.id}/approve`, {
      method: 'POST',
      body: JSON.stringify({
        candidate: payload.candidate,
        mode: payload.mode,
        selected_fields: payload.mode === 'overwrite_selected' ? payload.selectedFields : null,
        move_file: payload.moveFile,
      }),
    })
    message.success('人工审核通过，已写入标签并整理归档')
    showLlmModal.value = false
    await Promise.all([reviews.load(), library.refreshAll()])
  } catch (err) {
    message.error(String(err))
  } finally {
    llmApplying.value = false
  }
}

onMounted(() => {
  void Promise.all([reviews.load('open'), settings.load()])
})
</script>

<template>
  <div class="h-full overflow-y-auto miufy-scrollbar px-4 md:px-8 py-6 md:py-8">
    <div class="max-w-5xl mx-auto space-y-5 pb-10">
      <div class="flex flex-wrap items-end justify-between gap-3">
        <div class="space-y-1">
          <h1 class="text-2xl font-semibold tracking-tight" style="color: var(--ink-bright)">
            审核
          </h1>
          <div class="text-xs opacity-65">
            低置信度、多候选歧义或路径冲突的曲目会进入此处，人工确认后才会写入整理。
          </div>
        </div>
        <n-button size="small" :loading="reviews.loading" @click="reviews.load()">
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
            :class="reviews.statusFilter === 'open' ? 'tf-seg-btn-active' : ''"
            @click="reviews.load('open')"
          >
            待处理 ({{ reviews.openCount }})
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="reviews.statusFilter === 'approved' ? 'tf-seg-btn-active' : ''"
            @click="reviews.load('approved')"
          >
            已通过
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="reviews.statusFilter === 'skipped' ? 'tf-seg-btn-active' : ''"
            @click="reviews.load('skipped')"
          >
            已跳过
          </button>
          <button
            type="button"
            class="px-3 py-1 rounded-lg whitespace-nowrap tf-seg-btn cursor-pointer"
            :class="reviews.statusFilter === 'all' ? 'tf-seg-btn-active' : ''"
            @click="reviews.load('all')"
          >
            全部
          </button>
        </div>
      </div>

    <div v-if="!reviews.loading && reviews.items.length === 0" class="py-16 text-center text-sm opacity-55">
      当前没有待人工审核的曲目。
    </div>

    <div class="space-y-3">
      <div
        v-for="item in reviews.items"
        :key="item.id"
        class="tf-surface p-4 space-y-3"
      >
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <n-tag size="small" type="warning" round :bordered="false">
                {{ reasonLabel(item.reason) }}
              </n-tag>
              <span class="text-xs opacity-65">最高分 {{ item.best_score.toFixed(1) }}</span>
            </div>
            <div class="text-xs font-mono opacity-75 break-all mt-1.5">{{ item.source_path }}</div>
            <div v-if="item.note" class="text-xs opacity-60 mt-1">{{ item.note }}</div>
          </div>

          <div v-if="item.status === 'open'" class="flex flex-wrap items-center gap-2 shrink-0">
            <n-button
              size="small"
              type="info"
              secondary
              :loading="llmBusyId === item.id"
              @click="runLlmScrape(item)"
            >
              <template #icon><Bot class="w-3.5 h-3.5" /></template>
              AI 刮削
            </n-button>
            <n-button size="small" @click="openRescrape(item)">
              <template #icon><Search class="w-3.5 h-3.5" /></template>
              手动重搜
            </n-button>
            <n-button size="small" :loading="busyId === item.id" @click="skip(item)">
              <template #icon><SkipForward class="w-3.5 h-3.5" /></template>
              跳过
            </n-button>
            <n-button
              size="small"
              type="primary"
              :disabled="item.candidates.length === 0"
              :loading="busyId === item.id"
              @click="approve(item)"
            >
              <template #icon><Check class="w-3.5 h-3.5" /></template>
              确认并整理
            </n-button>
          </div>
        </div>

        <div v-if="item.candidates.length > 0" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
          <div
            v-for="(cand, idx) in item.candidates.slice(0, 6)"
            :key="`${cand.provider}-${cand.source_id}-${idx}`"
            class="flex gap-2.5 p-2 rounded-lg border cursor-pointer text-xs transition-colors"
            :class="
              (selectedCandidate[item.id] ?? 0) === idx
                ? 'border-[var(--accent)] bg-[var(--accent-soft)]'
                : 'tf-line-soft hover:border-[var(--line)]'
            "
            @click="selectedCandidate[item.id] = idx"
          >
            <img
              v-if="cand.cover_url"
              :src="cand.cover_url"
              class="w-10 h-10 rounded object-cover shrink-0 bg-slate-500/10"
            />
            <div v-else class="w-10 h-10 rounded bg-slate-500/10 shrink-0" />
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <n-tag v-if="cand.provider === 'llm'" size="tiny" round type="info" :bordered="false">AI</n-tag>
                <span class="font-medium truncate">{{ cand.title }}</span>
              </div>
              <div class="opacity-70 truncate">{{ cand.artist }} · {{ cand.album }}</div>
              <div class="flex items-center justify-between opacity-60 mt-0.5">
                <span>{{ (cand.sources_used?.length ? cand.sources_used : [cand.provider]).join('+') }}</span>
                <span class="flex items-center gap-1.5">
                  <button
                    v-if="cand.provider === 'llm' && item.status === 'open'"
                    type="button"
                    class="tf-accent-text hover:underline inline-flex items-center gap-0.5"
                    @click.stop="openExistingLlmCandidate(item, cand)"
                  >
                    <Eye class="w-3 h-3" />
                    审核
                  </button>
                  <span class="tabular-nums">{{ cand.score.toFixed(1) }} 分</span>
                </span>
              </div>
              <div v-if="cand.llm_reasoning" class="text-[11px] opacity-60 truncate mt-0.5" :title="cand.llm_reasoning">
                {{ cand.llm_reasoning }}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <ScrapeModal
      v-model:show="showRescrape"
      :track="rescrapeTrack"
      @applied="() => { reviews.load(); library.refreshAll() }"
    />

    <LlmReviewModal
      v-model:show="showLlmModal"
      :candidate="llmCandidate"
      :current-meta="llmCurrentMeta"
      :reasoning="llmReasoning"
      :model="llmModel"
      :elapsed-ms="llmElapsedMs"
      :enriched-online="llmEnriched"
      :tool-trace="llmToolTrace"
      :retrying="llmRetrying"
      :applying="llmApplying"
      @retry="(hint: string) => llmTargetReview && runLlmScrape(llmTargetReview, hint, true)"
      @confirm="confirmLlmApprove"
    />
    </div>
  </div>
</template>
