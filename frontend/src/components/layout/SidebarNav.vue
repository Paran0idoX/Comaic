<script setup lang="ts">
import {
  ChatLineRound,
  Collection,
  Expand,
  Fold,
  MagicStick,
  Picture,
  Setting,
  Tickets,
} from '@element-plus/icons-vue'
import { storeToRefs } from 'pinia'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import logoUrl from '@/assets/logo/logo.svg'
import { buildSettingsLocation, buildWorkflowLocation } from '@/components/layout/shellNavigation'
import { useProjectContextStore } from '@/stores/projectContext'

const props = withDefaults(
  defineProps<{
    collapsed?: boolean
    inDrawer?: boolean
  }>(),
  {
    collapsed: false,
    inDrawer: false,
  },
)

const emit = defineEmits<{
  'toggle-collapse': []
  navigate: []
}>()

const route = useRoute()
const { t } = useI18n()
const projectContext = useProjectContextStore()
const { selectedProjectId, selectedProjectLastScriptId } = storeToRefs(projectContext)

type WorkflowStep = {
  code: string
  path: string
  labelKey: string
  icon: Component
}

const workflowSteps: WorkflowStep[] = [
  { code: '01', path: '/outline', labelKey: 'nav.outline', icon: ChatLineRound },
  { code: '02', path: '/scripts', labelKey: 'nav.scripts', icon: Tickets },
  { code: '03', path: '/visual-settings', labelKey: 'nav.visualSettings', icon: Collection },
  { code: '04', path: '/image-specs', labelKey: 'nav.imageSpecs', icon: MagicStick },
  { code: '05', path: '/image-generation', labelKey: 'nav.imageGeneration', icon: Picture },
]

const isCollapsed = computed(() => !props.inDrawer && props.collapsed)

const isActivePath = (path: string) => route.path === path

const stepLocation = (path: string) =>
  buildWorkflowLocation(path, selectedProjectId.value, selectedProjectLastScriptId.value)

const settingsLocation = computed(() => buildSettingsLocation(route.path, route.fullPath))

// 工作流 01–05 共用左侧 3px 渐变指示条：仅在工作流步骤之间切换时滑移，从设置页切回时原地渐显。
const stepItemRefs = ref<(HTMLElement | null)[]>([])
const activeStepIndex = computed(() => workflowSteps.findIndex((step) => isActivePath(step.path)))
const indicatorTop = ref(11)
const indicatorHeight = ref(26)
const indicatorReady = ref(false)
const indicatorSnapping = ref(false)
let indicatorFrameId: number | null = null

const setStepItemRef = (el: unknown, index: number) => {
  stepItemRefs.value[index] = el instanceof HTMLElement ? el : null
}

const measureActiveIndicator = (index: number) => {
  if (index < 0) return
  const itemEl = stepItemRefs.value[index]
  if (itemEl && itemEl.offsetHeight > 0) {
    // 激活卡片有 1px 边框且伪元素上下各缩进 6px，此处保持像素级一致。
    indicatorTop.value = itemEl.offsetTop + 7
    indicatorHeight.value = Math.max(16, itemEl.offsetHeight - 14)
    return
  }
  indicatorTop.value = 11 + index * 44
  indicatorHeight.value = 26
}

const scheduleIndicatorReady = () => {
  if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
    indicatorReady.value = true
    indicatorSnapping.value = false
    return
  }
  if (indicatorFrameId !== null) {
    window.cancelAnimationFrame(indicatorFrameId)
  }
  indicatorFrameId = window.requestAnimationFrame(() => {
    indicatorFrameId = null
    indicatorReady.value = true
    indicatorSnapping.value = false
  })
}

const indicatorStyle = computed(() => ({
  transform: `translateY(${indicatorTop.value}px)`,
  height: `${indicatorHeight.value}px`,
}))

onMounted(() => {
  measureActiveIndicator(activeStepIndex.value)
  scheduleIndicatorReady()
})

