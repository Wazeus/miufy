import { defineStore } from 'pinia'
import { ref } from 'vue'
import { apiRequest } from '@/api/client'

interface AuthMeResponse {
  authenticated: boolean
  auth_disabled: boolean
  needs_setup: boolean
  username: string | null
}

export const useAuthStore = defineStore('auth', () => {
  const checked = ref(false)
  const authenticated = ref(false)
  const authDisabled = ref(false)
  const needsSetup = ref(false)
  const username = ref<string | null>(null)

  async function fetchMe(force = false) {
    if (checked.value && !force) return
    const data = await apiRequest<AuthMeResponse>('/auth/me')
    authenticated.value = data.authenticated
    authDisabled.value = data.auth_disabled
    needsSetup.value = data.needs_setup
    username.value = data.username
    checked.value = true
  }

  async function setup(user: string, password: string) {
    const res = await apiRequest<{ ok: boolean; username: string }>('/auth/setup', {
      method: 'POST',
      body: JSON.stringify({ username: user, password }),
    })
    authenticated.value = true
    needsSetup.value = false
    username.value = res.username
    checked.value = true
  }

  async function login(user: string, password: string) {
    const res = await apiRequest<{ ok: boolean; username: string }>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username: user, password }),
    })
    authenticated.value = true
    username.value = res.username
    checked.value = true
  }

  async function logout() {
    await apiRequest('/auth/logout', { method: 'POST' })
    authenticated.value = false
    username.value = null
  }

  return { checked, authenticated, authDisabled, needsSetup, username, fetchMe, setup, login, logout }
})
