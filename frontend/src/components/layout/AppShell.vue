<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import SidebarNav from '@/components/layout/SidebarNav.vue'
import TopBar from '@/components/layout/TopBar.vue'
import { isScriptTaskRoute } from '@/components/layout/shellNavigation'
import { useProjectContextStore } from '@/stores/projectContext'
import { positiveId } from '@/utils/workspaceActivity'

const route = useRoute()
const { locale, t } = useI18n()
const projectContext = useProjectContextStore()
const { selectedProjectId } = storeToRefs(projectContext)

// 路由 meta 中的标题用于顶部栏渲染页面唯一 <h1>。
const pageTitle = computed(() => t(String(route.meta.titleKey ?? 'routeTitles.outline')))

// 4 档断点响应：<768px 走顶栏抽屉；768-1279px（含 1024-1279px）默认折叠至 64px；>=1280px 默认展开 236px。
const isMobile = ref(false)
const isCompactRail = ref(false)
const manualCollapsed = ref<boolean | null>(null)
const mobileDrawerOpen = ref(false)

const railCollapsed = computed(() =>
  manualCollapsed.value !== null ? manualCollapsed.value : isCompactRail.value,
)

const asideWidth = computed(() =>
  railCollapsed.value ? 'var(--rail-width-collapsed)' : 'var(--rail-width)',
)

const toggleRailCollapse = () => {
  manualCollapsed.value = !railCollapsed.value
}

let mobileMedia: MediaQueryList | null = null
let compactMedia: MediaQueryList | null = null

const syncViewportMedia = () => {
  if (!mobileMedia || !compactMedia) return
  const nextMobile = mobileMedia.matches
  const nextCompact = compactMedia.matches
  if (nextCompact !== isCompactRail.value) {
    // 跨过自动折叠断点时恢复默认响应行为，允许用户在新宽度重新切换。
    manualCollapsed.value = null
  }
  isMobile.value = nextMobile
  isCompactRail.value = nextCompact
  if (!nextMobile) {
    mobileDrawerOpen.value = false
  }
}

onMounted(() => {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
  mobileMedia = window.matchMedia('(max-width: 767px)')
  compactMedia = window.matchMedia('(min-width: 768px) and (max-width: 1279px)')
  syncViewportMedia()
  mobileMedia.addEventListener('change', syncViewportMedia)
  compactMedia.addEventListener('change', syncViewportMedia)
})

onBeforeUnmount(() => {
  mobileMedia?.removeEventListener('change', syncViewportMedia)
  compactMedia?.removeEventListener('change', syncViewportMedia)
})

// 同步 <html lang="zh-CN|en">，确保屏幕阅读器与浏览器排版语言一致。
watch(
  locale,
  (value) => {
    if (typeof document === 'undefined') return
    document.documentElement.lang = value === 'en' ? 'en' : 'zh-CN'
  },
  { immediate: true },
)

// 移动端导航切换后自动收起侧栏抽屉。
watch(
  () => route.fullPath,
  () => {
    mobileDrawerOpen.value = false
  },
)

// 记录用户在各脚本下游工作台最近操作的 script_task_id，跨页自动继承。
watch(
  () => [
    route.path,
    route.query.project_id,
    route.query.script_task_id,
    route.query.activity_legacy,
    selectedProjectId.value,
  ],
  ([path, rawProjectId, rawScriptTaskId, legacyFlag, currentProjectId]) => {
    if (typeof path !== 'string' || !isScriptTaskRoute(path)) return
    if (legacyFlag === '1') return
    const projectId = positiveId(rawProjectId) ?? positiveId(currentProjectId)
    const scriptTaskId = positiveId(rawScriptTaskId)
    if (projectId !== null && scriptTaskId !== null) {
      projectContext.setLastScriptTaskId(projectId, scriptTaskId)
    }
  },
  { immediate: true },
)
</script>

<template>
  <div class="app-shell">
    <a href="#main-content" class="skip-link">{{ t('shell.skipToContent') }}</a>

    <aside
      v-if="!isMobile"
      class="app-shell__aside"
      :style="{ width: asideWidth }"
    >
      <SidebarNav
        :collapsed="railCollapsed"
        @toggle-collapse="toggleRailCollapse"
      />
    </aside>

    <div class="app-shell__main">
      <div class="app-shell__header">
        <TopBar
          :title="pageTitle"
          :show-menu-button="isMobile"
          @open-menu="mobileDrawerOpen = true"
        />
      </div>

      <!-- 不使用 KeepAlive：后台长任务与进度重放统一交由 stores/jobs + useJob 接管。 -->
      <main id="main-content" tabindex="-1" class="app-shell__content">
        <RouterView />
      </main>
    </div>

    <el-drawer
      v-model="mobileDrawerOpen"
      direction="ltr"
      size="260px"
      :with-header="false"
      append-to-body
      class="app-shell__mobile-drawer"
      :aria-label="t('shell.primaryNav')"
    >
      <SidebarNav
        :collapsed="false"
        in-drawer
        @navigate="mobileDrawerOpen = false"
      />
    </el-drawer>
  </div>
</template>

<style scoped>
.app-shell {
  display: flex;
  min-height: 100dvh;
  background: var(--c-canvas);
}

.app-shell__aside {
  position: sticky;
  top: 0;
  height: 100dvh;
  flex: 0 0 auto;
  border-right: 1px solid var(--c-rail-border);
  background: var(--c-rail-bg);
  overflow-y: auto;
  overscroll-behavior: contain;
  transition: width 160ms ease;
}

.app-shell__main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
}

.app-shell__header {
  position: sticky;
  z-index: 20;
  top: 0;
  height: var(--topbar-height);
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface);
}

.app-shell__content {
  width: 100%;
  max-width: 1680px;
  min-width: 0;
  margin: 0 auto;
  padding: 20px 24px;
}

.app-shell__content:focus {
  outline: none;
}

@media (max-width: 1023px) {
  .app-shell__content {
    padding: 16px;
  }
}

@media (max-width: 767px) {
  .app-shell__content {
    padding: 12px;
  }
}
</style>

<style>
.app-shell__mobile-drawer .el-drawer__body {
  padding: 0;
  background: var(--c-rail-bg);
}
</style>
