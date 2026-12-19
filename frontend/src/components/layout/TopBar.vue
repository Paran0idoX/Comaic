<script setup lang="ts">
import { Bell, Clock, Delete, EditPen, Expand, Plus, Warning } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type SelectInstance } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { createProject, deleteProject, updateProject, type Project } from '@/api/projects'
import JobActivityDrawer from '@/components/jobs/JobActivityDrawer.vue'
import { summarizeActivityPill } from '@/components/jobs/jobUi'
import { buildProjectSwitchQuery } from '@/components/layout/shellNavigation'
import { setLocale, type SupportedLocale } from '@/i18n'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { positiveId } from '@/utils/workspaceActivity'

withDefaults(
  defineProps<{
    title: string
    showMenuButton?: boolean
  }>(),
  {
    showMenuButton: false,
  },
)

const emit = defineEmits<{
  'open-menu': []
}>()

const { locale, t } = useI18n()
const router = useRouter()
const route = useRoute()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const projectContext = useProjectContextStore()
const { projects, selectedProjectId, loadingProjects } = storeToRefs(projectContext)

const activityDrawerVisible = ref(false)
const projectSelect = ref<SelectInstance>()
const projectDialogVisible = ref(false)
const projectDialogMode = ref<'create' | 'edit'>('create')
const editingProject = ref<Project | null>(null)
const projectTitleInput = ref('')
const savingProject = ref(false)
const deletingProjectId = ref<number | null>(null)

let lastFocusRefreshAt = 0
const FOCUS_REFRESH_THROTTLE_MS = 2000

const switchProject = async (projectId: number | null) => {
  const rememberedScriptId = projectContext.getLastScriptId(projectId)
  const query = buildProjectSwitchQuery(
    route.path,
    route.query as Record<string, unknown>,
    projectId,
    rememberedScriptId,
  )
  await router.replace({ query })
  selectedProjectId.value = projectId
}

const refreshProjects = async (force = false) => {
  try {
    await projectContext.refreshProjects({ force })
  } catch {
    ElMessage.error(t('projects.loadError'))
  }
}

const openCreateProjectDialog = () => {
  projectSelect.value?.blur()
  projectDialogMode.value = 'create'
  editingProject.value = null
  projectTitleInput.value = ''
  projectDialogVisible.value = true
}

const openEditProjectDialog = (project: Project) => {
  projectSelect.value?.blur()
  projectDialogMode.value = 'edit'
  editingProject.value = project
  projectTitleInput.value = project.title
  projectDialogVisible.value = true
}

const handleProjectCreated = async (project: Project) => {
  await router.push({ path: '/outline', query: { project_id: String(project.id) } })
  selectedProjectId.value = project.id
}

const handleProjectDeleted = async (deletedProjectId: number) => {
  const routeProjectId = positiveId(route.query.project_id)
  if (
    routeProjectId === deletedProjectId ||
    selectedProjectId.value === null ||
    (routeProjectId !== null && routeProjectId !== selectedProjectId.value)
  ) {
    await switchProject(selectedProjectId.value)
  }
}

const submitProjectDialog = async () => {
  const title = projectTitleInput.value.trim()
  if (!title || savingProject.value) return
  savingProject.value = true
  try {
    if (projectDialogMode.value === 'create') {
      const created = await createProject({ title })
      await projectContext.refreshProjects({ force: true })
      projectDialogVisible.value = false
      ElMessage.success(t('projects.createSuccess'))
      await handleProjectCreated(created)
    } else if (editingProject.value) {
      await updateProject(editingProject.value.id, { title })
      await projectContext.refreshProjects({ force: true })
      projectDialogVisible.value = false
      ElMessage.success(t('projects.updateSuccess'))
    }
  } catch {
    ElMessage.error(t('projects.saveError'))
  } finally {
    savingProject.value = false
  }
}

