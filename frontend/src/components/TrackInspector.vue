<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import { Save, Sparkles, Upload, Disc3, FolderInput, Play, Fingerprint, Trash2 } from '@/components/icons'
import { apiRequest, coverUrl } from '@/api/client'
import { usePlayerStore } from '@/stores/player'
import type { Track } from '@/types'

const props = defineProps<{
  track: Track | null
  coverBust: number
}>()

const emit = defineEmits<{
  (e: 'saved', track: Track): void
  (e: 'open-scrape', track: Track): void
  (e: 'organize-one', track: Track): void
}>()

const message = useMessage()
const dialog = useDialog()
const player = usePlayerStore()
const saving = ref(false)
const uploading = ref(false)
const identifying = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const imgFailed = ref(false)

const form = reactive({
  title: '',
  artist: '',
  album: '',
  album_artist: '',
  date: '',
  track_number: '',
  disc_number: '',
  genre: '',
  comment: '',
  lyrics: '',
})

watch(
  () => props.track,
  (t) => {
    imgFailed.value = false
    if (!t) return
    form.title = t.title || ''
    form.artist = t.artist || ''
    form.album = t.album || ''
    form.album_artist = t.album_artist || ''
    form.date = t.date || t.year || ''
    form.track_number = t.track_number || ''
    form.disc_number = t.disc_number || ''
    form.genre = t.genre || ''
    form.comment = t.comment || ''
    form.lyrics = t.lyrics || ''
  },
  { immediate: true },
)

