<script setup lang="ts">
import { ArrowDown, Brush, Check, EditPen, Plus } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { useDrawingScopeStore } from '@/stores/drawingScope'

// 页内画风版本选择器：紧邻 03/04/05 工作台上下文条中的剧本下拉，03/04/05 三页菜单保持完全一致。
const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const drawingScope = useDrawingScopeStore()
const { versions, current, projectId } = storeToRefs(drawingScope)

const editOpen = ref(false)
const creating = ref(false)
const busy = ref(false)
const formName = ref('')
const formStyle = ref('')

const styleSummary = computed(() => {
  const raw = current.value?.style_text?.trim()
  return raw || t('workbench.noStyle')
})

const switchToVersion = async (id: number) => {
  const target = versions.value.find((item) => item.id === id)
  if (!target || !projectId.value || target.id === current.value?.id) return
  await router.replace({
    query: {
      ...route.query,
      project_id: String(projectId.value),
      script_id: String(target.script_id),
      drawing_version_id: String(id),
    },
  })
}

const openDialog = (isCreate: boolean) => {
  creating.value = isCreate
  formName.value = isCreate
    ? t('workbench.defaultDrawingName', { n: versions.value.length + 1 })
    : (current.value?.name ?? '')
  formStyle.value = isCreate ? '' : (current.value?.style_text ?? '')
  editOpen.value = true
}

const handleCommand = (command: number | string) => {
  if (typeof command === 'number') {
    void switchToVersion(command)
    return
  }
  if (command === 'edit') {
    openDialog(false)
    return
  }
  if (command === 'new') {
    openDialog(true)
  }
}

