<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { useThemeStore } from '@/stores/theme'
import MiufyLogo from '@/components/MiufyLogo.vue'

const router = useRouter()
const message = useMessage()
const auth = useAuthStore()
const theme = useThemeStore()

const username = ref('')
const password = ref('')
const loading = ref(false)

async function submit() {
  if (!username.value.trim() || !password.value) {
    message.warning('请输入用户名和密码')
    return
  }
  loading.value = true
  try {
    await auth.login(username.value.trim(), password.value)
    router.push('/')
  } catch (err) {
    message.error(String(err))
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="min-h-full flex items-center justify-center p-4 tf-canvas">
    <div class="w-full max-w-sm tf-surface p-6">
      <div class="flex items-center gap-3 mb-6">
        <MiufyLogo class="w-10 h-10 shadow-sm" />
        <div>
          <div class="font-semibold text-base">登录 Miufy</div>
          <div class="text-xs opacity-60">在线音乐标签刮削与整理器</div>
        </div>
      </div>

      <n-form method="post" autocomplete="on" @submit.prevent="submit">
        <n-form-item label="管理员账号">
          <n-input
            v-model:value="username"
            placeholder="请输入用户名"
            autofocus
            :input-props="{ id: 'username', name: 'username', autocomplete: 'username' }"
          />
        </n-form-item>
        <n-form-item label="密码">
          <n-input
            v-model:value="password"
            type="password"
            show-password-on="click"
            placeholder="请输入密码"
            :input-props="{ id: 'password', name: 'password', autocomplete: 'current-password' }"
            @keyup.enter="submit"
          />
        </n-form-item>
        <n-button type="primary" block :loading="loading" attr-type="submit">
          登录
        </n-button>
      </n-form>
    </div>
  </div>
</template>
