<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useMessage } from 'naive-ui'
import { ShieldAlert } from '@/components/icons'
import MiufyLogo from '@/components/MiufyLogo.vue'
import MiniPlayer from '@/components/MiniPlayer.vue'
import { createEventStream } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useLibraryStore } from '@/stores/library'
import { useReviewsStore } from '@/stores/reviews'
import { useTasksStore } from '@/stores/tasks'
import { useSettingsStore } from '@/stores/settings'
import { useThemeStore } from '@/stores/theme'

const route = useRoute()
const message = useMessage()
const auth = useAuthStore()
const library = useLibraryStore()
const reviews = useReviewsStore()
const tasks = useTasksStore()
const settings = useSettingsStore()
const theme = useThemeStore()

const watcherRunning = ref(false)
let es: EventSource | null = null

const hasActiveTask = computed(() =>
  tasks.items.some((t) => t.status === 'queued' || t.status === 'running'),
)

const navItems = computed(() => [
  { to: '/', name: 'workbench', label: '曲库', badge: 0, dot: false },
  { to: '/reviews', name: 'reviews', label: '审核', badge: reviews.openCount, dot: false },
  { to: '/toolbox', name: 'toolbox', label: '工具', badge: 0, dot: false },
  { to: '/tasks', name: 'tasks', label: '任务', badge: 0, dot: hasActiveTask.value },
  { to: '/history', name: 'history', label: '历史', badge: 0, dot: false },
  { to: '/trash', name: 'trash', label: '回收', badge: 0, dot: false },
  { to: '/settings', name: 'settings', label: '设置', badge: 0, dot: false },
])

function connectSse() {
  es = createEventStream()
  es.addEventListener('task_update', (ev) => {
    try {
      const data = JSON.parse((ev as MessageEvent).data)
      tasks.applySseUpdate(data)
    } catch {
      // ignore
    }
  })
  es.addEventListener('library_updated', () => {
    void library.refreshAll()
    void reviews.load()
  })
  es.addEventListener('review_added', () => {
    void reviews.load()
    message.warning('有新文件进入「审核」队列')
  })
  es.addEventListener('file_organized', () => {
    void library.refreshAll()
  })
  es.addEventListener('watcher_status', (ev) => {
    try {
      const data = JSON.parse((ev as MessageEvent).data)
      watcherRunning.value = Boolean(data.running)
    } catch {
      // ignore
    }
  })
}

onMounted(async () => {
  await Promise.allSettled([reviews.load('open'), tasks.load(), settings.load()])
  watcherRunning.value = Boolean(settings.config?.watcher_status?.running)
  connectSse()
})

onUnmounted(() => {
  es?.close()
  es = null
})
</script>

<template>
  <div class="h-full flex flex-col overflow-hidden tf-canvas relative">
    <!-- Ambient cover tint layer (visible gently while auditioning tracks) -->
    <div
      class="tf-ambient-layer z-0"
      :style="{ opacity: theme.ambientRgb ? 1 : 0 }"
    />

    <!-- Seamless Top Navigation Bar -->
    <header class="h-16 shrink-0 px-5 md:px-10 flex items-center justify-between gap-6 tf-topbar relative z-20">
      <!-- Left: Brand -->
      <div class="flex items-center gap-2.5 shrink-0">
        <router-link to="/" class="flex items-center gap-2.5 group">
          <MiufyLogo class="w-8 h-8 shadow-sm transition-transform group-hover:scale-105" />
          <span
            class="font-semibold text-[19px] tracking-tight"
            style="color: var(--ink-bright)"
          >
            Miufy
          </span>
        </router-link>
        <span
          class="w-2 h-2 rounded-full shrink-0"
          :style="{ background: watcherRunning ? 'var(--ok)' : 'var(--ink-3)' }"
          :title="watcherRunning ? '目录监听运行中' : '目录监听未开启'"
        />
        <n-tag
          v-if="auth.authDisabled"
          size="tiny"
          type="warning"
          round
          :bordered="false"
          class="hidden sm:inline-flex"
        >
          <template #icon><ShieldAlert class="w-3 h-3" /></template>
          内网免密
        </n-tag>
      </div>

      <!-- Right: Clean Large Text Navigation -->
      <nav class="flex items-center gap-4 sm:gap-7 overflow-x-auto no-scrollbar min-w-0">
        <router-link
          v-for="item in navItems"
          :key="item.name"
          :to="item.to"
          class="relative py-2.5 px-0.5 text-[15px] whitespace-nowrap transition-colors flex items-center gap-1.5"
          :style="{
            color: route.name === item.name ? 'var(--ink-bright)' : 'var(--ink-2)',
            fontWeight: route.name === item.name ? 600 : 400,
          }"
        >
          <span>{{ item.label }}</span>
          <span
            v-if="item.badge > 0"
            class="inline-flex items-center justify-center min-w-4 h-4 px-1 rounded-full text-[10px] font-semibold tabular-nums"
            style="background: var(--accent); color: var(--accent-ink)"
          >
            {{ item.badge }}
          </span>
          <span
            v-else-if="item.dot"
            class="w-1.5 h-1.5 rounded-full animate-pulse"
            style="background: var(--accent)"
          />
          <span
            v-if="route.name === item.name"
            class="absolute bottom-0.5 left-0 right-0 h-[2px] rounded-full"
            style="background: var(--ink-bright)"
          />
        </router-link>
      </nav>
    </header>

    <main class="flex-1 min-h-0 overflow-hidden relative z-10">
      <router-view />
    </main>

    <MiniPlayer />
  </div>
</template>
