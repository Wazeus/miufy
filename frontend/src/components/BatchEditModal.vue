<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useMessage } from 'naive-ui'
import { apiRequest } from '@/api/client'

const props = defineProps<{
  show: boolean
  trackIds: string[]
}>()

const emit = defineEmits<{
  (e: 'update:show', val: boolean): void
  (e: 'saved'): void
}>()

const message = useMessage()
const saving = ref(false)
const mode = ref<'fill_missing' | 'overwrite_selected'>('overwrite_selected')
const form = reactive({
  artist: '',
  album_artist: '',
  album: '',
  date: '',
  genre: '',
  comment: '',
})

async function submit() {
  const fields: Record<string, string> = {}
  for (const [k, v] of Object.entries(form)) {
    if (v.trim()) fields[k] = v.trim()
  }
  if (Object.keys(fields).length === 0) {
    message.warning('请至少填写一个要修改的字段')
    return
  }
  saving.value = true
  try {
    const res = await apiRequest<{ updated: number; errors: unknown[] }>('/tracks/batch-edit', {
      method: 'POST',
      body: JSON.stringify({ track_ids: props.trackIds, fields, mode: mode.value }),
    })
    message.success(`已批量更新 ${res.updated} 首曲目`)
    emit('update:show', false)
    emit('saved')
  } catch (err) {
    message.error(String(err))
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    :title="`批量编辑标签（${trackIds.length} 首）`"
    class="w-[92vw] max-w-lg"
    @update:show="(v: boolean) => emit('update:show', v)"
  >
    <div class="space-y-3">
      <n-radio-group v-model:value="mode" size="small">
        <n-radio-button value="overwrite_selected">覆盖非空输入项</n-radio-button>
        <n-radio-button value="fill_missing">仅补全缺失字段</n-radio-button>
      </n-radio-group>
      <div class="text-xs opacity-60">留空的字段不会被修改。</div>
      <n-form size="small" label-placement="left" label-width="80">
        <n-form-item label="艺术家"><n-input v-model:value="form.artist" /></n-form-item>
        <n-form-item label="专辑艺术家"><n-input v-model:value="form.album_artist" /></n-form-item>
        <n-form-item label="专辑"><n-input v-model:value="form.album" /></n-form-item>
        <n-form-item label="日期/年份"><n-input v-model:value="form.date" /></n-form-item>
        <n-form-item label="流派"><n-input v-model:value="form.genre" /></n-form-item>
        <n-form-item label="备注"><n-input v-model:value="form.comment" /></n-form-item>
      </n-form>
    </div>
    <template #footer>
      <div class="flex justify-end gap-2">
        <n-button size="small" @click="emit('update:show', false)">取消</n-button>
        <n-button size="small" type="primary" :loading="saving" @click="submit">应用</n-button>
      </div>
    </template>
  </n-modal>
</template>