const handleDeleteProjectRow = async (project: Project) => {
  projectSelect.value?.blur()
  if (deletingProjectId.value !== null) return
  try {
    await ElMessageBox.confirm(
      t('projects.deleteConfirm', { title: project.title }),
      t('projects.deleteDialogTitle'),
      {
        type: 'warning',
        confirmButtonText: t('projects.delete'),
        cancelButtonText: t('projects.cancel'),
      },
    )
  } catch {
    return
  }
  deletingProjectId.value = project.id
  try {
    await deleteProject(project.id)
    projectContext.clearLastScriptId(project.id)
    await projectContext.refreshProjects({ force: true })
    ElMessage.success(t('projects.deleteSuccess'))
    await handleProjectDeleted(project.id)
  } catch {
    ElMessage.error(t('projects.deleteError'))
  } finally {
    deletingProjectId.value = null
  }
}

watch(
  () => route.query.project_id,
  (value) => {
    const id = positiveId(value)
    if (id) selectedProjectId.value = id
  },
  { immediate: true },
)

watch(selectedProjectId, (projectId) => {
  if (projectId !== null) {
    void jobsStore.fetchActiveJobs({ projectId }).catch(() => undefined)
  }
})

const refreshOnFocus = () => {
  const now = Date.now()
  if (now - lastFocusRefreshAt < FOCUS_REFRESH_THROTTLE_MS) return
  lastFocusRefreshAt = now
  void refreshProjects()
  void activityCenter.refreshActivities()
}

onMounted(() => {
  void refreshProjects()
  void activityCenter.refreshActivities()
  window.addEventListener('focus', refreshOnFocus)
})

onBeforeUnmount(() => {
  window.removeEventListener('focus', refreshOnFocus)
})

const currentLocale = computed({
  get: () => locale.value as SupportedLocale,
  set: (value: SupportedLocale) => setLocale(value),
})

// 避免项目列表尚未返回时在下拉框中短暂显示裸数字 ID。
const displayedProjectId = computed<number | null>(() => {
  const id = selectedProjectId.value
  if (id === null) return null
  return projects.value.some((project) => project.id === id) ? id : null
})

// 系统设置为全局配置，顶栏隐藏当前项目选择器并显示全局作用域胶囊，避免误解为仅作用于单个项目。
const isSettingsRoute = computed(() => route.path === '/settings')

const pillSummary = computed(() => summarizeActivityPill(activityCenter.activities))

const jobPillLabel = computed(() => {
  const summary = pillSummary.value
  if (summary.mode === 'running') {
    return summary.queued > 0
      ? t('shell.tasksActive', { count: summary.active })
      : t('shell.tasksRunning', { count: summary.running })
  }
  if (summary.mode === 'queued') {
    return t('shell.tasksQueued', { count: summary.queued })
  }
  if (summary.mode === 'attention') {
    return t('shell.tasksAttention', { count: summary.attention })
  }
  return t('shell.tasksIdle')
})

const jobPillCompactCount = computed<number | null>(() => {
  const summary = pillSummary.value
  if (summary.mode === 'running') {
    return summary.queued > 0 ? summary.active : summary.running
  }
  if (summary.mode === 'queued') {
    return summary.queued
  }
  if (summary.mode === 'attention') {
    return summary.attention
  }
  return null
})
</script>

