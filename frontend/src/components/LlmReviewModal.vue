<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Bot, Check, RefreshCw } from '@/components/icons'
import type { LlmToolTraceItem, ScrapedCandidate } from '@/types'

const props = defineProps<{
  show: boolean
  candidate: ScrapedCandidate | null
  currentMeta: Record<string, unknown> | null
  reasoning: string
  model: string
  elapsedMs: number
  enrichedOnline: boolean
  toolTrace?: LlmToolTraceItem[]
  retrying?: boolean
  applying?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:show', val: boolean): void
  (e: 'retry', hint: string): void
  (
    e: 'confirm',
    payload: {
      candidate: ScrapedCandidate
      mode: 'overwrite_selected' | 'fill_missing' | 'overwrite_all'
      selectedFields: string[]
      moveFile: boolean
    },
  ): void
}>()

const editableFields: { key: string; label: string }[] = [
  { key: 'title', label: '标题' },
  { key: 'artist', label: '艺术家' },
  { key: 'album', label: '专辑' },
  { key: 'album_artist', label: '专辑艺术家' },
  { key: 'year', label: '年份' },
  { key: 'date', label: '发行日期' },
  { key: 'track_number', label: '音轨号' },
  { key: 'disc_number', label: '碟号' },
  { key: 'genre', label: '流派' },
]

const draft = ref<Record<string, string>>({})
const checkedFields = ref<string[]>([])
const includeCover = ref(false)
const includeLyrics = ref(false)
const mode = ref<'overwrite_selected' | 'fill_missing' | 'overwrite_all'>('overwrite_selected')
const moveFile = ref(true)
const userHint = ref('')

const hasCover = computed(() => Boolean(props.candidate?.cover_url))
const hasLyrics = computed(() => Boolean(props.candidate?.lyrics_merged || props.candidate?.lyrics_original))
const lyricsPreview = computed(() => props.candidate?.lyrics_merged || props.candidate?.lyrics_original || '')

function currentVal(key: string): string {
  return String(props.currentMeta?.[key] ?? '')
}

watch(
  () => [props.show, props.candidate] as const,
  ([visible, cand]) => {
    if (!visible || !cand) return
    const nextDraft: Record<string, string> = {}
    const nextChecked: string[] = []
    for (const f of editableFields) {
      const val = String((cand as unknown as Record<string, unknown>)[f.key] ?? '')
      nextDraft[f.key] = val
      const cur = currentVal(f.key).trim()
      if (val.trim() && val.trim() !== cur) {
        nextChecked.push(f.key)
      }
    }
    draft.value = nextDraft
    checkedFields.value = nextChecked
    includeCover.value = Boolean(cand.cover_url && !props.currentMeta?.has_cover)
    includeLyrics.value = Boolean(cand.lyrics_merged || cand.lyrics_original)
    mode.value = 'overwrite_selected'
  },
  { immediate: true },
)

function toggleField(key: string, checked: boolean) {
  if (checked) {
    if (!checkedFields.value.includes(key)) checkedFields.value.push(key)
  } else {
    checkedFields.value = checkedFields.value.filter((k) => k !== key)
  }
}

function handleRetry() {
  emit('retry', userHint.value.trim())
}

