<script setup lang="ts">
import { ref, watch } from 'vue'
import { useMessage } from 'naive-ui'
import { ArrowRight, AlertTriangle } from '@/components/icons'
import { apiRequest } from '@/api/client'
import type { OrganizePreviewItem } from '@/types'

const props = defineProps<{
  show: boolean
  trackIds: string[]
}>()

const emit = defineEmits<{
  (e: 'update:show', val: boolean): void
  (e: 'executed'): void
}>()

const message = useMessage()
const loading = ref(false)
const executing = ref(false)
const items = ref<OrganizePreviewItem[]>([])
const template = ref('')

watch(
  () => props.show,
  async (v) => {
    if (!v || props.trackIds.length === 0) return
    loading.value = true
    try {
      const res = await apiRequest<{ items: OrganizePreviewItem[]; template: string }>('/organize/preview', {
        method: 'POST',
        body: JSON.stringify({ track_ids: props.trackIds }),
      })
      items.value = res.items
      template.value = res.template
    } catch (err) {
      message.error(String(err))
    } finally {
      loading.value = false
    }
  },
)

async function execute() {
  executing.value = true
  try {
    await apiRequest('/organize/execute', {
      method: 'POST',
      body: JSON.stringify({ track_ids: props.trackIds, write_sidecars: true }),
    })
    message.success('已提交批量整理任务')
    emit('update:show', false)
    emit('executed')
  } catch (err) {
    message.error(String(err))
  } finally {
    executing.value = false
  }
}
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    title="目录整理预览（Dry-Run）"
    class="w-[92vw] max-w-3xl"
    @update:show="(v: boolean) => emit('update:show', v)"
  >
    <div class="text-xs opacity-70 mb-3">
      当前模板：<code class="px-1.5 py-0.5 rounded bg-slate-500/15">{{ template }}</code>
    </div>

    <div v-if="loading" class="py-8 text-center text-sm opacity-60">正在生成预览...</div>
    <div v-else class="max-h-80 overflow-y-auto miufy-scrollbar space-y-2 pr-1">
      <div
        v-for="it in items"
        :key="it.track_id"
        class="p-2.5 rounded-lg border text-xs space-y-1"
        :class="it.conflict ? 'border-amber-500/60 bg-amber-500/5' : 'border-slate-500/20'"
      >
        <div class="flex items-center justify-between font-medium">
          <span>{{ it.artist }} - {{ it.title }}</span>
          <span v-if="it.conflict" class="text-amber-500 flex items-center gap-1">
            <AlertTriangle class="w-3.5 h-3.5" />目标路径冲突
          </span>
          <span v-else-if="!it.will_move" class="opacity-50">已在目标位置</span>
          <span v-else style="color: var(--ok)">将移动</span>
        </div>
        <div class="opacity-65 break-all">{{ it.old_path }}</div>
        <div v-if="it.will_move" class="flex items-start gap-1 break-all" style="color: var(--ok)">
          <ArrowRight class="w-3.5 h-3.5 shrink-0 mt-0.5" />
          <span>{{ it.new_path }}</span>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <n-button size="small" @click="emit('update:show', false)">取消</n-button>
        <n-button
          size="small"
          type="primary"
          :loading="executing"
          :disabled="items.filter((i) => i.will_move && !i.conflict).length === 0"
          @click="execute"
        >
          确认执行整理
        </n-button>
      </div>
    </template>
  </n-modal>
</template>