<template>
  <header class="top-bar">
    <div class="top-bar__inner">
      <div class="top-bar__left">
        <button
          v-if="showMenuButton"
          type="button"
          class="top-bar__menu-btn"
          :aria-label="t('shell.openMenu')"
          @click="emit('open-menu')"
        >
          <el-icon aria-hidden="true"><Expand /></el-icon>
        </button>

        <Transition name="topbar-title" mode="out-in">
          <h1 :key="title" class="top-bar__title">{{ title }}</h1>
        </Transition>

        <span
          v-if="isSettingsRoute"
          class="top-bar__global-scope"
          data-testid="topbar-global-scope"
        >
          {{ t('shell.globalSettingsScope') }}
        </span>

        <el-select
          v-else
          ref="projectSelect"
          :model-value="displayedProjectId"
          :loading="loadingProjects"
          filterable
          size="default"
          class="top-bar__project"
          :aria-label="t('ux.currentProject')"
          :placeholder="t('outline.projectPlaceholder')"
          @change="switchProject"
          @visible-change="(open: boolean) => open && refreshProjects()"
        >
          <el-option
            v-for="project in projects"
            :key="project.id"
            :label="project.title"
            :value="project.id"
          >
            <div class="select-option-row">
              <span class="select-option-row__label">{{ project.title }}</span>
              <span class="select-option-row__actions" @click.stop>
                <button
                  type="button"
                  class="select-option-row__btn"
                  :disabled="deletingProjectId === project.id"
                  :title="t('projects.rename')"
                  :aria-label="`${t('projects.rename')} ${project.title}`"
                  @click.stop="openEditProjectDialog(project)"
                >
                  <el-icon aria-hidden="true"><EditPen /></el-icon>
                </button>
                <button
                  type="button"
                  class="select-option-row__btn select-option-row__btn--danger"
                  :disabled="deletingProjectId === project.id"
                  :title="t('projects.delete')"
                  :aria-label="`${t('projects.delete')} ${project.title}`"
                  @click.stop="handleDeleteProjectRow(project)"
                >
                  <el-icon aria-hidden="true"><Delete /></el-icon>
                </button>
              </span>
            </div>
          </el-option>
          <template #footer>
            <el-button
              text
              type="primary"
              class="top-bar__manage-trigger"
              :icon="Plus"
              @click="openCreateProjectDialog"
            >
              {{ t('projects.create') }}
            </el-button>
          </template>
          <template #empty>
            <div class="top-bar__empty-select">
              {{ projects.length === 0 ? t('projects.emptyDescription') : t('projects.noMatches') }}
            </div>
          </template>
        </el-select>
      </div>

      <div class="top-bar__right">
        <button
          type="button"
          class="job-pill"
          :class="`job-pill--${pillSummary.mode}`"
          :aria-label="`${t('activityCenter.title')} · ${jobPillLabel}`"
          @click="activityDrawerVisible = true"
        >
          <span v-if="pillSummary.mode === 'running'" class="job-pill__dot" aria-hidden="true" />
          <el-icon
            v-else-if="pillSummary.mode === 'queued'"
            class="job-pill__icon"
            aria-hidden="true"
          >
            <Clock />
          </el-icon>
          <el-icon
            v-else-if="pillSummary.mode === 'attention'"
            class="job-pill__icon"
            aria-hidden="true"
          >
            <Warning />
          </el-icon>
          <el-icon v-else class="job-pill__icon" aria-hidden="true">
            <Bell />
          </el-icon>
          <span class="job-pill__text tabular">{{ jobPillLabel }}</span>
          <span
            v-if="jobPillCompactCount !== null"
            class="job-pill__compact-count tabular"
            aria-hidden="true"
          >
            {{ jobPillCompactCount }}
          </span>
        </button>

        <div class="locale-switch" role="group" :aria-label="t('shell.languageSwitch')">
          <button
            type="button"
            class="locale-switch__btn"
            :class="{ 'is-active': currentLocale === 'zh' }"
            :aria-pressed="currentLocale === 'zh'"
            @click="currentLocale = 'zh'"
          >
            中
          </button>
          <button
            type="button"
            class="locale-switch__btn"
            :class="{ 'is-active': currentLocale === 'en' }"
            :aria-pressed="currentLocale === 'en'"
            @click="currentLocale = 'en'"
          >
            EN
          </button>
        </div>
      </div>
    </div>

    <JobActivityDrawer v-model="activityDrawerVisible" />

    <el-dialog
      v-model="projectDialogVisible"
      append-to-body
      destroy-on-close
      :title="projectDialogMode === 'create' ? t('projects.dialogTitle') : t('projects.editDialogTitle')"
      width="min(440px, 92vw)"
    >
      <el-form label-position="top" @submit.prevent="submitProjectDialog">
        <el-form-item :label="t('projects.projectName')" required>
          <el-input
            v-model="projectTitleInput"
            :placeholder="t('projects.projectNamePlaceholder')"
            autofocus
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="projectDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="savingProject"
          :disabled="!projectTitleInput.trim()"
          @click="submitProjectDialog"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>
  </header>
</template>

<style scoped>
.top-bar {
  display: flex;
  align-items: center;
  height: var(--topbar-height);
  background: var(--c-surface);
}

.top-bar__inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  max-width: var(--workspace-max-width);
  min-width: 0;
  height: 100%;
  margin: 0 auto;
  padding: 0 20px;
}

.top-bar__left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  flex-shrink: 1;
}

.top-bar__menu-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  flex: 0 0 auto;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 16px;
  cursor: pointer;
}

