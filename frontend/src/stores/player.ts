import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { apiRequest } from '@/api/client'
import type { Track } from '@/types'

export interface LrcLine {
  timeSec: number
  text: string
}

const LRC_TIME_RE = /\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]/g

function parseLrc(raw: string): LrcLine[] {
  if (!raw || !raw.trim()) return []
  const lines: LrcLine[] = []
  for (const row of raw.split(/\r?\n/)) {
    const trimmed = row.trim()
    if (!trimmed) continue
    LRC_TIME_RE.lastIndex = 0
    const matches = [...trimmed.matchAll(LRC_TIME_RE)]
    if (matches.length === 0) continue
    const text = trimmed.replace(LRC_TIME_RE, '').trim()
    if (!text) continue
    for (const m of matches) {
      const min = Number(m[1])
      const sec = Number(m[2])
      const frac = m[3] || '0'
      const ms = frac.length === 1 ? Number(frac) * 100 : frac.length === 2 ? Number(frac) * 10 : Number(frac.slice(0, 3))
      lines.push({ timeSec: min * 60 + sec + ms / 1000, text })
    }
  }
  lines.sort((a, b) => a.timeSec - b.timeSec)
  return lines
}

export const usePlayerStore = defineStore('player', () => {
  const currentTrack = ref<Track | null>(null)
  const playing = ref(false)
  const currentTime = ref(0)
  const duration = ref(0)
  const volume = ref(0.85)
  const useTranscode = ref(false)
  const lrcLines = ref<LrcLine[]>([])
  const lyricsOpen = ref(false)
  const playTrigger = ref(0)

  const streamUrl = computed(() => {
    if (!currentTrack.value) return ''
    const base = `${import.meta.env.BASE_URL.replace(/\/$/, '')}/api/tracks/${currentTrack.value.id}/stream`
    return useTranscode.value ? `${base}?transcode=1` : base
  })

  const activeLineIndex = computed(() => {
    if (lrcLines.value.length === 0) return -1
    let idx = -1
    for (let i = 0; i < lrcLines.value.length; i++) {
      if (currentTime.value >= lrcLines.value[i].timeSec - 0.15) {
        idx = i
      } else {
        break
      }
    }
    return idx
  })

  const activeLyricText = computed(() => {
    const idx = activeLineIndex.value
    if (idx < 0 || !lrcLines.value[idx]) return ''
    return lrcLines.value[idx].text
  })

  async function playTrack(track: Track) {
    currentTrack.value = track
    currentTime.value = 0
    duration.value = (track.duration_ms || 0) / 1000
    useTranscode.value = !['flac', 'mp3', 'm4a', 'mp4', 'ogg', 'opus', 'wav'].includes(
      (track.format || '').toLowerCase(),
    )
    playTrigger.value += 1
    playing.value = true
    lrcLines.value = []
    try {
      const res = await apiRequest<{ embedded: string; sidecar: string }>(`/tracks/${track.id}/lyrics`)
      const raw = res.sidecar || res.embedded || ''
      lrcLines.value = parseLrc(raw)
    } catch {
      lrcLines.value = []
    }
  }

  function close() {
    playing.value = false
    currentTrack.value = null
    lrcLines.value = []
    lyricsOpen.value = false
    currentTime.value = 0
    duration.value = 0
  }

  return {
    currentTrack,
    playing,
    currentTime,
    duration,
    volume,
    useTranscode,
    streamUrl,
    lrcLines,
    lyricsOpen,
    activeLineIndex,
    activeLyricText,
    playTrigger,
    playTrack,
    close,
  }
})
