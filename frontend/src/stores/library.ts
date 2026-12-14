import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { apiRequest } from '@/api/client'
import type { FolderNode, LibraryStats, Track } from '@/types'

export const useLibraryStore = defineStore('library', () => {
  const tree = ref<FolderNode>({ key: '', label: '全部曲目', count: 0, children: [] })
  const stats = ref<LibraryStats>({
    total: 0,
    missing_tags: 0,
    missing_cover: 0,
    missing_lyrics: 0,
    review: 0,
  })
  const tracks = ref<Track[]>([])
  const total = ref(0)
  const loading = ref(false)
  const loadingMore = ref(false)
  const selectingAll = ref(false)
  const selectedTrackId = ref<string | null>(null)
  const selectedTrackDetail = ref<Track | null>(null)
  const checkedIds = ref<string[]>([])

  const folder = ref('')
  const search = ref('')
  const filterType = ref('all')
  const sortBy = ref('rel_path')
  const sortDir = ref<'asc' | 'desc'>('asc')
  const page = ref(1)
  const pageSize = ref(200)
  const coverBust = ref(Date.now())
  const hasMore = computed(() => tracks.value.length < total.value)

  let loadSeq = 0

  function buildFilterParams() {
    return new URLSearchParams({
      search: search.value,
      folder: folder.value,
      filter_type: filterType.value,
      sort_by: sortBy.value,
      sort_dir: sortDir.value,
    })
  }

  async function loadTree() {
    const data = await apiRequest<{ tree: FolderNode; stats: LibraryStats }>('/files/tree')
    tree.value = data.tree
    stats.value = data.stats
  }

  async function loadTracks(preserveLoadedPages = false) {
    const seq = ++loadSeq
    loading.value = true
    loadingMore.value = false
    try {
      if (!preserveLoadedPages || page.value <= 1) {
        page.value = 1
        const qs = buildFilterParams()
        qs.set('page', '1')
        qs.set('page_size', String(pageSize.value))
        const data = await apiRequest<{ items: Track[]; total: number }>(`/files/list?${qs}`)
        if (seq !== loadSeq) return
        tracks.value = data.items
        total.value = data.total
        return
      }

      const targetPages = page.value
      const accumulated: Track[] = []
      const seen = new Set<string>()
      let latestTotal = total.value
      let fetchedPages = 0

      for (let p = 1; p <= targetPages; p++) {
        const qs = buildFilterParams()
        qs.set('page', String(p))
        qs.set('page_size', String(pageSize.value))
        const data = await apiRequest<{ items: Track[]; total: number }>(`/files/list?${qs}`)
        if (seq !== loadSeq) return
        latestTotal = data.total
        fetchedPages = p
        if (data.items.length === 0) break
        for (const item of data.items) {
          if (!seen.has(item.id)) {
            seen.add(item.id)
            accumulated.push(item)
          }
        }
        if (data.items.length < pageSize.value || accumulated.length >= latestTotal) break
      }

      if (seq !== loadSeq) return
      tracks.value = accumulated
      total.value = latestTotal
      page.value = Math.max(1, fetchedPages)
    } finally {
      if (seq === loadSeq) {
        loading.value = false
      }
    }
  }

  async function loadMoreTracks() {
    if (loading.value || loadingMore.value || !hasMore.value) return
    const seq = loadSeq
    const nextPage = page.value + 1
    loadingMore.value = true
    try {
      const qs = buildFilterParams()
      qs.set('page', String(nextPage))
      qs.set('page_size', String(pageSize.value))
      const data = await apiRequest<{ items: Track[]; total: number }>(`/files/list?${qs}`)
      if (seq !== loadSeq) return
      if (data.items.length === 0) {
        total.value = tracks.value.length
        return
      }
      const seen = new Set(tracks.value.map((t) => t.id))
      const newItems = data.items.filter((t) => !seen.has(t.id))
      tracks.value = [...tracks.value, ...newItems]
      page.value = nextPage
      total.value = data.total
    } finally {
      if (seq === loadSeq) {
        loadingMore.value = false
      }
    }
  }

  async function selectAllMatching() {
    if (total.value === 0) {
      checkedIds.value = []
      return
    }
    if (!hasMore.value && tracks.value.length > 0) {
      checkedIds.value = tracks.value.map((t) => t.id)
      return
    }
    const seq = loadSeq
    selectingAll.value = true
    try {
      const qs = buildFilterParams()
      const data = await apiRequest<{ ids: string[]; total: number }>(`/files/ids?${qs}`)
      if (seq !== loadSeq) return
      checkedIds.value = data.ids
      total.value = data.total
    } finally {
      selectingAll.value = false
    }
  }

  function clearChecked() {
    checkedIds.value = []
  }

  async function selectTrack(id: string | null) {
    selectedTrackId.value = id
    if (!id) {
      selectedTrackDetail.value = null
      return
    }
    const detail = await apiRequest<Track>(`/tracks/${id}`)
    selectedTrackDetail.value = detail
  }

  async function refreshAll() {
    await Promise.all([loadTree(), loadTracks(true)])
    if (selectedTrackId.value) {
      try {
        await selectTrack(selectedTrackId.value)
      } catch {
        selectedTrackId.value = null
        selectedTrackDetail.value = null
      }
    }
    coverBust.value = Date.now()
  }

  async function triggerScan(force = false) {
    const res = await apiRequest<{ task_id: string }>('/files/scan', {
      method: 'POST',
      body: JSON.stringify({ force }),
    })
    return res.task_id
  }

  return {
    tree,
    stats,
    tracks,
    total,
    loading,
    loadingMore,
    selectingAll,
    hasMore,
    selectedTrackId,
    selectedTrackDetail,
    checkedIds,
    folder,
    search,
    filterType,
    sortBy,
    sortDir,
    page,
    pageSize,
    coverBust,
    loadTree,
    loadTracks,
    loadMoreTracks,
    selectAllMatching,
    clearChecked,
    selectTrack,
    refreshAll,
    triggerScan,
  }
})