.top-bar__menu-btn:hover {
  border-color: var(--c-border-strong);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
}

/* TopBar 承载全页唯一 <h1>：18px / 600。 */
.top-bar__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 18px;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.01em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 顶栏标题切换与主视口节奏同步：轻淡微移，不抢占操作注意力。 */
.topbar-title-leave-active {
  transition: opacity 60ms ease-in;
}

.topbar-title-enter-active {
  transition:
    opacity 120ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 120ms cubic-bezier(0.22, 1, 0.36, 1);
}

.topbar-title-enter-from {
  opacity: 0;
  transform: translateY(2px);
}

.topbar-title-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .topbar-title-enter-from {
    transform: none;
  }
}

.top-bar__project {
  width: clamp(168px, 18vw, 260px);
  flex: 0 1 auto;
  min-width: 132px;
}

.top-bar__global-scope {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  flex-shrink: 0;
}

.top-bar__manage-trigger {
  width: 100%;
  justify-content: flex-start;
}

.top-bar__empty-select {
  padding: 10px 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  text-align: center;
}

.top-bar__right {
  display: flex;
  align-items: center;
  flex-shrink: 0;
  gap: 10px;
}

/* 后台任务聚合胶囊（不使用红色 el-badge）。 */
.job-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 32px;
  padding: 0 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.job-pill:hover {
  border-color: var(--c-border-strong);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
}

.job-pill--running {
  border-color: var(--c-job-running-border);
  background: var(--c-job-running-bg);
  color: var(--c-job-running-fg);
  font-weight: 600;
}

.job-pill--running:hover {
  border-color: var(--c-accent);
  background: #e1ecff;
  color: var(--c-job-running-fg);
}

.job-pill--queued {
  border-color: var(--c-job-queued-border);
  background: var(--c-job-queued-bg);
  color: var(--c-job-queued-fg);
  font-weight: 600;
}

.job-pill--attention {
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-weight: 600;
}

.job-pill__dot {
  width: 8px;
  height: 8px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--c-accent);
  animation: topbar-dot-pulse 1.6s ease-in-out infinite;
}

@keyframes topbar-dot-pulse {
  0%,
  100% {
    opacity: 1;
    box-shadow: 0 0 0 0 rgba(23, 109, 255, 0.36);
  }
  50% {
    opacity: 0.72;
    box-shadow: 0 0 0 4px rgba(23, 109, 255, 0);
  }
}

@media (prefers-reduced-motion: reduce) {
  .job-pill__dot {
    animation: none;
    box-shadow: none;
    opacity: 1;
  }
}

.job-pill__icon {
  font-size: 16px;
  color: currentColor;
}

.job-pill__compact-count {
  display: none;
}

.locale-switch {
  display: inline-flex;
  align-items: center;
  height: 32px;
  padding: 2px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.locale-switch__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 30px;
  height: 26px;
  padding: 0 7px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    color 140ms ease;
}

.locale-switch__btn:hover {
  color: var(--c-ink-primary);
}

.locale-switch__btn.is-active {
  background: var(--c-surface);
  color: var(--c-ink-primary);
  box-shadow: var(--shadow-sheet);
}

@media (max-width: 1279.98px) {
  .top-bar__inner {
    gap: 10px;
    padding: 0 16px;
  }

  .top-bar__project {
    width: clamp(148px, 18vw, 200px);
  }
}

@media (max-width: 767.98px) {
  .top-bar {
    height: auto;
    min-height: var(--topbar-height);
  }

  .top-bar__inner {
    flex-wrap: wrap;
    gap: 6px;
    padding: 8px 12px;
  }

  .top-bar__left {
    gap: 6px;
    flex: 1 1 auto;
    min-width: 0;
  }

  .top-bar__title {
    flex: 0 1 auto;
    min-width: 0;
    font-size: 15px;
  }

  .top-bar__project {
    width: auto;
    flex: 1 1 116px;
    min-width: 88px;
    max-width: 160px;
  }

  .top-bar__global-scope {
    display: none;
  }

  .top-bar__right {
    gap: 6px;
    margin-left: auto;
  }

  .job-pill {
    gap: 5px;
    padding: 0 9px;
  }

  .job-pill__text {
    display: none;
  }

  .job-pill__compact-count {
    display: inline;
  }
}
</style>
