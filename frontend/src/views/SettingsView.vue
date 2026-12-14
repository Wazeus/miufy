<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useDialog, useMessage } from 'naive-ui'
import { Save, Wifi, Bot, LogOut, User, ShieldAlert } from '@/components/icons'
import { apiRequest } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useSettingsStore } from '@/stores/settings'
import { useThemeStore } from '@/stores/theme'
import type { RuntimeSettings } from '@/types'

type SettingsTab = 'organize' | 'watcher' | 'sources' | 'llm' | 'appearance' | 'account'

const TAB_STORAGE_KEY = 'miufy_settings_tab'
const VALID_TABS: SettingsTab[] = ['organize', 'watcher', 'sources', 'llm', 'appearance', 'account']

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const settings = useSettingsStore()
const theme = useThemeStore()
const message = useMessage()
const dialog = useDialog()

function loadInitialTab(): SettingsTab {
  const q = String(route.query.tab || '')
  if (VALID_TABS.includes(q as SettingsTab)) return q as SettingsTab
  try {
    const saved = sessionStorage.getItem(TAB_STORAGE_KEY)
    if (saved && VALID_TABS.includes(saved as SettingsTab)) return saved as SettingsTab
  } catch {
    // ignore
  }
  return 'organize'
}

const activeTab = ref<SettingsTab>(loadInitialTab())

watch(activeTab, (tab) => {
  try {
    sessionStorage.setItem(TAB_STORAGE_KEY, tab)
  } catch {
    // ignore
  }
})

const form = ref<RuntimeSettings | null>(null)
const testingSource = ref<string | null>(null)
const testingLlm = ref(false)
const excludeDirsText = ref('')
const excludeGlobsText = ref('')
const extraWatchDirsText = ref('')

const canSave = computed(() =>
  ['organize', 'watcher', 'sources', 'llm'].includes(activeTab.value),
)

const railGroups = computed(() => {
  const anySourceOn = Boolean(form.value?.sources?.some((s) => s.enabled))
  const hasLlmKey = Boolean(form.value?.llm_api_key)
  return [
    {
      title: '曲库与整理',
      items: [
        { key: 'organize' as SettingsTab, label: '目录与附属文件', dot: null as boolean | null },
        { key: 'watcher' as SettingsTab, label: '自动监听与分流', dot: form.value ? form.value.watcher_enabled : null },
      ],
    },
    {
      title: '刮削引擎',
      items: [
        { key: 'sources' as SettingsTab, label: '多源刮削器', dot: form.value ? anySourceOn : null },
        { key: 'llm' as SettingsTab, label: 'AI 辅助刮削', dot: form.value ? hasLlmKey : null },
      ],
    },
    {
      title: '外观与账号',
      items: [
        { key: 'appearance' as SettingsTab, label: '外观', dot: null as boolean | null },
        { key: 'account' as SettingsTab, label: '我的账号', dot: auth.authenticated },
      ],
    },
  ]
})

const flatTabs = computed(() => railGroups.value.flatMap((g) => g.items))