const handleSave = async () => {
  if (!formName.value.trim() || busy.value) return
  busy.value = true
  try {
    if (creating.value) {
      const created = await drawingScope.createVersion(formName.value, formStyle.value)
      editOpen.value = false
      await switchToVersion(created.id)
    } else {
      await drawingScope.updateCurrentVersion(formName.value, formStyle.value)
      editOpen.value = false
    }
    ElMessage.success(t('workbench.versionSaved'))
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : t('workbench.scopeError'))
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div v-if="versions.length > 0 && current" class="drawing-version-selector">
    <span class="drawing-version-selector__sep" aria-hidden="true">/</span>
    <el-dropdown trigger="click" placement="bottom-start" @command="handleCommand">
      <button
        type="button"
        class="drawing-version-trigger"
        :aria-label="`${t('workbench.drawingVersion')} ${current.name}`"
        :title="`${current.name} · ${styleSummary}`"
        data-testid="drawing-version-trigger"
      >
        <el-icon class="drawing-version-trigger__icon" aria-hidden="true"><Brush /></el-icon>
        <span class="drawing-version-trigger__prefix">{{ t('workbench.drawingVersion') }}</span>
        <strong class="drawing-version-trigger__name">{{ current.name }}</strong>
        <span class="drawing-version-trigger__style">{{ styleSummary }}</span>
        <el-icon class="drawing-version-trigger__arrow" aria-hidden="true"><ArrowDown /></el-icon>
      </button>

      <template #dropdown>
        <el-dropdown-menu class="drawing-version-menu">
          <div class="drawing-version-menu__intro">
            {{ t('workbench.drawingMenuIntro') }}
          </div>
          <el-dropdown-item v-for="version in versions" :key="version.id" :command="version.id">
            <div class="drawing-version-option">
              <div class="drawing-version-option__main">
                <span class="drawing-version-option__title">
                  <el-icon
                    v-if="version.id === current.id"
                    class="drawing-version-option__check"
                    aria-hidden="true"
                  >
                    <Check />
                  </el-icon>
                  <span v-else class="drawing-version-option__spacer" aria-hidden="true" />
                  <strong>{{ version.name }}</strong>
                </span>
                <small class="drawing-version-option__style">
                  {{ version.style_text || t('workbench.noStyle') }}
                </small>
              </div>
              <el-button
                v-if="version.id === current.id"
                size="small"
                text
                type="primary"
                :icon="EditPen"
                class="drawing-version-option__edit"
                @click.stop="openDialog(false)"
              >
                {{ t('workbench.edit') }}
              </el-button>
            </div>
          </el-dropdown-item>
          <el-dropdown-item divided command="edit">
            <el-icon aria-hidden="true"><EditPen /></el-icon>
            <span>{{ t('workbench.editDrawing') }}</span>
          </el-dropdown-item>
          <el-dropdown-item command="new">
            <el-icon aria-hidden="true"><Plus /></el-icon>
            <span>{{ t('workbench.newDrawing') }}</span>
          </el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>

    <el-dialog
      v-model="editOpen"
      append-to-body
      :title="t(creating ? 'workbench.newDrawing' : 'workbench.editDrawing')"
      width="min(510px, 94vw)"
      :close-on-click-modal="false"
    >
      <el-form label-position="top" @submit.prevent="handleSave">
        <el-form-item :label="t('workbench.versionName')" required>
          <el-input
            v-model="formName"
            maxlength="100"
            :placeholder="t('workbench.versionNamePlaceholder')"
          />
        </el-form-item>
        <el-form-item :label="t('workbench.versionStyle')">
          <el-input
            v-model="formStyle"
            type="textarea"
            :rows="4"
            maxlength="4000"
            :placeholder="t('workbench.stylePlaceholder')"
          />
        </el-form-item>
        <p class="drawing-version-dialog__hint">
          {{ t(creating ? 'workbench.newDrawingHint' : 'workbench.changeDrawingHint') }}
        </p>
      </el-form>
      <template #footer>
        <el-button :disabled="busy" @click="editOpen = false">{{ t('projects.cancel') }}</el-button>
        <el-button type="primary" :loading="busy" :disabled="!formName.trim()" @click="handleSave">
          {{ t(creating ? 'workbench.createDrawing' : 'workbench.saveVersion') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.drawing-version-selector {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  max-width: 100%;
}

.drawing-version-selector__sep {
  color: var(--c-border-strong);
  font-size: 13px;
  user-select: none;
}

.drawing-version-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 30px;
  max-width: min(320px, 100%);
  padding: 0 10px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-md);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-family: var(--font-sans);
  font-size: 12px;
  line-height: 1.2;
  cursor: pointer;
  transition:
    border-color 140ms ease,
    background-color 140ms ease,
    color 140ms ease;
}

.drawing-version-trigger:hover {
  border-color: var(--c-accent);
  color: var(--c-accent-hover);
}

.drawing-version-trigger__icon,
.drawing-version-trigger__arrow {
  flex: 0 0 auto;
  font-size: 13px;
}

.drawing-version-trigger__prefix {
  flex: 0 0 auto;
  color: var(--c-ink-secondary);
  font-weight: 500;
}

.drawing-version-trigger__name {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 96px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--c-accent-text);
  font-weight: 600;
}

.drawing-version-trigger__style {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 112px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--c-ink-muted);
}

.drawing-version-menu__intro {
  max-width: 280px;
  padding: 6px 12px 8px;
  border-bottom: 1px solid var(--c-border-subtle);
  margin-bottom: 4px;
  color: var(--c-ink-muted);
  font-size: 11.5px;
  line-height: 1.45;
  white-space: normal;
}

.drawing-version-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 268px;
  padding: 3px 0;
}

.drawing-version-option__main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1 1 auto;
}

.drawing-version-option__title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--c-ink-primary);
  font-size: 13px;
}

.drawing-version-option__check {
  color: var(--c-accent-text);
  flex: 0 0 auto;
}

.drawing-version-option__spacer {
  display: inline-block;
  width: 14px;
  flex: 0 0 auto;
}

.drawing-version-option__style {
  padding-left: 19px;
  color: var(--c-ink-muted);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drawing-version-option__edit {
  flex: 0 0 auto;
}

.drawing-version-dialog__hint {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

@media (max-width: 959.98px) {
  .drawing-version-trigger__style {
    display: none;
  }
}

@media (max-width: 767.98px) {
  .drawing-version-selector__sep,
  .drawing-version-trigger__prefix {
    display: none;
  }

  .drawing-version-trigger {
    max-width: 180px;
    padding: 0 8px;
  }
}
</style>
