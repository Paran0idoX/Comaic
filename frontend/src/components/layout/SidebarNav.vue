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
import { computed, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import logoUrl from '@/assets/logo/logo.svg'
import {
  buildSettingsLocation,
  buildWorkflowLocation,
} from '@/components/layout/shellNavigation'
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
const { selectedProjectId, selectedProjectLastScriptTaskId } = storeToRefs(projectContext)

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
  buildWorkflowLocation(path, selectedProjectId.value, selectedProjectLastScriptTaskId.value)

const settingsLocation = computed(() => buildSettingsLocation(route.path, route.fullPath))
</script>

<template>
  <nav
    class="sidebar-nav"
    :class="{ 'is-collapsed': isCollapsed, 'is-drawer': inDrawer }"
    :aria-label="t('shell.primaryNav')"
  >
    <div class="sidebar-nav__brand">
      <div class="sidebar-nav__identity">
        <img
          class="sidebar-nav__mark"
          :src="logoUrl"
          :alt="t('app.productName')"
        />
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

    <ol class="sidebar-nav__list">
      <li v-for="step in workflowSteps" :key="step.path" class="sidebar-nav__item">
        <el-tooltip
          :content="`${step.code} ${t(step.labelKey)}`"
          placement="right"
          :disabled="!isCollapsed"
          :show-after="180"
        >
          <RouterLink
            :to="stepLocation(step.path)"
            class="sidebar-nav__link"
            :class="{ 'is-active': isActivePath(step.path) }"
            :aria-current="isActivePath(step.path) ? 'page' : undefined"
            :aria-label="isCollapsed ? `${step.code} ${t(step.labelKey)}` : undefined"
            @click="emit('navigate')"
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

/* 激活导航项：纯白卡片 + 品牌深蓝文字 + 左侧 3px 品牌渐变竖条（预算内渐变）。 */
.sidebar-nav__link.is-active {
  border-color: var(--c-rail-border);
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.sidebar-nav__link.is-active::before {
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
