import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiRequest } from '@/api/client'
import type { ReviewItem } from '@/types'

export const useReviewsStore = defineStore('reviews', () => {
  const items = ref<ReviewItem[]>([])
  const openCount = ref(0)
  const total = ref(0)
  const loading = ref(false)
  const statusFilter = ref('open')

  async function load(status = statusFilter.value) {
    statusFilter.value = status
    loading.value = true
    try {
      const qs = new URLSearchParams({ status, page: '1', page_size: '100' })
      const data = await apiRequest<{ items: ReviewItem[]; total: number; open_count: number }>(
        `/reviews?${qs}`,
      )
      items.value = data.items
      total.value = data.total
      openCount.value = data.open_count
    } finally {
      loading.value = false
    }
  }

  return { items, openCount, total, loading, statusFilter, load }
})