function handleConfirm() {
  if (!props.candidate) return
  const updated: ScrapedCandidate = {
    ...props.candidate,
    title: (draft.value.title || '').trim(),
    artist: (draft.value.artist || '').trim(),
    album: (draft.value.album || '').trim(),
    album_artist: (draft.value.album_artist || '').trim(),
    year: (draft.value.year || '').trim(),
    date: (draft.value.date || '').trim(),
    track_number: (draft.value.track_number || '').trim(),
    disc_number: (draft.value.disc_number || '').trim(),
    genre: (draft.value.genre || '').trim(),
  }
  const fields = [...checkedFields.value]
  if (includeCover.value && updated.cover_url) fields.push('cover')
  if (includeLyrics.value && hasLyrics.value) fields.push('lyrics')
  emit('confirm', {
    candidate: updated,
    mode: mode.value,
    selectedFields: fields,
    moveFile: moveFile.value,
  })
}
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    title="大模型刮削结果人工审核"
    class="w-[94vw] max-w-3xl"
    @update:show="(v: boolean) => emit('update:show', v)"
  >
    <div v-if="candidate" class="space-y-4">
      <!-- Summary Banner -->
      <div class="flex flex-wrap items-start gap-3 p-3 rounded-xl border tf-well">
        <img
          v-if="candidate.cover_url"
          :src="candidate.cover_url"
          class="w-16 h-16 rounded-lg object-cover shrink-0 bg-slate-500/10 border border-slate-500/20"
        />
        <div v-else class="w-16 h-16 rounded-lg bg-slate-500/10 shrink-0 flex items-center justify-center">
          <Bot class="w-6 h-6 opacity-50" />
        </div>
        <div class="flex-1 min-w-0 space-y-1">
          <div class="flex flex-wrap items-center gap-1.5">
            <n-tag size="tiny" round type="info">
              <template #icon><Bot class="w-3 h-3" /></template>
              {{ model || 'LLM' }}
            </n-tag>
            <n-tag
              size="tiny"
              round
              :type="candidate.score >= 85 ? 'success' : candidate.score >= 65 ? 'warning' : 'default'"
            >
              AI 置信度 {{ candidate.score.toFixed(1) }} 分
            </n-tag>
            <n-tag v-if="enrichedOnline" size="tiny" round type="success" :bordered="false">
              已补全在线资源
            </n-tag>
            <span class="text-[11px] opacity-60">
              来源：{{ (candidate.sources_used?.length ? candidate.sources_used : [candidate.provider]).join(' + ') }}
              <span v-if="elapsedMs"> · {{ elapsedMs }} ms</span>
            </span>
          </div>
          <div v-if="reasoning || candidate.llm_reasoning" class="text-xs opacity-80 leading-relaxed">
            {{ reasoning || candidate.llm_reasoning }}
          </div>
        </div>
      </div>

      <!-- Editable Diff Table -->
      <div class="rounded-xl border border-slate-500/20 overflow-hidden">
        <div class="grid grid-cols-[44px_88px_1fr_1fr] items-center gap-2 px-3 py-2 text-[11px] font-medium opacity-70 bg-slate-500/10">
          <span class="text-center">应用</span>
          <span>字段</span>
          <span>当前本地标签</span>
          <span>大模型建议（可直接微调）</span>
        </div>
        <div class="divide-y divide-slate-500/15 max-h-80 overflow-y-auto miufy-scrollbar">
          <div
            v-for="f in editableFields"
            :key="f.key"
            class="grid grid-cols-[44px_88px_1fr_1fr] items-center gap-2 px-3 py-1.5 text-xs"
          >
            <div class="flex justify-center">
              <n-checkbox
                :checked="checkedFields.includes(f.key)"
                @update:checked="(v: boolean) => toggleField(f.key, v)"
              />
            </div>
            <span class="font-medium opacity-80">{{ f.label }}</span>
            <span class="truncate opacity-60 font-mono text-[11px]" :title="currentVal(f.key)">
              {{ currentVal(f.key) || '（空）' }}
            </span>
            <n-input v-model:value="draft[f.key]" size="tiny" :placeholder="`输入${f.label}`" />
          </div>
        </div>
      </div>

      <!-- Cover & Lyrics toggles -->
      <div v-if="hasCover || hasLyrics" class="flex flex-wrap items-center gap-5 text-xs">
        <n-checkbox v-if="hasCover" v-model:checked="includeCover">
          写入/更新专辑封面（{{ candidate.cover_resolution ? `${candidate.cover_resolution}px` : '在线封面' }}）
        </n-checkbox>
        <n-checkbox v-if="hasLyrics" v-model:checked="includeLyrics">
          写入同步歌词（{{ candidate.lyrics_translation ? '含双语译文' : '原文' }}）
        </n-checkbox>
      </div>

      <n-collapse v-if="toolTrace && toolTrace.length > 0">
        <n-collapse-item :title="`AI 联网查证记录（${toolTrace.length} 次搜索）`" name="trace">
          <div class="space-y-2 text-[11px]">
            <div
              v-for="(tr, idx) in toolTrace"
              :key="idx"
              class="rounded-lg border border-slate-500/20 p-2 space-y-1"
            >
              <div class="flex flex-wrap items-center gap-1.5">
                <n-tag size="tiny" round :type="tr.tool === 'web_search' ? 'info' : 'success'" :bordered="false">
                  {{ tr.tool === 'web_search' ? '网页/百科搜索' : '音乐源检索' }}
                </n-tag>
                <span class="font-mono opacity-75">
                  {{ tr.args?.query || [tr.args?.artist, tr.args?.title, tr.args?.album].filter(Boolean).join(' ') }}
                </span>
                <span class="opacity-55 ml-auto">{{ tr.summary }}</span>
              </div>
              <div v-if="tr.sources && tr.sources.length > 0" class="flex flex-wrap gap-x-3 gap-y-1 pl-1">
                <a
                  v-for="(s, si) in tr.sources"
                  :key="si"
                  :href="s.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="tf-accent-text hover:underline truncate max-w-xs"
                >
                  {{ s.title || s.url }}
                </a>
              </div>
            </div>
          </div>
        </n-collapse-item>
      </n-collapse>

      <n-collapse v-if="hasLyrics">
        <n-collapse-item title="预览歌词内容" name="lyrics">
          <pre class="max-h-36 overflow-y-auto miufy-scrollbar text-[11px] font-mono opacity-75 whitespace-pre-wrap">{{ lyricsPreview.slice(0, 1200) }}</pre>
        </n-collapse-item>
      </n-collapse>

      <!-- Write mode & Retry with hint -->
      <div class="border-t border-slate-500/20 pt-3 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <n-radio-group v-model:value="mode" size="small">
            <n-radio-button value="overwrite_selected">按勾选字段覆盖（推荐）</n-radio-button>
            <n-radio-button value="fill_missing">仅补全空字段</n-radio-button>
            <n-radio-button value="overwrite_all">全量覆盖</n-radio-button>
          </n-radio-group>
          <n-checkbox v-model:checked="moveFile">写入后按模板整理目录</n-checkbox>
        </div>

        <div class="flex gap-2">
          <n-input
            v-model:value="userHint"
            size="small"
            placeholder="如果不满意，可输入补充线索（如：这是日语版 / 某动漫片尾曲）后重新调用 AI"
            @keyup.enter="handleRetry"
          />
          <n-button size="small" :loading="retrying" @click="handleRetry">
            <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
            补充提示重试
          </n-button>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <n-button size="small" @click="emit('update:show', false)">暂不写入（保留候选）</n-button>
        <n-button
          size="small"
          type="primary"
          :loading="applying"
          :disabled="!candidate || (mode === 'overwrite_selected' && checkedFields.length === 0 && !includeCover && !includeLyrics)"
          @click="handleConfirm"
        >
          <template #icon><Check class="w-3.5 h-3.5" /></template>
          审核无误，确认写入
        </n-button>
      </div>
    </template>
  </n-modal>
</template>
