<script setup lang="ts">
import { Check, Close, Delete, EditPen, Plus } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type InputInstance } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import { createProject, deleteProject, updateProject, type Project } from '@/api/projects'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useProjectContextStore } from '@/stores/projectContext'
import { formatLocalDateTime } from '@/utils/datetime'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  created: [project: Project]
  updated: [project: Project]
  deleted: [projectId: number]
  select: [projectId: number]
}>()

const { locale, t } = useI18n()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const { projects, selectedProjectId, loadingProjects } = storeToRefs(projectContext)

const newProjectTitle = ref('')
const searchQuery = ref('')
const creating = ref(false)
const editingProjectId = ref<number | null>(null)
const editingTitle = ref('')
const savingProjectId = ref<number | null>(null)
const deletingProjectId = ref<number | null>(null)
const renameInputRef = ref<InputInstance | InputInstance[] | null>(null)

const dialogVisible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      void projectContext.refreshProjects().catch(() => {
        ElMessage.error(t('projects.loadError'))
      })
      return
    }
    editingProjectId.value = null
    editingTitle.value = ''
    newProjectTitle.value = ''
    searchQuery.value = ''
  },
)

const filteredProjects = computed(() => {
  const keyword = searchQuery.value.trim().toLowerCase()
  if (!keyword) return projects.value
  return projects.value.filter((project) => project.title.toLowerCase().includes(keyword))
})