function formatDuration(ms: number): string {
  if (!ms) return '--:--'
  const s = Math.floor(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

async function saveTags() {
  if (!props.track) return
  saving.value = true
  try {
    const updated = await apiRequest<Track>(`/tracks/${props.track.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ ...form, write_sidecar_lrc: true }),
    })
    message.success('标签已保存')
    emit('saved', updated)
  } catch (err) {
    message.error(String(err))
  } finally {
    saving.value = false
  }
}

async function onCoverFile(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || !props.track) return
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    await apiRequest(`/tracks/${props.track.id}/cover`, {
      method: 'POST',
      body: fd,
    })
    imgFailed.value = false
    message.success('封面已更新')
    const detail = await apiRequest<Track>(`/tracks/${props.track.id}`)
    emit('saved', detail)
  } catch (err) {
    message.error(String(err))
  } finally {
    uploading.value = false
    input.value = ''
  }
}

async function runFingerprint() {
  if (!props.track) return
  identifying.value = true
  try {
    const res = await apiRequest<{ best: { title?: string; artist?: string; score?: number } | null }>(
      '/fingerprint/identify',
      {
        method: 'POST',
        body: JSON.stringify({ track_id: props.track.id, enrich_cn: true }),
      },
    )
    if (res.best) {
      message.success(`声纹命中：${res.best.artist} - ${res.best.title}（${(res.best.score ?? 0).toFixed(1)} 分）`)
    } else {
      message.warning('声纹未匹配到结果')
    }
  } catch (err) {
    message.error(String(err))
  } finally {
    identifying.value = false
  }
}

function confirmTrash() {
  if (!props.track) return
  const t = props.track
  dialog.warning({
    title: '移入隔离回收区？',
    content: `将 ${t.rel_path} 移至 /data/trash，可在「回收」中随时还原。`,
    positiveText: '移入回收区',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiRequest(`/tracks/${t.id}`, { method: 'DELETE' })
        message.success('已移入隔离回收区')
        emit('saved', t)
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}
</script>

<template>
  <div v-if="!track" class="h-full flex flex-col items-center justify-center p-6 text-center opacity-55">
    <Disc3 class="w-12 h-12 mb-3 opacity-40" />
    <div class="text-sm">选择一首曲目以查看或编辑标签</div>
  </div>

  <div v-else class="h-full flex flex-col overflow-hidden">
    <div class="flex-1 overflow-y-auto miufy-scrollbar p-4 space-y-4">
      <!-- Cover & quick actions -->
      <div class="flex gap-3">
        <div
          class="w-24 h-24 shrink-0 rounded-xl overflow-hidden border tf-well flex items-center justify-center relative group cursor-pointer"
          @click="fileInput?.click()"
          title="点击替换封面"
        >
          <img
            v-if="track.has_cover && !imgFailed"
            :src="coverUrl(track.id, coverBust)"
            class="w-full h-full object-cover"
            @error="imgFailed = true"
          />
          <Disc3 v-else class="w-9 h-9 opacity-35" />
          <div class="absolute inset-0 bg-black/50 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center text-white text-xs gap-1">
            <Upload class="w-3.5 h-3.5" />
            换图
          </div>
          <input ref="fileInput" type="file" accept="image/*" class="hidden" @change="onCoverFile" />
        </div>

        <div class="flex-1 min-w-0 flex flex-col justify-between">
          <div>
            <div class="font-semibold text-sm truncate" :title="track.title">{{ track.title || '未命名' }}</div>
            <div class="text-xs opacity-70 truncate">{{ track.artist || '未知歌手' }}</div>
            <div class="flex flex-wrap gap-1 mt-1.5">
              <n-tag size="tiny" round>{{ track.format.toUpperCase() }}</n-tag>
              <n-tag v-if="track.lossless" size="tiny" type="success" round>无损</n-tag>
              <n-tag size="tiny" round>{{ formatDuration(track.duration_ms) }}</n-tag>
              <n-tag v-if="track.bitrate_kbps" size="tiny" round>{{ track.bitrate_kbps }} kbps</n-tag>
              <n-tag v-if="track.sample_rate_hz" size="tiny" round>{{ (track.sample_rate_hz / 1000).toFixed(1) }}kHz</n-tag>
            </div>
          </div>
          <div class="flex flex-wrap gap-1.5 mt-2">
            <n-button size="tiny" type="primary" @click="emit('open-scrape', track)">
              <template #icon><Sparkles class="w-3 h-3" /></template>
              在线刮削
            </n-button>
            <n-button size="tiny" @click="player.playTrack(track)">
              <template #icon><Play class="w-3 h-3" /></template>
              试听
            </n-button>
            <n-button size="tiny" @click="emit('organize-one', track)">
              <template #icon><FolderInput class="w-3 h-3" /></template>
              整理
            </n-button>
            <n-button size="tiny" :loading="identifying" @click="runFingerprint">
              <template #icon><Fingerprint class="w-3 h-3" /></template>
              声纹
            </n-button>
          </div>
        </div>
      </div>

      <div class="text-[11px] opacity-60 break-all leading-relaxed tf-well px-2.5 py-1.5 rounded-lg">
        {{ track.rel_path }}
      </div>

      <!-- Metadata form -->
      <n-form size="small" label-placement="top" class="space-y-0">
        <n-form-item label="标题">
          <n-input v-model:value="form.title" placeholder="歌曲标题" />
        </n-form-item>
        <div class="grid grid-cols-2 gap-2">
          <n-form-item label="艺术家">
            <n-input v-model:value="form.artist" placeholder="多歌手用 ; 分隔（优先原生多值）" />
          </n-form-item>
          <n-form-item label="专辑艺术家">
            <n-input v-model:value="form.album_artist" placeholder="专辑主歌手（用于一级目录）" />
          </n-form-item>
        </div>
        <n-form-item label="专辑">
          <n-input v-model:value="form.album" placeholder="专辑名称" />
        </n-form-item>
        <div class="grid grid-cols-3 gap-2">
          <n-form-item label="日期/年份">
            <n-input v-model:value="form.date" placeholder="2024" />
          </n-form-item>
          <n-form-item label="音轨号">
            <n-input v-model:value="form.track_number" placeholder="1" />
          </n-form-item>
          <n-form-item label="碟号">
            <n-input v-model:value="form.disc_number" placeholder="1" />
          </n-form-item>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <n-form-item label="流派">
            <n-input v-model:value="form.genre" />
          </n-form-item>
          <n-form-item label="备注">
            <n-input v-model:value="form.comment" />
          </n-form-item>
        </div>
        <n-form-item label="歌词（保存时同步内嵌与 .lrc）">
          <n-input
            v-model:value="form.lyrics"
            type="textarea"
            :rows="7"
            placeholder="[00:00.000] 歌词内容..."
            class="font-mono text-xs"
          />
        </n-form-item>
      </n-form>
    </div>

    <div class="shrink-0 p-3 border-t border-slate-500/20 flex justify-between gap-2">
      <n-button size="small" type="error" quaternary @click="confirmTrash">
        <template #icon><Trash2 class="w-3.5 h-3.5" /></template>
        移入回收区
      </n-button>
      <n-button size="small" type="primary" :loading="saving" @click="saveTags">
        <template #icon><Save class="w-3.5 h-3.5" /></template>
        保存标签
      </n-button>
    </div>
  </div>
</template>
