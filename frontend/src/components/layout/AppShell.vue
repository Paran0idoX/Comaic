<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import DrawingPicker from '@/components/layout/DrawingPicker.vue'
import SidebarNav from '@/components/layout/SidebarNav.vue'
import TopBar from '@/components/layout/TopBar.vue'
import { isScriptRoute } from '@/components/layout/shellNavigation'
import { useProjectContextStore } from '@/stores/projectContext'
import { positiveId } from '@/utils/workspaceActivity'

const route = useRoute()
const router = useRouter()
const { locale, t } = useI18n()
const projectContext = useProjectContextStore()

// 懒加载路由顶栏细进度条：仅当导航超过 120ms 时浮现，避免本机秒切闪动。
const ROUTE_BAR_DELAY_MS = 120
const ROUTE_BAR_ADVANCE_MS = 240
const ROUTE_BAR_FINISH_MS = 180

const routeBarVisible = ref(false)
const routeBarFinishing = ref(false)
const routeBarScale = ref(0)

let routeNavigationPending = false
let routeBarShowTimer: ReturnType<typeof globalThis.setTimeout> | null = null
let routeBarAdvanceTimer: ReturnType<typeof globalThis.setTimeout> | null = null
let routeBarHideTimer: ReturnType<typeof globalThis.setTimeout> | null = null

const clearRouteBarTimers = () => {
  if (routeBarShowTimer !== null) {
    globalThis.clearTimeout(routeBarShowTimer)
    routeBarShowTimer = null
  }
  if (routeBarAdvanceTimer !== null) {
    globalThis.clearTimeout(routeBarAdvanceTimer)
    routeBarAdvanceTimer = null
  }
  if (routeBarHideTimer !== null) {
    globalThis.clearTimeout(routeBarHideTimer)
    routeBarHideTimer = null
  }
}

const startRouteProgress = () => {
  routeNavigationPending = true
  clearRouteBarTimers()
  if (routeBarFinishing.value) {
    routeBarFinishing.value = false
    routeBarVisible.value = false
    routeBarScale.value = 0
  }
  routeBarShowTimer = globalThis.setTimeout(() => {
    routeBarShowTimer = null
    if (!routeNavigationPending) return
    routeBarFinishing.value = false
    routeBarVisible.value = true
    routeBarScale.value = 0.32
    routeBarAdvanceTimer = globalThis.setTimeout(() => {
      routeBarAdvanceTimer = null
      if (!routeNavigationPending) return
      routeBarScale.value = 0.82
    }, ROUTE_BAR_ADVANCE_MS)
  }, ROUTE_BAR_DELAY_MS)
}

const finishRouteProgress = () => {
  if (!routeNavigationPending) return
  routeNavigationPending = false
  clearRouteBarTimers()
  if (!routeBarVisible.value) return
  routeBarScale.value = 1
  routeBarFinishing.value = true
  routeBarHideTimer = globalThis.setTimeout(() => {
    routeBarHideTimer = null
    routeBarVisible.value = false
    routeBarFinishing.value = false
    routeBarScale.value = 0
  }, ROUTE_BAR_FINISH_MS)
}

const removeBeforeEach =
  typeof router?.beforeEach === 'function'
    ? router.beforeEach((to, from) => {
        if (to.path === from.path) return
        if (Array.isArray(from.matched) && from.matched.length === 0) return
        startRouteProgress()
      })
    : null

const removeAfterEach =
  typeof router?.afterEach === 'function'
    ? router.afterEach(() => {
        finishRouteProgress()
      })
    : null

const removeOnError =
  typeof router?.onError === 'function'
    ? router.onError(() => {
        finishRouteProgress()
      })
    : null

onScopeDispose(() => {
  removeBeforeEach?.()
  removeAfterEach?.()
  removeOnError?.()
  routeNavigationPending = false
  clearRouteBarTimers()
})

// 路由 meta 中的标题用于顶部栏渲染页面唯一 <h1>。
const drawingKey = ref<string | null>(
  ['/image-specs', '/visual-settings', '/image-generation'].includes(route.path) ? null : 'story',
)
const pageTitle = computed(() => t(String(route.meta.titleKey ?? 'routeTitles.outline')))

// 4 档断点响应：<768px 走顶栏抽屉；768-1279px（含 1024-1279px）默认折叠至 64px；>=1280px 默认展开 208px。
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
  mobileMedia = window.matchMedia('(max-width: 767.98px)')
  compactMedia = window.matchMedia('(min-width: 768px) and (max-width: 1279.98px)')
  syncViewportMedia()
  mobileMedia.addEventListener('change', syncViewportMedia)
  compactMedia.addEventListener('change', syncViewportMedia)
  window.addEventListener('resize', syncViewportMedia)
})

