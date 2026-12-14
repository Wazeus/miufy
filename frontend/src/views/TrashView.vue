<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import { RotateCcw, Trash2, RefreshCw } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useLibraryStore } from '@/stores/library'

interface TrashEntry {
  id: string
  orig_path: string
  trash_path: string
  reason: string
  file_size: number
  meta_snapshot: { title?: string; artist?: string; album?: string; format?: string }
  status: string
  exists: boolean
  created_at: number
}

const library = useLibraryStore()
const message = useMessage()
const dialog = useDialog()

const trashItems = ref<TrashEntry[]>([])
const trashTotalSize = ref(0)
const trashLoading = ref(false)

function fmtTime(ts: number) {
  return new Date(ts * 1000).toLocaleString()
}

function fmtSize(bytes: number) {
  if (!bytes) return '0 B'
  const mb = bytes / (1024 * 1024)
  return mb >= 1 ? `${mb.toFixed(2)} MB` : `${(bytes / 1024).toFixed(1)} KB`
}

async function loadTrash() {
  trashLoading.value = true
  try {
    const res = await apiRequest<{ items: TrashEntry[]; total_size_bytes: number }>('/trash?status=trashed&page=1&page_size=100')
    trashItems.value = res.items
    trashTotalSize.value = res.total_size_bytes
  } finally {
    trashLoading.value = false
  }
}

async function restoreTrash(item: TrashEntry) {
  try {
    await apiRequest(`/trash/${item.id}/restore`, { method: 'POST' })
    message.success('已还原至原路径并重新索引')
    await Promise.all([loadTrash(), library.refreshAll()])
  } catch (err) {
    message.error(String(err))
  }
}

function purgeTrash(item: TrashEntry) {
  dialog.error({
    title: '彻底删除文件？',
    content: `将永久删除 ${item.orig_path}，不可恢复。`,
    positiveText: '彻底删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiRequest(`/trash/${item.id}`, { method: 'DELETE' })
        message.success('已彻底删除')
        await loadTrash()
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

function emptyTrash() {
  dialog.error({
    title: '清空隔离回收区？',
    content: `将永久删除当前 ${trashItems.value.length} 个隔离文件（共 ${fmtSize(trashTotalSize.value)}），不可恢复。`,
    positiveText: '确认清空',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const res = await apiRequest<{ purged: number; freed_bytes: number }>('/trash/empty', { method: 'POST' })
        message.success(`已清空 ${res.purged} 个文件，释放 ${fmtSize(res.freed_bytes)}`)
        await loadTrash()
      } catch (err) {
        message.error(String(err))
      }
    },
  })
}

onMounted(() => {
  void loadTrash()
})
</script>

<template>
  <div class="h-full overflow-y-auto miufy-scrollbar px-4 md:px-8 py-6 md:py-8">
    <div class="max-w-5xl mx-auto space-y-5 pb-10">
      <div class="flex flex-wrap items-end justify-between gap-3">
        <div class="space-y-1">
          <h1 class="text-2xl font-semibold tracking-tight" style="color: var(--ink-bright)">
            隔离回收区
          </h1>
          <div class="text-xs opacity-65">
            共 {{ trashItems.length }} 个文件，占用 {{ fmtSize(trashTotalSize) }}（路径：<code>/data/trash</code>）
          </div>
        </div>
        <div class="flex items-center gap-2">
          <n-button size="small" :loading="trashLoading" @click="loadTrash">
            <template #icon><RefreshCw class="w-3.5 h-3.5" /></template>
            刷新
          </n-button>
          <n-button size="small" type="error" :disabled="trashItems.length === 0" @click="emptyTrash">
            <template #icon><Trash2 class="w-3.5 h-3.5" /></template>
            清空回收区
          </n-button>
        </div>
      </div>

      <div v-if="!trashLoading && trashItems.length === 0" class="py-16 text-center text-sm opacity-55">
        隔离回收区为空。
      </div>

      <div class="space-y-2.5">
        <div
          v-for="item in trashItems"
          :key="item.id"
          class="tf-surface p-3.5 text-xs flex flex-wrap items-center justify-between gap-3"
        >
          <div class="min-w-0 flex-1 space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <n-tag size="tiny" round type="warning">{{ item.reason }}</n-tag>
              <span class="font-medium">{{ item.meta_snapshot.artist || '' }} {{ item.meta_snapshot.title || '' }}</span>
              <span class="opacity-55">{{ fmtSize(item.file_size) }}</span>
              <span class="opacity-50">{{ fmtTime(item.created_at) }}</span>
            </div>
            <div class="font-mono opacity-70 break-all">{{ item.orig_path }}</div>
          </div>

          <div class="flex items-center gap-1.5 shrink-0">
            <n-button size="tiny" type="primary" :disabled="!item.exists" @click="restoreTrash(item)">
              <template #icon><RotateCcw class="w-3 h-3" /></template>
              还原
            </n-button>
            <n-button size="tiny" type="error" quaternary @click="purgeTrash(item)">
              彻底删除
            </n-button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
