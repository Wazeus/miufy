import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

export type ThemeMode = 'system' | 'light' | 'dark'
export type LightPresetId = 'mist' | 'paper'
export type DarkPresetId = 'night' | 'obsidian'
export type ThemePresetId = LightPresetId | DarkPresetId

export interface ThemePreset {
  id: ThemePresetId
  label: string
  note: string
  tone: 'light' | 'dark'
  swatches: readonly [string, string, string]
  accent: string
  accentHover: string
  accentPressed: string
  accentInk: string
  bodyBg: string
  cardBg: string
  modalBg: string
  popoverBg: string
  inputBg: string
  borderColor: string
  textColor: string
  textColor2: string
  textColor3: string
}

export const THEME_PRESETS: readonly ThemePreset[] = [
  {
    id: 'mist',
    label: '晨雾青',
    note: '清冷微青与琉璃海青',
    tone: 'light',
    swatches: ['#eff4f3', '#152328', '#3c7c86'],
    accent: '#3c7c86',
    accentHover: '#316972',
    accentPressed: '#28575f',
    accentInk: '#ffffff',
    bodyBg: '#eff4f3',
    cardBg: '#f7faf9',
    modalBg: '#f4f8f7',
    popoverBg: '#ffffff',
    inputBg: 'rgba(255,255,255,0.88)',
    borderColor: 'rgba(21,35,40,0.13)',
    textColor: '#152328',
    textColor2: 'rgba(21,35,40,0.72)',
    textColor3: 'rgba(21,35,40,0.52)',
  },
  {
    id: 'paper',
    label: '暖宣纸',
    note: '温润纸色与朱砂锦鲤橘',
    tone: 'light',
    swatches: ['#f7f3eb', '#26211c', '#a8613a'],
    accent: '#a8613a',
    accentHover: '#91512e',
    accentPressed: '#7d4425',
    accentInk: '#fffdf8',
    bodyBg: '#f7f3eb',
    cardBg: '#fbf8f2',
    modalBg: '#f8f4ec',
    popoverBg: '#fffdf8',
    inputBg: 'rgba(255,253,248,0.90)',
    borderColor: 'rgba(38,33,28,0.14)',
    textColor: '#26211c',
    textColor2: 'rgba(38,33,28,0.72)',
    textColor3: 'rgba(38,33,28,0.52)',
  },
  {
    id: 'night',
    label: '夜渡深青',
    note: '深青夜水与琥珀灯火',
    tone: 'dark',
    swatches: ['#0d1417', '#f6f3ec', '#f4c95d'],
    accent: '#f4c95d',
    accentHover: '#f8d781',
    accentPressed: '#dfb344',
    accentInk: '#241503',
    bodyBg: '#0d1417',
    cardBg: '#141e22',
    modalBg: '#172328',
    popoverBg: '#1a262b',
    inputBg: 'rgba(17,26,30,0.82)',
    borderColor: 'rgba(246,243,236,0.14)',
    textColor: '#f6f3ec',
    textColor2: 'rgba(246,243,236,0.74)',
    textColor3: 'rgba(246,243,236,0.50)',
  },
  {
    id: 'obsidian',
    label: '玄墨纯黑',
    note: '暗室 OLED 极净黑底',
    tone: 'dark',
    swatches: ['#040506', '#f2f0ea', '#f0c050'],
    accent: '#f0c050',
    accentHover: '#f6d178',
    accentPressed: '#d8aa3b',
    accentInk: '#1e1302',
    bodyBg: '#040506',
    cardBg: '#101317',
    modalBg: '#13161a',
    popoverBg: '#161a20',
    inputBg: 'rgba(16,19,23,0.88)',
    borderColor: 'rgba(242,240,234,0.13)',
    textColor: '#f2f0ea',
    textColor2: 'rgba(242,240,234,0.72)',
    textColor3: 'rgba(242,240,234,0.48)',
  },
] as const

export const LIGHT_PRESETS: readonly ThemePreset[] = THEME_PRESETS.filter((p) => p.tone === 'light')
export const DARK_PRESETS: readonly ThemePreset[] = THEME_PRESETS.filter((p) => p.tone === 'dark')

const KEY_MODE = 'miufy_theme_mode'
const KEY_LIGHT = 'miufy_theme_light'
const KEY_DARK = 'miufy_theme_dark'
const KEY_LEGACY = 'miufy_theme_preset'