const formatUpdatedAt = (value: string) => {
  if (!value) return '-'
  const normalized =
    value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`
  return formatLocalDateTime(normalized, locale.value)
}

const syncProjectsAfterMutation = async () => {
  try {
    await projectContext.refreshProjects({ force: true })
  } catch {
    ElMessage.error(t('projects.loadError'))
  }
}

const handleCreate = async () => {
  const title = newProjectTitle.value.trim()
  if (!title || creating.value) return
  creating.value = true
  try {
    const project = await createProject({ title })
    newProjectTitle.value = ''
    await syncProjectsAfterMutation()
    emit('created', project)
    dialogVisible.value = false
    ElMessage.success(t('projects.createSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('projects.saveError')))
  } finally {
    creating.value = false
  }
}

const startRename = (project: Project) => {
  if (deletingProjectId.value === project.id) return
  editingProjectId.value = project.id
  editingTitle.value = project.title
  void nextTick(() => {
    const target = Array.isArray(renameInputRef.value)
      ? renameInputRef.value[0]
      : renameInputRef.value
    target?.focus()
  })
}

const cancelRename = () => {
  if (savingProjectId.value !== null) return
  editingProjectId.value = null
  editingTitle.value = ''
}

const saveRename = async (project: Project) => {
  const title = editingTitle.value.trim()
  if (!title || savingProjectId.value !== null) return
  if (title === project.title) {
    editingProjectId.value = null
    editingTitle.value = ''
    return
  }
  savingProjectId.value = project.id
  try {
    const updated = await updateProject(project.id, { title })
    await syncProjectsAfterMutation()
    editingProjectId.value = null
    editingTitle.value = ''
    emit('updated', updated)
    ElMessage.success(t('projects.updateSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('projects.saveError')))
  } finally {
    savingProjectId.value = null
  }
}

const handleSelect = (project: Project) => {
  if (deletingProjectId.value === project.id) return
  emit('select', project.id)
  dialogVisible.value = false
}

const confirmDelete = async (project: Project) => {
  if (deletingProjectId.value !== null) return
  try {
    await ElMessageBox.confirm(
      t('projects.deleteConfirm', { title: project.title }),
      t('projects.deleteDialogTitle'),
      {
        confirmButtonText: t('projects.delete'),
        cancelButtonText: t('projects.cancel'),
        type: 'warning',
      },
    )
  } catch {
    return
  }

  deletingProjectId.value = project.id
  try {
    await deleteProject(project.id)
    projectContext.clearLastScriptId(project.id)
    activityCenter.removeProjectActivities(project.id)
    if (editingProjectId.value === project.id) {
      editingProjectId.value = null
      editingTitle.value = ''
    }
    await syncProjectsAfterMutation()
    emit('deleted', project.id)
    ElMessage.success(t('projects.deleteSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('projects.deleteError')))
  } finally {
    deletingProjectId.value = null
  }
}
</script>

<template>
  <el-dialog
    v-model="dialogVisible"
    append-to-body
    :title="t('projects.manageTitle')"
    :close-on-press-escape="editingProjectId === null"
    width="560px"
  >
    <div class="project-manager">
      <form class="project-manager__create" @submit.prevent="handleCreate">
        <el-input
          v-model="newProjectTitle"
          maxlength="255"
          :placeholder="t('projects.projectNamePlaceholder')"
          :aria-label="t('projects.projectName')"
          clearable
        />
        <el-button
          type="primary"
          native-type="submit"
          :icon="Plus"
          :loading="creating"
          :disabled="!newProjectTitle.trim()"
        >
          {{ t('projects.create') }}
        </el-button>
      </form>

      <el-input
        v-if="projects.length > 5"
        v-model="searchQuery"
        :placeholder="t('projects.search')"
        :aria-label="t('projects.search')"
        clearable
      />

      <div v-loading="loadingProjects" class="project-manager__list-wrap">
        <el-empty
          v-if="filteredProjects.length === 0"
          :description="projects.length === 0 ? t('projects.emptyDescription') : t('projects.noMatches')"
          :image-size="64"
        />

        <ul v-else class="project-list">
          <li
            v-for="project in filteredProjects"
            :key="project.id"
            class="project-row"
            :class="{ 'is-current': project.id === selectedProjectId }"
          >
            <template v-if="editingProjectId === project.id">
              <div class="project-row__edit">
                <el-input
                  ref="renameInputRef"
                  v-model="editingTitle"
                  maxlength="255"
                  :aria-label="t('projects.projectName')"
                  @keyup.enter="saveRename(project)"
                  @keydown.esc.stop="cancelRename"
                />
                <div class="project-row__edit-actions">
                  <el-button
                    type="primary"
                    size="small"
                    :icon="Check"
                    :loading="savingProjectId === project.id"
                    :disabled="!editingTitle.trim()"
                    @click="saveRename(project)"
                  >
                    {{ t('projects.save') }}
                  </el-button>
                  <el-button
                    size="small"
                    :icon="Close"
                    :disabled="savingProjectId === project.id"
                    @click="cancelRename"
                  >
                    {{ t('projects.cancel') }}
                  </el-button>
                </div>
              </div>
            </template>

            <template v-else>
              <div class="project-row__info">
                <div class="project-row__name-line">
                  <span class="project-row__title">{{ project.title }}</span>
                  <span v-if="project.id === selectedProjectId" class="project-row__badge">
                    {{ t('projects.currentBadge') }}
                  </span>
                </div>
                <span class="project-row__time tabular">
                  {{ t('activityCenter.updatedAt') }} {{ formatUpdatedAt(project.updated_at) }}
                </span>
              </div>

              <div class="project-row__actions">
                <el-button
                  v-if="project.id !== selectedProjectId"
                  size="small"
                  text
                  type="primary"
                  :disabled="deletingProjectId === project.id"
                  @click="handleSelect(project)"
                >
                  {{ t('projects.switchTo') }}
                </el-button>
                <el-button
                  size="small"
                  text
                  :icon="EditPen"
                  :disabled="deletingProjectId === project.id"
                  :aria-label="`${t('projects.rename')} ${project.title}`"
                  @click="startRename(project)"
                >
                  {{ t('projects.rename') }}
                </el-button>
                <el-button
                  size="small"
                  text
                  type="danger"
                  :icon="Delete"
                  :loading="deletingProjectId === project.id"
                  :aria-label="`${t('projects.delete')} ${project.title}`"
                  @click="confirmDelete(project)"
                >
                  {{ t('projects.delete') }}
                </el-button>
              </div>
            </template>
          </li>
        </ul>
      </div>
    </div>

    <template #footer>
      <el-button @click="dialogVisible = false">{{ t('projects.close') }}</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.project-manager {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.project-manager__subtitle {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
}

.project-manager__create {
  display: flex;
  align-items: center;
  gap: 8px;
}

.project-manager__list-wrap {
  min-height: 120px;
}

.project-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.project-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.project-row.is-current {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.project-row__info {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 3px;
}

.project-row__name-line {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.project-row__title {
  overflow: hidden;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.project-row__badge {
  flex: 0 0 auto;
  padding: 1px 6px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.4;
}

.project-row__time {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.project-row__actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 2px;
}

.project-row__edit {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.project-row__edit-actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 4px;
}

@media (max-width: 767.98px) {
  .project-row {
    flex-direction: column;
    align-items: stretch;
  }

  .project-row__actions {
    justify-content: flex-end;
  }

  .project-row__edit {
    flex-direction: column;
    align-items: stretch;
  }

  .project-row__edit-actions {
    justify-content: flex-end;
  }
}
</style>
