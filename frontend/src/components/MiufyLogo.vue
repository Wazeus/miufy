<script setup lang="ts">
const iconUrl = `${import.meta.env.BASE_URL}favicon.svg`
</script>

<template>
  <img
    :src="iconUrl"
    alt="Miufy"
    draggable="false"
    class="rounded-[23.5%] select-none shrink-0"
  />
</template>
