import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiRequest } from '@/api/client'
import type { RuntimeSettings } from '@/types'

export const useSettingsStore = defineStore('settings', () => {
  const config = ref<RuntimeSettings | null>(null)
  const loading = ref(false)
  const saving = ref(false)

  async function load() {
    loading.value = true
    try {
      config.value = await apiRequest<RuntimeSettings>('/settings')
    } finally {
      loading.value = false
    }
  }

  async function save(updated: RuntimeSettings) {
    saving.value = true
    try {
      config.value = await apiRequest<RuntimeSettings>('/settings', {
        method: 'PUT',
        body: JSON.stringify(updated),
      })
      return config.value
    } finally {
      saving.value = false
    }
  }

  return { config, loading, saving, load, save }
})