const llmPresets = [
  { label: 'DeepSeek', baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
  { label: 'OpenAI', baseUrl: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
  { label: '通义千问', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
  { label: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4-flash' },
  { label: '硅基流动', baseUrl: 'https://api.siliconflow.cn/v1', model: 'Qwen/Qwen2.5-7B-Instruct' },
  { label: 'Gemini', baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai', model: 'gemini-2.5-flash' },
]

function applyLlmPreset(preset: { baseUrl: string; model: string }) {
  if (!form.value) return
  form.value.llm_base_url = preset.baseUrl
  form.value.llm_model = preset.model
}

async function testLlm() {
  if (!form.value) return
  testingLlm.value = true
  try {
    const res = await apiRequest<{ ok: boolean; detail: string }>('/settings/llm/test', {
      method: 'POST',
      body: JSON.stringify({
        base_url: form.value.llm_base_url,
        api_key: form.value.llm_api_key,
        model: form.value.llm_model,
        proxy: form.value.llm_proxy,
        timeout_sec: form.value.llm_timeout_sec,
      }),
    })
    if (res.ok) message.success(res.detail)
    else message.error(res.detail)
  } catch (err) {
    message.error(String(err))
  } finally {
    testingLlm.value = false
  }
}

const pwForm = reactive({ current: '', next: '' })
const changingPw = ref(false)

const templatePreview = computed(() => {
  const tpl = form.value?.organize_template || '{album_artist}/[{year}] {album}/{track} - {title}.{ext}'
  return tpl
    .replaceAll('{artist}', '周杰伦; 费玉清')
    .replaceAll('{album_artist}', '周杰伦')
    .replaceAll('{album}', '范特西')
    .replaceAll('{title}', '爱在西元前')
    .replaceAll('{year}', '2001')
    .replaceAll('{disc}', '1')
    .replaceAll('{track}', '01')
    .replaceAll('{ext}', 'flac')
})

async function init() {
  await settings.load()
  if (settings.config) {
    form.value = JSON.parse(JSON.stringify(settings.config))
    excludeDirsText.value = (form.value?.exclude_dirs || []).join('\n')
    excludeGlobsText.value = (form.value?.exclude_globs || []).join('\n')
    extraWatchDirsText.value = (form.value?.extra_watch_dirs || []).join('\n')
  }
}

async function save() {
  if (!form.value) return
  form.value.exclude_dirs = excludeDirsText.value
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean)
  form.value.exclude_globs = excludeGlobsText.value
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean)
  form.value.extra_watch_dirs = extraWatchDirsText.value
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean)

  try {
    const saved = await settings.save(form.value)
    form.value = JSON.parse(JSON.stringify(saved))
    message.success('设置已保存并热重启监听服务')
  } catch (err) {
    message.error(String(err))
  }
}

async function testSource(name: string) {
  testingSource.value = name
  try {
    const res = await apiRequest<{ ok: boolean; detail: string }>(`/settings/sources/${name}/test`, {
      method: 'POST',
    })
    if (res.ok) message.success(`${name}: ${res.detail}`)
    else message.error(`${name}: ${res.detail}`)
  } catch (err) {
    message.error(String(err))
  } finally {
    testingSource.value = null
  }
}

async function updatePassword() {
  if (!pwForm.current || pwForm.next.length < 6) {
    message.warning('请输入当前密码与至少 6 位的新密码')
    return
  }
  changingPw.value = true
  try {
    await apiRequest('/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ current_password: pwForm.current, new_password: pwForm.next }),
    })
    message.success('密码已更新')
    pwForm.current = ''
    pwForm.next = ''
  } catch (err) {
    message.error(String(err))
  } finally {
    changingPw.value = false
  }
}

function confirmLogout() {
  dialog.warning({
    title: '确认退出登录？',
    content: '退出后需要重新输入管理员账号和密码。',
    positiveText: '退出登录',
    negativeText: '取消',
    onPositiveClick: async () => {
      await auth.logout()
      router.push('/login')
    },
  })
}

onMounted(() => {
  void init()
})
</script>

<template>
  <div v-if="!form && canSave" class="p-6 text-sm opacity-60">正在加载设置...</div>

  <div v-else class="h-full overflow-y-auto miufy-scrollbar px-4 md:px-8 py-6 md:py-8">
    <div class="max-w-5xl mx-auto space-y-6 pb-12">
      <!-- Page Title & Save Action -->
      <div class="flex flex-wrap items-end justify-between gap-3">
        <h1 class="text-2xl font-semibold tracking-tight" style="color: var(--ink-bright)">
          设置
        </h1>
        <div v-if="canSave" class="flex items-center gap-3">
          <span class="hidden sm:inline text-xs" style="color: var(--ink-3)">
            修改保存后会自动应用并重启目录监听
          </span>
          <n-button type="primary" size="small" :loading="settings.saving" @click="save">
            <template #icon><Save class="w-3.5 h-3.5" /></template>
            保存设置
          </n-button>
        </div>
      </div>

      <!-- Mobile Horizontal Pill Rail -->
      <div class="flex md:hidden gap-1 overflow-x-auto no-scrollbar p-1 rounded-xl tf-seg-track">
        <button
          v-for="item in flatTabs"
          :key="item.key"
          type="button"
          class="px-3 py-1.5 rounded-lg text-xs whitespace-nowrap tf-seg-btn shrink-0"
          :class="activeTab === item.key ? 'tf-seg-btn-active' : ''"
          @click="activeTab = item.key"
        >
          {{ item.label }}
        </button>
      </div>

      <!-- Desktop Two-Column Layout -->
      <div class="flex flex-col md:flex-row gap-6 md:gap-10 items-start">
        <!-- TrackFerry-style Left Tag Rail -->
        <aside class="hidden md:block w-44 shrink-0 sticky top-4 space-y-5">
          <div v-for="group in railGroups" :key="group.title">
            <div class="px-3 mb-1.5 text-[11px] font-medium" style="color: var(--ink-3)">
              {{ group.title }}
            </div>
            <div class="border-l tf-line-soft space-y-0.5">
              <button
                v-for="item in group.items"
                :key="item.key"
                type="button"
                class="w-full flex items-center justify-between gap-2 pl-3 pr-2 py-1.5 text-[13px] text-left transition-colors -ml-px border-l-2"
                :style="{
                  borderLeftColor: activeTab === item.key ? 'var(--accent)' : 'transparent',
                  color: activeTab === item.key ? 'var(--ink-bright)' : 'var(--ink-2)',
                  fontWeight: activeTab === item.key ? 600 : 400,
                }"
                @click="activeTab = item.key"
              >
                <span class="truncate">{{ item.label }}</span>
                <span
                  v-if="item.dot !== null"
                  class="w-1.5 h-1.5 rounded-full shrink-0"
                  :style="{
                    background: item.dot ? 'var(--ok)' : 'var(--ink-3)',
                    opacity: item.dot ? 1 : 0.4,
                  }"
                />
              </button>
            </div>
          </div>
        </aside>

        <!-- Right Content Area -->
        <div class="flex-1 min-w-0 w-full space-y-4">
          <!-- Tab: Organize & Sidecars -->
          <section v-if="activeTab === 'organize' && form" class="tf-surface p-5 space-y-4">
            <div>
              <h2 class="font-semibold text-sm">目录整理模板与附属文件</h2>
              <p class="text-[11px] mt-0.5" style="color: var(--ink-3)">
                定义自动整理与手动整理时的目标路径命名规则及附属图片、歌词写入策略。
              </p>
            </div>
            <n-form size="small" label-placement="top">
              <n-form-item label="整理模板（变量：{artist} {album_artist} {album} {title} {year} {disc} {track} {ext}）">
                <n-input v-model:value="form.organize_template" />
              </n-form-item>
              <div class="text-xs mb-4" style="color: var(--ink-2)">
                预览：<code class="px-1.5 py-0.5 rounded tf-well">{{ templatePreview }}</code>
              </div>
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <n-checkbox v-model:checked="form.case_insensitive_dir_reuse">大小写目录复用（Beyond/BEYOND）</n-checkbox>
                <n-checkbox v-model:checked="form.write_sidecar_lrc">导出外置 .lrc 歌词</n-checkbox>
                <n-checkbox v-model:checked="form.write_album_cover_jpg">写入专辑 cover.jpg</n-checkbox>
                <n-checkbox v-model:checked="form.write_album_jpg">写入专辑 album.jpg</n-checkbox>
                <n-checkbox v-model:checked="form.write_artist_images">补全歌手图（artist/cover/folder）</n-checkbox>
                <n-checkbox v-model:checked="form.normalize_cover_to_jpeg">封面规范化为 JPEG</n-checkbox>
              </div>
            </n-form>
          </section>

          <!-- Tab: Auto-watch & Threshold -->
          <section v-if="activeTab === 'watcher' && form" class="tf-surface p-5 space-y-4">
            <div class="flex items-start justify-between gap-4">
              <div>
                <h2 class="font-semibold text-sm">自动监听与置信度分流</h2>
                <p class="text-[11px] mt-0.5" style="color: var(--ink-3)">
                  新文件入库后自动进行多源刮削，高置信度自动写入整理，低置信度或歧义进入「审核」。
                </p>
              </div>
              <div class="flex items-center gap-2 shrink-0 pt-0.5">
                <span class="text-xs whitespace-nowrap" style="color: var(--ink-2)">
                  {{ form.watcher_enabled ? '已启用' : '已停用' }}
                </span>
                <n-switch v-model:value="form.watcher_enabled" />
              </div>
            </div>
            <div class="flex flex-wrap items-center gap-6">
              <n-checkbox v-model:checked="form.watch_music_root">监听主音乐目录（/music 原地整理）</n-checkbox>
              <n-checkbox v-model:checked="form.bilingual_lyrics">外语歌默认合并双语歌词</n-checkbox>
            </div>

            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <n-form-item label="自动整理阈值（0–100）" label-placement="top">
                <n-input-number v-model:value="form.confidence_threshold" :min="0" :max="100" class="w-full" />
              </n-form-item>
              <n-form-item label="自动写入模式" label-placement="top">
                <n-select
                  v-model:value="form.auto_write_mode"
                  :options="[
                    { label: '智能补全（推荐）', value: 'fill_missing' },
                    { label: '全量覆盖', value: 'overwrite_all' },
                  ]"
                />
              </n-form-item>
              <n-form-item label="写入稳定防抖（秒）" label-placement="top">
                <n-input-number v-model:value="form.watcher_debounce_sec" :min="0.5" :max="120" class="w-full" />
              </n-form-item>
              <n-form-item label="兜底轮询周期（秒）" label-placement="top">
                <n-input-number v-model:value="form.watcher_poll_interval_sec" :min="10" :max="86400" class="w-full" />
              </n-form-item>
            </div>

            <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
              <n-form-item label="排除目录（每行一个）" label-placement="top">
                <n-input v-model:value="excludeDirsText" type="textarea" :rows="4" class="font-mono text-xs" />
              </n-form-item>
              <n-form-item label="排除文件通配（每行一个）" label-placement="top">
                <n-input v-model:value="excludeGlobsText" type="textarea" :rows="4" class="font-mono text-xs" />
              </n-form-item>
              <n-form-item label="额外监听目录（每行一个）" label-placement="top">
                <n-input v-model:value="extraWatchDirsText" type="textarea" :rows="4" class="font-mono text-xs" placeholder="/inbox" />
              </n-form-item>
            </div>
          </section>

          <!-- Tab: Multi-source Scrapers -->
          <section v-if="activeTab === 'sources' && form" class="tf-surface p-5 space-y-4">
            <div class="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 class="font-semibold text-sm">多源刮削优先级与代理</h2>
                <p class="text-[11px] mt-0.5" style="color: var(--ink-3)">
                  优先级数字越小越优先（同分排序与多源字段融合顺序）；限流（QPS）为每秒最大请求数，MusicBrainz 建议 ≤ 1。
                </p>
              </div>
              <div class="flex flex-col sm:flex-row gap-2 w-full sm:w-auto">
                <n-input
                  v-model:value="form.acoustid_api_key"
                  size="small"
                  type="password"
                  show-password-on="click"
                  class="w-full sm:w-56"
                  placeholder="AcoustID API Key（可选）"
                  :input-props="{ autocomplete: 'off', name: 'acoustid-api-key' }"
                />
                <n-input v-model:value="form.global_proxy" size="small" class="w-full sm:w-56" placeholder="全局 HTTP 代理（可选）" />
              </div>
            </div>

            <div class="space-y-2">
              <div class="hidden md:grid md:grid-cols-[150px_84px_92px_1fr_1fr_76px] items-center gap-2 px-2.5 text-[11px] font-medium" style="color: var(--ink-3)">
                <span>数据源</span>
                <span title="数字越小越优先，影响同分排序与多源字段融合">优先级</span>
                <span title="每秒允许发起的最大请求数（QPS）">限流/秒</span>
                <span>独立代理</span>
                <span>Cookie</span>
                <span class="text-center">操作</span>
              </div>

              <div
                v-for="src in form.sources"
                :key="src.name"
                class="grid grid-cols-1 md:grid-cols-[150px_84px_92px_1fr_1fr_76px] items-center gap-2 p-2.5 rounded-xl border tf-line-soft"
              >
                <div class="flex items-center gap-2">
                  <n-switch v-model:value="src.enabled" size="small" />
                  <span class="text-xs font-medium">{{ src.display_name }}</span>
                </div>
                <div>
                  <span class="md:hidden text-[11px] opacity-65 block mb-0.5">优先级（越小越优先）</span>
                  <n-input-number v-model:value="src.priority" size="tiny" :min="1" :max="99" placeholder="优先级" title="优先级：数字越小越优先" />
                </div>
                <div>
                  <span class="md:hidden text-[11px] opacity-65 block mb-0.5">限流（次/秒 QPS）</span>
                  <n-input-number v-model:value="src.rate_limit_qps" size="tiny" :min="0.1" :max="20" :step="0.5" placeholder="QPS" title="限流：每秒最大请求数（QPS）" />
                </div>
                <n-input v-model:value="src.proxy" size="tiny" placeholder="独立代理（可选）" />
                <n-input
                  v-model:value="src.cookie"
                  size="tiny"
                  type="password"
                  show-password-on="click"
                  :disabled="['itunes', 'musicbrainz', 'lrclib'].includes(src.name)"
                  :placeholder="['itunes', 'musicbrainz', 'lrclib'].includes(src.name) ? '无需 Cookie' : 'Cookie（可选）'"
                  :input-props="{ autocomplete: 'off', name: `source-cookie-${src.name}` }"
                />
                <n-button size="tiny" :loading="testingSource === src.name" @click="testSource(src.name)">
                  <template #icon><Wifi class="w-3 h-3" /></template>
                  测试
                </n-button>
              </div>
            </div>
          </section>

          <!-- Tab: LLM Assisted Scraping -->
          <section v-if="activeTab === 'llm' && form" class="tf-surface p-5 space-y-4">
            <div class="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 class="font-semibold text-sm flex items-center gap-1.5">
                  <Bot class="w-4 h-4 tf-accent-text" />
                  大模型 AI 辅助刮削（OpenAI 兼容接口）
                </h2>
                <p class="text-[11px] mt-0.5" style="color: var(--ink-3)">
                  仅在「审核」或「手动刮削弹窗」中由人工点击触发，不会自动消耗 Token；AI 结果需人工确认后才写入文件。
                </p>
              </div>
              <n-button size="small" :loading="testingLlm" @click="testLlm">
                <template #icon><Wifi class="w-3.5 h-3.5" /></template>
                测试连接
              </n-button>
            </div>

            <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span class="mr-1" style="color: var(--ink-3)">快捷预设：</span>
              <n-button
                v-for="preset in llmPresets"
                :key="preset.label"
                size="tiny"
                secondary
                @click="applyLlmPreset(preset)"
              >
                {{ preset.label }}
              </n-button>
            </div>

            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <n-form-item label="API Base URL" label-placement="top">
                <n-input v-model:value="form.llm_base_url" size="small" placeholder="https://api.openai.com/v1" />
              </n-form-item>
              <n-form-item label="API Key（仅服务端加密保存与掩码回显）" label-placement="top">
                <n-input
                  v-model:value="form.llm_api_key"
                  size="small"
                  type="password"
                  show-password-on="click"
                  placeholder="sk-..."
                  :input-props="{ autocomplete: 'off', name: 'llm-api-key' }"
                />
              </n-form-item>
              <n-form-item label="模型名称" label-placement="top">
                <n-input v-model:value="form.llm_model" size="small" placeholder="gpt-4o-mini / deepseek-chat" />
              </n-form-item>
              <div class="grid grid-cols-[1fr_110px] gap-2">
                <n-form-item label="独立代理（可选，留空沿用全局代理）" label-placement="top">
                  <n-input v-model:value="form.llm_proxy" size="small" placeholder="http://127.0.0.1:7890" />
                </n-form-item>
                <n-form-item label="超时（秒）" label-placement="top">
                  <n-input-number v-model:value="form.llm_timeout_sec" size="small" :min="5" :max="120" class="w-full" />
                </n-form-item>
              </div>
            </div>

            <div class="border-t tf-line-soft pt-3 space-y-3">
              <div class="flex flex-wrap items-center gap-2">
                <n-switch v-model:value="form.llm_enable_tools" size="small" />
                <span class="text-xs font-medium">启用 AI 联网查证工具</span>
                <span class="text-[11px]" style="color: var(--ink-3)">（自主搜音乐源 + 网页/百科）</span>
              </div>

              <div v-if="form.llm_enable_tools" class="grid grid-cols-1 md:grid-cols-2 gap-3">
                <n-form-item label="网页/百科搜索源" label-placement="top">
                  <n-select
                    v-model:value="form.llm_web_search_provider"
                    size="small"
                    :options="[
                      { label: '内置免 Key（维基百科 中/英/日 + 百度百科）', value: 'builtin' },
                      { label: 'Tavily（需 API Key）', value: 'tavily' },
                      { label: '博查 Bocha AI（需 API Key）', value: 'bocha' },
                      { label: 'Serper / Google（需 API Key）', value: 'serper' },
                      { label: '自建 SearXNG（需实例地址）', value: 'searxng' },
                    ]"
                  />
                </n-form-item>
                <n-form-item
                  v-if="['tavily', 'bocha', 'serper'].includes(form.llm_web_search_provider)"
                  label="搜索 API Key"
                  label-placement="top"
                >
                  <n-input
                    v-model:value="form.llm_web_search_api_key"
                    size="small"
                    type="password"
                    show-password-on="click"
                    placeholder="填写搜索服务 API Key"
                    :input-props="{ autocomplete: 'off', name: 'llm-web-search-api-key' }"
                  />
                </n-form-item>
                <n-form-item
                  v-else-if="form.llm_web_search_provider === 'searxng'"
                  label="SearXNG 实例地址"
                  label-placement="top"
                >
                  <n-input
                    v-model:value="form.llm_web_search_url"
                    size="small"
                    placeholder="http://192.168.1.100:8080"
                  />
                </n-form-item>
              </div>
            </div>
          </section>

          <!-- Tab: Appearance (Day / Night Theme Presets) -->
          <section v-if="activeTab === 'appearance'" class="tf-surface p-5 space-y-4">
            <h2 class="font-semibold text-base" style="color: var(--ink-bright)">外观</h2>

            <div class="space-y-2">
              <div class="grid grid-cols-3 p-1 rounded-full tf-seg-track">
                <button
                  v-for="opt in [
                    { id: 'system' as const, label: '跟随系统' },
                    { id: 'light' as const, label: '浅色' },
                    { id: 'dark' as const, label: '深色' },
                  ]"
                  :key="opt.id"
                  type="button"
                  class="py-2 rounded-full text-sm transition-all cursor-pointer"
                  :style="{
                    background: theme.mode === opt.id ? 'var(--ink)' : 'transparent',
                    color: theme.mode === opt.id ? 'var(--bg)' : 'var(--ink-2)',
                    fontWeight: theme.mode === opt.id ? 600 : 400,
                  }"
                  @click="theme.setMode(opt.id)"
                >
                  {{ opt.label }}
                </button>
              </div>
              <div class="text-xs px-1" style="color: var(--ink-3)">
                {{ theme.modeLabel }} · 当前「{{ theme.preset.label }}」
              </div>
            </div>

            <div class="space-y-2.5 pt-1">
              <div class="text-xs font-medium px-0.5" style="color: var(--ink-3)">日间主题</div>
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <button
                  v-for="p in theme.lightPresets"
                  :key="p.id"
                  type="button"
                  class="flex items-center gap-3.5 px-4 py-3.5 rounded-2xl border-[1.5px] text-left transition-all cursor-pointer"
                  :style="{
                    borderColor: theme.lightPreset === p.id ? 'var(--accent)' : 'var(--line)',
                    background: theme.lightPreset === p.id ? 'var(--accent-soft)' : 'var(--panel-subtle)',
                  }"
                  @click="theme.setPreset(p.id)"
                >
                  <span class="flex items-center -space-x-1.5 shrink-0">
                    <span
                      v-for="(sw, idx) in p.swatches"
                      :key="idx"
                      class="w-4.5 h-4.5 rounded-full border border-black/15 shadow-sm"
                      :style="{ background: sw }"
                    />
                  </span>
                  <span class="flex-1 min-w-0">
                    <span class="block text-sm font-semibold leading-snug" style="color: var(--ink-bright)">
                      {{ p.label }}
                    </span>
                    <span class="block text-xs truncate mt-0.5" style="color: var(--ink-3)">
                      {{ p.note }}
                    </span>
                  </span>
                </button>
              </div>
            </div>

            <div class="space-y-2.5 pt-1">
              <div class="text-xs font-medium px-0.5" style="color: var(--ink-3)">夜间主题</div>
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <button
                  v-for="p in theme.darkPresets"
                  :key="p.id"
                  type="button"
                  class="flex items-center gap-3.5 px-4 py-3.5 rounded-2xl border-[1.5px] text-left transition-all cursor-pointer"
                  :style="{
                    borderColor: theme.darkPreset === p.id ? 'var(--accent)' : 'var(--line)',
                    background: theme.darkPreset === p.id ? 'var(--accent-soft)' : 'var(--panel-subtle)',
                  }"
                  @click="theme.setPreset(p.id)"
                >
                  <span class="flex items-center -space-x-1.5 shrink-0">
                    <span
                      v-for="(sw, idx) in p.swatches"
                      :key="idx"
                      class="w-4.5 h-4.5 rounded-full border border-black/15 shadow-sm"
                      :style="{ background: sw }"
                    />
                  </span>
                  <span class="flex-1 min-w-0">
                    <span class="block text-sm font-semibold leading-snug" style="color: var(--ink-bright)">
                      {{ p.label }}
                    </span>
                    <span class="block text-xs truncate mt-0.5" style="color: var(--ink-3)">
                      {{ p.note }}
                    </span>
                  </span>
                </button>
              </div>
            </div>
          </section>

          <!-- Tab: My Account -->
          <template v-if="activeTab === 'account'">
            <section class="tf-surface p-5 space-y-4">
              <div class="flex flex-wrap items-center justify-between gap-4">
                <div class="flex items-center gap-3.5">
                  <div
                    class="w-11 h-11 rounded-2xl flex items-center justify-center shrink-0"
                    style="background: var(--accent-soft); color: var(--accent)"
                  >
                    <User class="w-5 h-5" />
                  </div>
                  <div class="space-y-0.5">
                    <div class="flex items-center gap-2">
                      <span class="text-sm font-semibold">{{ auth.username || '管理员' }}</span>
                      <n-tag
                        v-if="auth.authDisabled"
                        size="tiny"
                        type="warning"
                        round
                        :bordered="false"
                      >
                        <template #icon><ShieldAlert class="w-3 h-3" /></template>
                        内网免密模式
                      </n-tag>
                      <n-tag v-else size="tiny" type="success" round :bordered="false">
                        已登录
                      </n-tag>
                    </div>
                    <div class="text-[11px]" style="color: var(--ink-3)">
                      {{ auth.authDisabled ? '当前处于内网免密模式，无需登录或退出。' : '当前使用密码会话访问 Miufy 管理后台。' }}
                    </div>
                  </div>
                </div>

                <n-button
                  v-if="!auth.authDisabled"
                  size="small"
                  type="error"
                  secondary
                  @click="confirmLogout"
                >
                  <template #icon><LogOut class="w-3.5 h-3.5" /></template>
                  退出登录
                </n-button>
              </div>
            </section>

            <section class="tf-surface p-5 space-y-3">
              <div>
                <h2 class="font-semibold text-sm">修改管理员密码</h2>
                <p class="text-[11px] mt-0.5" style="color: var(--ink-3)">
                  新密码长度至少 6 位，更新后立即生效。
                </p>
              </div>
              <div class="grid grid-cols-1 md:grid-cols-3 gap-2.5">
                <n-input
                  v-model:value="pwForm.current"
                  size="small"
                  type="password"
                  show-password-on="click"
                  placeholder="当前密码"
                  :input-props="{ name: 'current-password', autocomplete: 'current-password' }"
                />
                <n-input
                  v-model:value="pwForm.next"
                  size="small"
                  type="password"
                  show-password-on="click"
                  placeholder="新密码（≥ 6 位）"
                  :input-props="{ name: 'new-password', autocomplete: 'new-password' }"
                />
                <n-button size="small" :loading="changingPw" @click="updatePassword">更新密码</n-button>
              </div>
            </section>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>
