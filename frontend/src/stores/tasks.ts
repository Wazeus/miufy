import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiRequest } from '@/api/client'
import type { TaskItem } from '@/types'

export const useTasksStore = defineStore('tasks', () => {
  const items = ref<TaskItem[]>([])
  const loading = ref(false)

  async function load() {
    loading.value = true
    try {
      const data = await apiRequest<{ items: TaskItem[] }>('/tasks?limit=50')
      items.value = data.items
    } finally {
      loading.value = false
    }
  }

  async function cancel(taskId: string) {
    await apiRequest(`/tasks/${taskId}/cancel`, { method: 'POST' })
    await load()
  }

  function applySseUpdate(payload: Partial<TaskItem> & { id: string }) {
    const idx = items.value.findIndex((t) => t.id === payload.id)
    if (idx >= 0) {
      items.value[idx] = { ...items.value[idx], ...payload }
    } else {
      void load()
    }
  }

  return { items, loading, load, cancel, applySseUpdate }
})