watch(activeStepIndex, async (nextIdx, prevIdx) => {
  if (nextIdx < 0) return
  const enteringFromOutside = prevIdx < 0
  if (enteringFromOutside) {
    indicatorSnapping.value = true
  }
  await nextTick()
  measureActiveIndicator(nextIdx)
  if (enteringFromOutside) {
    scheduleIndicatorReady()
  }
})

watch(isCollapsed, async () => {
  await nextTick()
  measureActiveIndicator(activeStepIndex.value)
})

onBeforeUnmount(() => {
  if (indicatorFrameId !== null && typeof window !== 'undefined') {
    window.cancelAnimationFrame(indicatorFrameId)
    indicatorFrameId = null
  }
})
</script>

<template>
  <nav
    class="sidebar-nav"
    :class="{ 'is-collapsed': isCollapsed, 'is-drawer': inDrawer }"
    :aria-label="t('shell.primaryNav')"
  >
    <div class="sidebar-nav__brand">
      <div class="sidebar-nav__identity">
        <img class="sidebar-nav__mark" :src="logoUrl" :alt="t('app.productName')" />
        <div v-if="!isCollapsed" class="sidebar-nav__brand-text">
          <strong class="sidebar-nav__name">{{ t('app.productName') }}</strong>
          <span class="sidebar-nav__subtitle">{{ t('app.productSubtitle') }}</span>
        </div>
      </div>

      <el-tooltip
        v-if="!inDrawer"
        :content="isCollapsed ? t('shell.expandSidebar') : t('shell.collapseSidebar')"
        placement="right"
        :show-after="180"
      >
        <button
          type="button"
          class="sidebar-nav__collapse-btn"
          :aria-label="isCollapsed ? t('shell.expandSidebar') : t('shell.collapseSidebar')"
          :aria-expanded="!isCollapsed"
          @click="emit('toggle-collapse')"
        >
          <el-icon class="sidebar-nav__icon" aria-hidden="true">
            <Expand v-if="isCollapsed" />
            <Fold v-else />
          </el-icon>
        </button>
      </el-tooltip>
    </div>

    <div class="sidebar-nav__list-wrap">
      <span
        aria-hidden="true"
        class="sidebar-nav__active-indicator"
        :class="{
          'is-visible': activeStepIndex >= 0,
          'is-ready': indicatorReady,
          'is-snapping': indicatorSnapping,
        }"
        :style="indicatorStyle"
      />
      <ol class="sidebar-nav__list">
        <li
          v-for="(step, idx) in workflowSteps"
          :key="step.path"
          :ref="(el) => setStepItemRef(el, idx)"
          class="sidebar-nav__item"
        >
          <el-tooltip
            :content="`${step.code} ${t(step.labelKey)}`"
            placement="right"
            :disabled="!isCollapsed"
            :show-after="220"
            :hide-after="0"
          >
            <RouterLink
              :to="stepLocation(step.path)"
              class="sidebar-nav__link"
              :class="{ 'is-active': isActivePath(step.path) }"
              :aria-current="isActivePath(step.path) ? 'page' : undefined"
              :aria-label="isCollapsed ? `${step.code} ${t(step.labelKey)}` : undefined"
              @click="
                (event: MouseEvent) => {
                  ;(event.currentTarget as HTMLElement | null)?.blur?.()
                  emit('navigate')
                }
              "
            >
              <el-icon class="sidebar-nav__icon" aria-hidden="true">
                <component :is="step.icon" />
              </el-icon>
              <span v-if="!isCollapsed" class="sidebar-nav__code tabular">{{ step.code }}</span>
              <span v-if="!isCollapsed" class="sidebar-nav__label">{{ t(step.labelKey) }}</span>
            </RouterLink>
          </el-tooltip>
        </li>
      </ol>
    </div>

    <div class="sidebar-nav__footer">
      <el-tooltip
        :content="t('nav.settings')"
        placement="right"
        :disabled="!isCollapsed"
        :show-after="180"
      >
        <RouterLink
          :to="settingsLocation"
          class="sidebar-nav__link"
          :class="{ 'is-active': isActivePath('/settings') }"
          :aria-current="isActivePath('/settings') ? 'page' : undefined"
          :aria-label="isCollapsed ? t('nav.settings') : undefined"
          @click="emit('navigate')"
        >
          <el-icon class="sidebar-nav__icon" aria-hidden="true">
            <Setting />
          </el-icon>
          <span v-if="!isCollapsed" class="sidebar-nav__label">{{ t('nav.settings') }}</span>
        </RouterLink>
      </el-tooltip>
    </div>
  </nav>
