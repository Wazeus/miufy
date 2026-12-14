import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { setUnauthorizedHandler } from '@/api/client'
import MainLayout from '@/layouts/MainLayout.vue'
import LoginView from '@/views/LoginView.vue'
import SetupView from '@/views/SetupView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'
import ReviewsView from '@/views/ReviewsView.vue'
import TasksView from '@/views/TasksView.vue'
import SettingsView from '@/views/SettingsView.vue'
import ToolboxView from '@/views/ToolboxView.vue'
import HistoryView from '@/views/HistoryView.vue'
import TrashView from '@/views/TrashView.vue'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
    { path: '/setup', name: 'setup', component: SetupView, meta: { public: true } },
    {
      path: '/',
      component: MainLayout,
      children: [
        { path: '', name: 'workbench', component: WorkbenchView },
        { path: 'reviews', name: 'reviews', component: ReviewsView },
        { path: 'toolbox', name: 'toolbox', component: ToolboxView },
        { path: 'tasks', name: 'tasks', component: TasksView },
        { path: 'history', name: 'history', component: HistoryView },
        { path: 'trash', name: 'trash', component: TrashView },
        { path: 'settings', name: 'settings', component: SettingsView },
      ],
    },
  ],
})

setUnauthorizedHandler(() => {
  const auth = useAuthStore()
  if (!auth.authDisabled) {
    auth.authenticated = false
    if (router.currentRoute.value.name !== 'login' && router.currentRoute.value.name !== 'setup') {
      router.push('/login')
    }
  }
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  try {
    await auth.fetchMe()
  } catch {
    return true
  }

  if (auth.needsSetup && to.name !== 'setup') {
    return { name: 'setup' }
  }
  if (!auth.needsSetup && to.name === 'setup') {
    return auth.authenticated ? { name: 'workbench' } : { name: 'login' }
  }
  if (!to.meta.public && !auth.authenticated) {
    return { name: 'login' }
  }
  if (to.name === 'login' && auth.authenticated) {
    return { name: 'workbench' }
  }
  return true
})

export default router
