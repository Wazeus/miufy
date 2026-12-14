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

const username = ref('admin')
const password = ref('')
const confirm = ref('')
const loading = ref(false)

async function submit() {
  if (!username.value.trim()) {
    message.warning('请输入管理员用户名')
    return
  }
  if (password.value.length < 6) {
    message.warning('密码长度至少 6 位')
    return
  }
  if (password.value !== confirm.value) {
    message.warning('两次输入的密码不一致')
    return
  }
  loading.value = true
  try {
    await auth.setup(username.value.trim(), password.value)
    message.success('管理员账号已初始化')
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
          <div class="font-semibold text-base">首次启动初始化</div>
          <div class="text-xs opacity-60">创建 Miufy 管理员账号</div>
        </div>
      </div>

      <n-form method="post" autocomplete="on" @submit.prevent="submit">
        <n-form-item label="管理员用户名">
          <n-input
            v-model:value="username"
            placeholder="例如 admin"
            :input-props="{ id: 'setup-username', name: 'username', autocomplete: 'username' }"
          />
        </n-form-item>
        <n-form-item label="设置密码（≥ 6 位）">
          <n-input
            v-model:value="password"
            type="password"
            show-password-on="click"
            :input-props="{ id: 'setup-password', name: 'new-password', autocomplete: 'new-password' }"
          />
        </n-form-item>
        <n-form-item label="确认密码">
          <n-input
            v-model:value="confirm"
            type="password"
            show-password-on="click"
            :input-props="{ id: 'setup-confirm-password', name: 'confirm-password', autocomplete: 'new-password' }"
            @keyup.enter="submit"
          />
        </n-form-item>
        <n-button type="primary" block :loading="loading" attr-type="submit">
          完成初始化并进入
        </n-button>
      </n-form>
    </div>
  </div>
</template>
