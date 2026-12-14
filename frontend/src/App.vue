<script setup lang="ts">
import { computed } from 'vue'
import { darkTheme, zhCN, dateZhCN, type GlobalThemeOverrides } from 'naive-ui'
import { useThemeStore } from '@/stores/theme'

const themeStore = useThemeStore()
const naiveTheme = computed(() => (themeStore.isDark ? darkTheme : null))

const themeOverrides = computed<GlobalThemeOverrides>(() => {
  const p = themeStore.preset
  return {
    common: {
      fontFamily:
        '"MiSans", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
      primaryColor: p.accent,
      primaryColorHover: p.accentHover,
      primaryColorPressed: p.accentPressed,
      primaryColorSuppl: p.accent,
      bodyColor: p.bodyBg,
      cardColor: p.cardBg,
      modalColor: p.modalBg,
      popoverColor: p.popoverBg,
      tableColor: p.cardBg,
      inputColor: p.inputBg,
      borderColor: p.borderColor,
      dividerColor: p.borderColor,
      textColorBase: p.textColor,
      textColor1: p.textColor,
      textColor2: p.textColor2,
      textColor3: p.textColor3,
      borderRadius: '10px',
      borderRadiusSmall: '8px',
    },
    Button: {
      textColorPrimary: p.accentInk,
      textColorHoverPrimary: p.accentInk,
      textColorPressedPrimary: p.accentInk,
      textColorFocusPrimary: p.accentInk,
      borderRadiusSmall: '9px',
      borderRadiusTiny: '7px',
      borderRadiusMedium: '10px',
    },
    Card: {
      borderRadius: '16px',
    },
    Dialog: {
      borderRadius: '16px',
    },
    Tabs: {
      tabTextColorActiveLine: p.accent,
      tabTextColorHoverLine: p.accent,
      barColor: p.accent,
    },
    Checkbox: {
      checkMarkColor: p.accentInk,
    },
    Switch: {
      railColorActive: p.accent,
      railHeightSmall: '20px',
      railWidthSmall: '38px',
      buttonHeightSmall: '16px',
      buttonWidthSmall: '16px',
      railHeightMedium: '24px',
      railWidthMedium: '44px',
      buttonHeightMedium: '20px',
      buttonWidthMedium: '20px',
    },
  }
})
</script>

<template>
  <n-config-provider
    :theme="naiveTheme"
    :theme-overrides="themeOverrides"
    :locale="zhCN"
    :date-locale="dateZhCN"
    class="h-full"
  >
    <n-loading-bar-provider>
      <n-dialog-provider>
        <n-message-provider>
          <router-view />
        </n-message-provider>
      </n-dialog-provider>
    </n-loading-bar-provider>
  </n-config-provider>
</template>
