<script setup lang="ts">
import { nextTick, onUnmounted, ref, watch } from 'vue'
import { Play, Pause, X, Volume2, Disc3, AlignJustify } from '@/components/icons'
import { coverUrl } from '@/api/client'
import { usePlayerStore } from '@/stores/player'
import { useThemeStore } from '@/stores/theme'

const player = usePlayerStore()
const theme = useThemeStore()
const audioEl = ref<HTMLAudioElement | null>(null)
const lyricsContainer = ref<HTMLElement | null>(null)

function fmt(sec: number): string {
  if (!sec || !Number.isFinite(sec)) return '0:00'
  const s = Math.floor(sec)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

watch(
  () => player.currentTrack,
  (track) => {
    if (track && track.has_cover) {
      theme.extractAmbientFromCover(coverUrl(track.id))
    } else {
      theme.extractAmbientFromCover(null)
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  theme.clearAmbient()
})

watch(
  () => player.playTrigger,
  async () => {
    await nextTick()
    if (!audioEl.value || !player.streamUrl) return
    audioEl.value.src = player.streamUrl
    audioEl.value.volume = player.volume
    try {
      await audioEl.value.play()
      player.playing = true
    } catch {
      player.playing = false
    }
  },
)

watch(
  () => player.volume,
  (v) => {
    if (audioEl.value) audioEl.value.volume = v
  },
)

watch(
  () => player.activeLineIndex,
  async (idx) => {
    if (!player.lyricsOpen || idx < 0 || !lyricsContainer.value) return
    await nextTick()
    const el = lyricsContainer.value.querySelector(`[data-lrc-idx="${idx}"]`) as HTMLElement | null
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  },
)

function togglePlay() {
  if (!audioEl.value) return
  if (audioEl.value.paused) {
    void audioEl.value.play()
    player.playing = true
  } else {
    audioEl.value.pause()
    player.playing = false
  }
}

function onSeek(e: Event) {
  const val = Number((e.target as HTMLInputElement).value)
  if (audioEl.value) {
    audioEl.value.currentTime = val
    player.currentTime = val
  }
}

function onTimeUpdate() {
  if (!audioEl.value) return
  player.currentTime = audioEl.value.currentTime
  if (audioEl.value.duration && Number.isFinite(audioEl.value.duration)) {
    player.duration = audioEl.value.duration
  }
}

async function onAudioError() {
  if (!player.useTranscode && player.currentTrack && audioEl.value) {
    player.useTranscode = true
    await nextTick()
    audioEl.value.src = player.streamUrl
    try {
      await audioEl.value.play()
      player.playing = true
    } catch {
      player.playing = false
    }
  }
}
</script>

<template>
  <div v-if="player.currentTrack" class="shrink-0 relative z-20 px-3 pb-2.5 pt-1">
    <!-- Floating LRC lyrics drawer -->
    <div
      v-if="player.lyricsOpen"
      class="absolute bottom-full right-3 mb-2 w-80 max-w-[92vw] h-72 tf-surface shadow-2xl overflow-hidden flex flex-col"
    >
      <div class="px-3.5 py-2.5 border-b tf-line-soft text-xs font-medium flex items-center justify-between">
        <span class="truncate">歌词 · {{ player.currentTrack.title || '未知曲目' }}</span>
        <button type="button" class="opacity-60 hover:opacity-100" @click="player.lyricsOpen = false">
          <X class="w-3.5 h-3.5" />
        </button>
      </div>
      <div ref="lyricsContainer" class="flex-1 overflow-y-auto miufy-scrollbar p-3.5 space-y-2 text-center text-xs">
        <div v-if="player.lrcLines.length === 0" class="py-16 opacity-50">暂无时间轴歌词</div>
        <div
          v-for="(line, idx) in player.lrcLines"
          :key="`${idx}-${line.timeSec}`"
          :data-lrc-idx="idx"
          class="transition-all leading-relaxed cursor-pointer hover:opacity-100"
          :class="idx === player.activeLineIndex ? 'tf-accent-text font-semibold text-sm' : 'opacity-55'"
          @click="audioEl && (audioEl.currentTime = line.timeSec)"
        >
          {{ line.text }}
        </div>
      </div>
    </div>

    <!-- Floating liquid-glass player bar -->
    <div class="h-14 px-4 rounded-2xl tf-glass-dock flex items-center gap-3">
      <audio
        ref="audioEl"
        class="hidden"
        @timeupdate="onTimeUpdate"
        @ended="player.playing = false"
        @pause="player.playing = false"
        @play="player.playing = true"
        @error="onAudioError"
      />

      <div class="w-10 h-10 rounded-xl overflow-hidden shrink-0 tf-well flex items-center justify-center">
        <img
          v-if="player.currentTrack.has_cover"
          :src="coverUrl(player.currentTrack.id)"
          class="w-full h-full object-cover"
        />
        <Disc3 v-else class="w-5 h-5 opacity-40" />
      </div>

      <div class="w-40 shrink-0 min-w-0">
        <div class="text-xs font-medium truncate">{{ player.currentTrack.title || '未命名' }}</div>
        <div class="text-[11px] opacity-65 truncate flex items-center gap-1">
          <span class="truncate">{{ player.currentTrack.artist || '未知歌手' }}</span>
          <span class="uppercase px-1.5 rounded-full text-[10px] tf-well">
            {{ player.currentTrack.format }}
          </span>
        </div>
      </div>

      <button
        type="button"
        class="w-8 h-8 rounded-full tf-accent-btn flex items-center justify-center shrink-0"
        @click="togglePlay"
      >
        <Pause v-if="player.playing" class="w-4 h-4" />
        <Play v-else class="w-4 h-4 ml-0.5" />
      </button>

      <div class="flex-1 flex items-center gap-2 min-w-0">
        <span class="text-[11px] opacity-65 tabular-nums w-9 text-right shrink-0">
          {{ fmt(player.currentTime) }}
        </span>
        <input
          type="range"
          min="0"
          :max="Math.max(1, player.duration)"
          step="0.5"
          :value="player.currentTime"
          class="flex-1 h-1 cursor-pointer"
          style="accent-color: var(--accent)"
          @input="onSeek"
        />
        <span class="text-[11px] opacity-65 tabular-nums w-9 shrink-0">
          {{ fmt(player.duration) }}
        </span>
      </div>

      <div class="hidden sm:flex items-center gap-1.5 w-24 shrink-0">
        <Volume2 class="w-3.5 h-3.5 opacity-65 shrink-0" />
        <input
          type="range"
          min="0"
          max="1"
          step="0.05"
          :value="player.volume"
          class="w-full h-1 cursor-pointer"
          style="accent-color: var(--accent)"
          @input="(e) => (player.volume = Number((e.target as HTMLInputElement).value))"
        />
      </div>

      <button
        type="button"
        class="px-2.5 py-1 rounded-lg text-xs transition-colors flex items-center gap-1 shrink-0"
        :style="{
          background: player.lyricsOpen ? 'var(--accent-soft)' : 'transparent',
          color: player.lyricsOpen ? 'var(--accent)' : 'var(--ink-2)',
        }"
        title="显示/隐藏歌词"
        @click="player.lyricsOpen = !player.lyricsOpen"
      >
        <AlignJustify class="w-3.5 h-3.5" />
        <span class="hidden md:inline">歌词</span>
      </button>

      <button
        type="button"
        class="p-1 opacity-55 hover:opacity-100 shrink-0"
        title="关闭播放器"
        @click="player.close()"
      >
        <X class="w-4 h-4" />
      </button>
    </div>
  </div>
</template>