function readStorage(key: string): string | null {
  if (typeof window === 'undefined') return null
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function writeStorage(key: string, val: string) {
  if (typeof window === 'undefined') return
  try {
    localStorage.setItem(key, val)
  } catch {
    // ignore storage errors
  }
}

function loadInitialState(): { mode: ThemeMode; light: LightPresetId; dark: DarkPresetId } {
  const savedMode = readStorage(KEY_MODE)
  const savedLight = readStorage(KEY_LIGHT)
  const savedDark = readStorage(KEY_DARK)
  const legacy = readStorage(KEY_LEGACY)

  let light: LightPresetId = savedLight === 'paper' ? 'paper' : 'mist'
  let dark: DarkPresetId = savedDark === 'obsidian' ? 'obsidian' : 'night'
  let mode: ThemeMode = 'light'

  if (savedMode === 'system' || savedMode === 'light' || savedMode === 'dark') {
    mode = savedMode
  } else if (legacy === 'mist' || legacy === 'paper') {
    light = legacy
    mode = 'light'
  } else if (legacy === 'night' || legacy === 'obsidian') {
    dark = legacy
    mode = 'dark'
  }
  return { mode, light, dark }
}

export const useThemeStore = defineStore('theme', () => {
  const init = loadInitialState()
  const mode = ref<ThemeMode>(init.mode)
  const lightPreset = ref<LightPresetId>(init.light)
  const darkPreset = ref<DarkPresetId>(init.dark)

  const media =
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)')
      : null
  const systemIsDark = ref<boolean>(Boolean(media?.matches))

  const resolvedTone = computed<'light' | 'dark'>(() =>
    mode.value === 'system' ? (systemIsDark.value ? 'dark' : 'light') : mode.value,
  )
  const presetId = computed<ThemePresetId>(() =>
    resolvedTone.value === 'dark' ? darkPreset.value : lightPreset.value,
  )
  const preset = computed<ThemePreset>(
    () => THEME_PRESETS.find((p) => p.id === presetId.value) ?? THEME_PRESETS[0],
  )
  const isDark = computed<boolean>(() => resolvedTone.value === 'dark')
  const modeLabel = computed<string>(() =>
    mode.value === 'system' ? '跟随系统' : mode.value === 'light' ? '浅色' : '深色',
  )

  const ambientRgb = ref<string>('')
  let ambientReqSeq = 0

  function applyDom() {
    if (typeof document === 'undefined') return
    const p = preset.value
    const root = document.documentElement
    root.dataset.theme = p.tone
    root.dataset.preset = p.id
    root.style.colorScheme = p.tone
  }

  if (media) {
    const onChange = (e: MediaQueryListEvent) => {
      systemIsDark.value = e.matches
      applyDom()
    }
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', onChange)
    }
  }

  function setMode(next: ThemeMode) {
    mode.value = next
    writeStorage(KEY_MODE, next)
    applyDom()
  }

  function setLightPreset(id: LightPresetId) {
    lightPreset.value = id
    writeStorage(KEY_LIGHT, id)
    if (mode.value === 'dark') {
      mode.value = 'light'
      writeStorage(KEY_MODE, 'light')
    }
    applyDom()
  }

  function setDarkPreset(id: DarkPresetId) {
    darkPreset.value = id
    writeStorage(KEY_DARK, id)
    if (mode.value === 'light') {
      mode.value = 'dark'
      writeStorage(KEY_MODE, 'dark')
    }
    applyDom()
  }

  function setPreset(id: ThemePresetId) {
    if (id === 'mist' || id === 'paper') setLightPreset(id)
    else setDarkPreset(id)
  }

  function toggle() {
    setMode(isDark.value ? 'light' : 'dark')
  }

  function clearAmbient() {
    ambientRgb.value = ''
    if (typeof document !== 'undefined') {
      document.documentElement.style.removeProperty('--ambient-rgb')
    }
  }

  function extractAmbientFromCover(url: string | null) {
    const seq = ++ambientReqSeq
    if (!url || typeof window === 'undefined' || typeof document === 'undefined') {
      clearAmbient()
      return
    }
    const img = new Image()
    img.crossOrigin = 'anonymous'
    img.onload = () => {
      if (seq !== ambientReqSeq) return
      try {
        const size = 24
        const canvas = document.createElement('canvas')
        canvas.width = size
        canvas.height = size
        const ctx = canvas.getContext('2d', { willReadFrequently: true })
        if (!ctx) {
          clearAmbient()
          return
        }
        ctx.drawImage(img, 0, 0, size, size)
        const data = ctx.getImageData(0, 0, size, size).data
        let sumR = 0
        let sumG = 0
        let sumB = 0
        let sumW = 0
        for (let i = 0; i < data.length; i += 4) {
          const a = data[i + 3]
          if (a < 180) continue
          const r = data[i]
          const g = data[i + 1]
          const b = data[i + 2]
          const max = Math.max(r, g, b)
          const min = Math.min(r, g, b)
          if (max < 28 || min > 235) continue
          const sat = (max - min) / 255
          const w = sat + 0.15
          sumR += r * w
          sumG += g * w
          sumB += b * w
          sumW += w
        }
        if (sumW <= 0) {
          clearAmbient()
          return
        }
        const r = Math.min(220, Math.max(24, Math.round(sumR / sumW)))
        const g = Math.min(220, Math.max(24, Math.round(sumG / sumW)))
        const b = Math.min(220, Math.max(24, Math.round(sumB / sumW)))
        const rgb = `${r} ${g} ${b}`
        ambientRgb.value = rgb
        document.documentElement.style.setProperty('--ambient-rgb', rgb)
      } catch {
        if (seq === ambientReqSeq) clearAmbient()
      }
    }
    img.onerror = () => {
      if (seq === ambientReqSeq) clearAmbient()
    }
    img.src = url
  }

  applyDom()

  return {
    mode,
    modeLabel,
    lightPreset,
    darkPreset,
    resolvedTone,
    presetId,
    preset,
    isDark,
    presets: THEME_PRESETS,
    lightPresets: LIGHT_PRESETS,
    darkPresets: DARK_PRESETS,
    ambientRgb,
    setMode,
    setLightPreset,
    setDarkPreset,
    setPreset,
    toggle,
    clearAmbient,
    extractAmbientFromCover,
  }
})