onBeforeUnmount(() => {
  mobileMedia?.removeEventListener('change', syncViewportMedia)
  compactMedia?.removeEventListener('change', syncViewportMedia)
  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', syncViewportMedia)
  }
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

// 仅在路由显式携带 project_id 与 script_id 时记录上下文，避免切换 selectedProjectId 时串写旧项目剧本。
watch(
  () => [route.path, route.query.project_id, route.query.script_id],
  ([path, rawProjectId, rawScriptId]) => {
    if (typeof path !== 'string' || !isScriptRoute(path)) return
    const projectId = positiveId(rawProjectId)
    const scriptId = positiveId(rawScriptId)
    if (projectId !== null && scriptId !== null) {
      projectContext.setLastScriptId(projectId, scriptId)
    }
  },
  { immediate: true },
)
</script>

<template>
  <div class="app-shell">
    <a href="#main-content" class="skip-link">{{ t('shell.skipToContent') }}</a>

    <aside v-if="!isMobile" class="app-shell__aside" :style="{ width: asideWidth }">
      <SidebarNav :collapsed="railCollapsed" @toggle-collapse="toggleRailCollapse" />
    </aside>

    <div class="app-shell__main">
      <div class="app-shell__header">
        <TopBar
          :title="pageTitle"
          :show-menu-button="isMobile"
          @open-menu="mobileDrawerOpen = true"
        />
        <DrawingPicker @ready="(key) => (drawingKey = key)" />
        <div
          class="app-shell__route-bar"
          :class="{
            'is-visible': routeBarVisible,
            'is-finishing': routeBarFinishing,
          }"
          aria-hidden="true"
        >
          <span
            class="app-shell__route-bar-fill"
            :style="{ transform: `scaleX(${routeBarScale})` }"
          />
        </div>
      </div>

      <!-- 不使用 KeepAlive：后台长任务与进度重放统一交由 stores/jobs + useJob 接管。 -->
      <main id="main-content" tabindex="-1" class="app-shell__content">
        <RouterView v-slot="{ Component, route: currentRoute }">
          <Transition name="workspace-route" mode="out-in">
            <component
              :is="Component"
              v-if="
                Component &&
                drawingKey &&
                (['/image-generation', '/image-specs', '/visual-settings'].includes(
                  currentRoute.path,
                )
                  ? drawingKey !== 'story'
                  : drawingKey === 'story')
              "
              :key="currentRoute.path + drawingKey"
            />
            <div
              v-else-if="
                Component &&
                ['/image-generation', '/image-specs', '/visual-settings'].includes(
                  currentRoute.path,
                ) &&
                !drawingKey
              "
              key="drawing-loading"
              class="app-shell__loading sheet"
              aria-busy="true"
            >
              <el-skeleton :rows="6" animated />
            </div>
          </Transition>
        </RouterView>
      </main>
    </div>

    <el-drawer
      v-if="isMobile"
      v-model="mobileDrawerOpen"
      direction="ltr"
      size="260px"
      :with-header="false"
      append-to-body
      destroy-on-close
      class="app-shell__mobile-drawer"
      :aria-label="t('shell.primaryNav')"
    >
      <SidebarNav :collapsed="false" in-drawer @navigate="mobileDrawerOpen = false" />
    </el-drawer>
  </div>
</template>

<style scoped>
.app-shell {
  display: flex;
  min-height: 100dvh;
  overflow-x: clip;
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

/* 懒加载路由顶栏细进度条：仅在导航超过 120ms 时显示，纯 transform/opacity 合成。 */
.app-shell__route-bar {
  position: absolute;
  right: 0;
  bottom: -1px;
  left: 0;
  z-index: 2;
  height: 2px;
  overflow: hidden;
  opacity: 0;
  pointer-events: none;
  transition: opacity 140ms ease;
}

.app-shell__route-bar.is-visible {
  opacity: 1;
}

.app-shell__route-bar.is-finishing {
  opacity: 0;
  transition: opacity 180ms ease-out;
}

.app-shell__route-bar-fill {
  display: block;
  width: 100%;
  height: 100%;
  background: var(--c-brand-gradient-h);
  transform-origin: left center;
  transition: transform 240ms cubic-bezier(0.22, 1, 0.36, 1);
}

/* 路由主视口切换：退场快切、进场轻落，稳态无 transform 残留以免破坏子元素 position: sticky。 */
.workspace-route-leave-active {
  transition: opacity 75ms ease-in;
}

.workspace-route-enter-active {
  transition:
    opacity 150ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 150ms cubic-bezier(0.22, 1, 0.36, 1);
}

.workspace-route-enter-from {
  opacity: 0;
  transform: translateY(4px);
}

.workspace-route-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .workspace-route-enter-from {
    transform: none;
  }
}

.app-shell__content {
  width: 100%;
  max-width: var(--workspace-max-width);
  min-width: 0;
  margin: 0 auto;
  padding: 16px 20px 28px;
}

.app-shell__loading {
  padding: 24px;
}

.app-shell__content:focus {
  outline: none;
}

@media (max-width: 1023.98px) {
  .app-shell__content {
    padding: 16px;
  }
}

@media (max-width: 767.98px) {
  .app-shell__aside {
    display: none;
  }

  .app-shell__header {
    height: auto;
    min-height: var(--topbar-height);
  }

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