</template>

<style scoped>
.sidebar-nav {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  padding: 14px 10px 12px;
  background: var(--c-rail-bg);
  color: var(--c-ink-secondary);
}

.sidebar-nav__brand {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 44px;
  padding: 2px 4px 14px 8px;
  margin-bottom: 6px;
  border-bottom: 1px solid var(--c-rail-border);
}

.sidebar-nav__identity {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.sidebar-nav.is-collapsed .sidebar-nav__brand {
  flex-direction: column;
  justify-content: center;
  gap: 10px;
  padding-inline: 0;
}

.sidebar-nav__mark {
  width: 28px;
  height: 28px;
  flex: 0 0 auto;
  object-fit: contain;
}

.sidebar-nav__brand-text {
  min-width: 0;
}

.sidebar-nav__name,
.sidebar-nav__subtitle {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar-nav__name {
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 700;
  line-height: 1.25;
  letter-spacing: -0.01em;
}

.sidebar-nav__subtitle {
  margin-top: 2px;
  color: var(--c-ink-muted);
  font-size: 11px;
  line-height: 1.2;
}

.sidebar-nav__list-wrap {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
}

/* 工作流 01–05 共用的 3px 品牌渐变指示条（预算内渐变），随选中步骤平滑滑移。 */
.sidebar-nav__active-indicator {
  position: absolute;
  top: 0;
  left: 1px;
  z-index: 2;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: var(--c-brand-gradient);
  opacity: 0;
  pointer-events: none;
}

.sidebar-nav__active-indicator.is-visible {
  opacity: 1;
}

.sidebar-nav__active-indicator.is-ready {
  transition:
    transform 160ms cubic-bezier(0.22, 1, 0.36, 1),
    height 160ms ease,
    opacity 140ms ease;
}

.sidebar-nav__active-indicator.is-snapping {
  transition: opacity 140ms ease;
}

.sidebar-nav__list {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 4px 0;
  list-style: none;
}

.sidebar-nav__item {
  min-width: 0;
}

.sidebar-nav__link {
  position: relative;
  display: flex;
  align-items: center;
  gap: 9px;
  min-height: 40px;
  padding: 0 10px 0 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.sidebar-nav.is-collapsed .sidebar-nav__link {
  justify-content: center;
  padding: 0;
}

.sidebar-nav__link:hover {
  background: rgba(255, 255, 255, 0.62);
  color: var(--c-ink-primary);
}

/* 激活导航项：纯白卡片 + 品牌深蓝文字；系统设置项因位于页脚独立区域，保留伪元素 3px 竖条。 */
.sidebar-nav__link.is-active {
  border-color: var(--c-rail-border);
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.sidebar-nav__footer .sidebar-nav__link.is-active::before {
  content: '';
  position: absolute;
  top: 6px;
  bottom: 6px;
  left: 0;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: var(--c-brand-gradient);
}

.sidebar-nav__icon {
  flex: 0 0 auto;
  font-size: 16px;
  color: currentColor;
}

.sidebar-nav__code {
  flex: 0 0 auto;
  color: var(--c-ink-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.sidebar-nav__link.is-active .sidebar-nav__code {
  color: var(--c-accent-text);
}

.sidebar-nav__label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar-nav__footer {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 10px;
  margin-top: 10px;
  border-top: 1px solid var(--c-rail-border);
}

.sidebar-nav__collapse-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--c-ink-muted);
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.sidebar-nav.is-collapsed .sidebar-nav__collapse-btn {
  width: 32px;
  height: 32px;
}

.sidebar-nav__collapse-btn:hover {
  border-color: var(--c-rail-border);
  background: rgba(255, 255, 255, 0.72);
  color: var(--c-ink-primary);
}
</style>
