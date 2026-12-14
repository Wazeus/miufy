<script setup lang="ts">
import { ref } from 'vue'
import { ChevronRight, ChevronDown, Folder, Music } from '@/components/icons'
import type { FolderNode } from '@/types'

const props = defineProps<{
  node: FolderNode
  selectedKey: string
  depth?: number
}>()

const emit = defineEmits<{
  (e: 'select', key: string): void
}>()

const expanded = ref((props.depth ?? 0) < 1)

function toggleOrSelect() {
  emit('select', props.node.key)
  if (props.node.children.length > 0) {
    expanded.value = !expanded.value
  }
}
</script>

<template>
  <div>
    <button
      type="button"
      class="w-full flex items-center gap-1.5 px-2 py-1.5 rounded-md text-left text-xs transition-colors truncate"
      :style="{ paddingLeft: `${(depth ?? 0) * 12 + 8}px` }"
      :class="
        selectedKey === node.key
          ? 'bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
          : 'hover:bg-[var(--panel-subtle)]'
      "
      @click="toggleOrSelect"
    >
      <span class="w-3.5 h-3.5 shrink-0 flex items-center justify-center opacity-70">
        <template v-if="node.children.length > 0">
          <ChevronDown v-if="expanded" class="w-3.5 h-3.5" />
          <ChevronRight v-else class="w-3.5 h-3.5" />
        </template>
      </span>
      <Music v-if="node.key === ''" class="w-3.5 h-3.5 shrink-0 opacity-75" />
      <Folder v-else class="w-3.5 h-3.5 shrink-0 opacity-75" />
      <span class="flex-1 truncate">{{ node.label }}</span>
      <span class="text-[11px] opacity-55 shrink-0 tabular-nums">{{ node.count }}</span>
    </button>

    <div v-if="expanded && node.children.length > 0">
      <FolderTree
        v-for="child in node.children"
        :key="child.key"
        :node="child"
        :selected-key="selectedKey"
        :depth="(depth ?? 0) + 1"
        @select="(k) => emit('select', k)"
      />
    </div>
  </div>
</template>
