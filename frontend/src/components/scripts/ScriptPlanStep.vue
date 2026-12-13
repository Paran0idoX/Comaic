<script setup lang="ts">
import { Check, Delete, Lock, MagicStick, Plus, Unlock } from '@element-plus/icons-vue'
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { RouteLocationRaw } from 'vue-router'

import type { ProjectCharacter } from '@/api/outline'
import type {
  ComicScript,
  SaveScriptPlanPayload,
  ScriptSection,
  SectionCharacterPlanInput,
  SectionPlanInput,
} from '@/api/scripts'
import type { AIOutputLanguageOverride } from '@/api/settings'
import type { ProjectScene, ProjectSceneCreatePayload } from '@/api/visualSettings'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'

type EditableSection = {
  id: number | null
  section_no: number
  page_start: number
  page_end: number
  title: string
  description: string
  scene_ids: number[]
  characters: Array<
    Required<
      Pick<
        SectionCharacterPlanInput,
        | 'character_id'
        | 'section_role'
        | 'current_hairstyle'
        | 'current_clothing'
        | 'current_accessories'
        | 'current_state'
        | 'emotion'
        | 'temporary_changes'
        | 'negative_constraints'
      >
    > & {
      id: number | null
      outfit_variant_id: number | null
    }
  >
  page_plans: Array<{
    page_no: number
    planned_scene_id: number | null
    plan_beat: string
  }>
}

const props = defineProps<{
  script: ComicScript
  sections: ScriptSection[]
  projectScenes: ProjectScene[]
  projectCharacters: ProjectCharacter[]
  planningActive: boolean
  savingPlan: boolean
  confirmingPlan: boolean
  unlockingPlan: boolean
  creatingScene: boolean
  llmConfigMissing: boolean
  outputLanguage: AIOutputLanguageOverride
  visualSettingsTo: RouteLocationRaw
}>()

const emit = defineEmits<{
  'update:outputLanguage': [value: AIOutputLanguageOverride]
  'generate-plan': [requirement: string]
  'save-plan': [payload: SaveScriptPlanPayload]
  'confirm-plan': []
  'unlock-plan': []
  'create-scene': [payload: ProjectSceneCreatePayload]
  'go-write': []
}>()

const { t } = useI18n()

const localOutputLanguage = computed<AIOutputLanguageOverride>({
  get: () => props.outputLanguage,
  set: (value) => emit('update:outputLanguage', value),
})

const isConfirmed = computed(() => props.script.plan_status === 'confirmed')
const isLocked = computed(() => isConfirmed.value || props.planningActive)

const draftTotalPages = ref(props.script.total_pages)
const draftSections = ref<EditableSection[]>([])
const planDirty = ref(false)
const planRequirement = ref(props.script.user_requirement ?? '')

// 快速新建项目场景弹窗
const quickSceneVisible = ref(false)
const quickSceneForm = reactive({
  name: '',
  location_type: '',
  environment_details: '',
  color_palette: '',
  negative_constraints: '',
})

const mapSectionToDraft = (sec: ScriptSection): EditableSection => {
  const sceneIds = sec.scenes.map((s) => s.id)
  const fallbackSceneId = sceneIds[0] ?? props.projectScenes[0]?.id ?? null
  const pageByNo = new Map(sec.pages.map((p) => [p.page_no, p]))
  const pagePlans: EditableSection['page_plans'] = []
  for (let pno = sec.page_start; pno <= sec.page_end; pno += 1) {
    const existing = pageByNo.get(pno)
    pagePlans.push({
      page_no: pno,
      planned_scene_id: existing?.planned_scene_id ?? existing?.scene_id ?? fallbackSceneId,
      plan_beat: existing?.plan_beat ?? '',
    })
  }
  return {
    id: sec.id,
    section_no: sec.section_no,
    page_start: sec.page_start,
    page_end: sec.page_end,
    title: sec.title,
    description: sec.description,
    scene_ids: sceneIds,
    characters: sec.characters.map((c) => ({
      id: c.id,
      character_id: c.character_id,
      outfit_variant_id: c.outfit_variant_id,
      section_role: c.section_role,
      current_hairstyle: c.current_hairstyle,
      current_clothing: c.current_clothing,
      current_accessories: c.current_accessories,
      current_state: c.current_state,
      emotion: c.emotion,
      temporary_changes: c.temporary_changes,
      negative_constraints: c.negative_constraints,
    })),
    page_plans: pagePlans,
  }
}

const syncFromProps = () => {
  draftTotalPages.value = props.script.total_pages
  planRequirement.value = props.script.user_requirement ?? ''
  draftSections.value = props.sections.map(mapSectionToDraft)
  planDirty.value = false
}

watch(
  () => [props.script.id, props.script.updated_at, props.sections] as const,
  () => {
    if (!planDirty.value || isConfirmed.value) {
      syncFromProps()
    }
  },
  { immediate: true },
)

const markDirty = () => {
  planDirty.value = true
}

const syncSectionPages = (section: EditableSection) => {
  const start = Math.max(1, Math.trunc(section.page_start || 1))
  const end = Math.max(start, Math.trunc(section.page_end || start))
  section.page_start = start
  section.page_end = end
  const existingByNo = new Map(section.page_plans.map((p) => [p.page_no, p]))
  const fallbackSceneId = section.scene_ids[0] ?? props.projectScenes[0]?.id ?? null
  const nextPlans: EditableSection['page_plans'] = []
  for (let pno = start; pno <= end; pno += 1) {
    const existing = existingByNo.get(pno)
    const sceneId =
      existing?.planned_scene_id && section.scene_ids.includes(existing.planned_scene_id)
        ? existing.planned_scene_id
        : fallbackSceneId
    nextPlans.push({
      page_no: pno,
      planned_scene_id: sceneId,
      plan_beat: existing?.plan_beat ?? '',
    })
  }
  section.page_plans = nextPlans
  markDirty()
}

const handleScenesChanged = (section: EditableSection) => {
  const fallbackSceneId = section.scene_ids[0] ?? null
  for (const page of section.page_plans) {
    if (!page.planned_scene_id || !section.scene_ids.includes(page.planned_scene_id)) {
      page.planned_scene_id = fallbackSceneId
    }
  }
  markDirty()
}

const addSection = () => {
  const last = draftSections.value.at(-1)
  const nextStart = last ? last.page_end + 1 : 1
  const nextEnd = Math.max(nextStart, Math.min(draftTotalPages.value, nextStart + 3))
  const defaultSceneId = props.projectScenes[0]?.id ?? null
  const section: EditableSection = {
    id: null,
    section_no: draftSections.value.length + 1,
    page_start: nextStart,
    page_end: nextEnd,
    title: `${t('scripts.sections.sectionLabel', { no: draftSections.value.length + 1 })}`,
    description: '',
    scene_ids: defaultSceneId ? [defaultSceneId] : [],
    characters: [],
    page_plans: [],
  }
  draftSections.value.push(section)
  syncSectionPages(section)
  draftTotalPages.value = Math.max(draftTotalPages.value, nextEnd)
}

const removeSection = (index: number) => {
  draftSections.value.splice(index, 1)
  draftSections.value.forEach((sec, idx) => {
    sec.section_no = idx + 1
  })
  markDirty()
}

const addCharacterToSection = (section: EditableSection, characterId: number) => {
  if (section.characters.some((c) => c.character_id === characterId)) return
  const base = props.projectCharacters.find((c) => c.id === characterId)
  section.characters.push({
    id: null,
    character_id: characterId,
    outfit_variant_id: null,
    section_role: base?.role ?? '',
    current_hairstyle: base?.default_hairstyle ?? '',
    current_clothing: base?.default_clothing ?? '',
    current_accessories: base?.default_accessories ?? '',
    current_state: '',
    emotion: '',
    temporary_changes: '',
    negative_constraints: base?.negative_constraints ?? '',
  })
  markDirty()
}

const removeCharacterFromSection = (section: EditableSection, idx: number) => {
  section.characters.splice(idx, 1)
  markDirty()
}

const availableCharactersForSection = (section: EditableSection) => {
  const existing = new Set(section.characters.map((c) => c.character_id))
  return props.projectCharacters.filter((c) => c.status !== 'archived' && !existing.has(c.id))
}

const characterName = (characterId: number): string =>
  props.projectCharacters.find((c) => c.id === characterId)?.name ?? `#${characterId}`

const sceneName = (sceneId: number | null): string =>
  props.projectScenes.find((s) => s.id === sceneId)?.name ?? '-'

const validationError = computed<string | null>(() => {
  if (draftSections.value.length === 0) {
    return t('scripts.plan.validation.emptySections')
  }
  let expectedPage = 1
  for (const sec of draftSections.value) {
    if (sec.page_start !== expectedPage || sec.page_end < sec.page_start) {
      return t('scripts.plan.validation.nonContiguousPages', { expected: expectedPage })
    }
    if (sec.scene_ids.length === 0) {
      return t('scripts.plan.validation.missingScene', { sectionNo: sec.section_no })
    }
    for (const page of sec.page_plans) {
      if (!page.planned_scene_id || !sec.scene_ids.includes(page.planned_scene_id)) {
        return t('scripts.plan.validation.missingPageScene', { pageNo: page.page_no })
      }
      if (!page.plan_beat.trim()) {
        return t('scripts.plan.validation.missingPageBeat', { pageNo: page.page_no })
      }
    }
    expectedPage = sec.page_end + 1
  }
  const coveredPages = expectedPage - 1
  if (coveredPages !== draftTotalPages.value) {
    return t('scripts.plan.validation.pageTotalMismatch', {
      covered: coveredPages,
      total: draftTotalPages.value,
    })
  }
  return null
})

const handleSavePlan = () => {
  if (validationError.value || props.savingPlan || isLocked.value) return
  const sectionsPayload: SectionPlanInput[] = draftSections.value.map((sec, idx) => ({
    id: sec.id,
    section_no: idx + 1,
    page_start: sec.page_start,
    page_end: sec.page_end,
    title: sec.title.trim(),
    description: sec.description.trim(),
    scene_ids: [...sec.scene_ids],
    characters: sec.characters.map((c) => ({
      id: c.id,
      character_id: c.character_id,
      outfit_variant_id: c.outfit_variant_id,
      section_role: c.section_role.trim(),
      current_hairstyle: c.current_hairstyle.trim(),
      current_clothing: c.current_clothing.trim(),
      current_accessories: c.current_accessories.trim(),
      current_state: c.current_state.trim(),
      emotion: c.emotion.trim(),
      temporary_changes: c.temporary_changes.trim(),
      negative_constraints: c.negative_constraints.trim(),
    })),
    page_plans: sec.page_plans.map((p) => ({
      page_no: p.page_no,
      planned_scene_id: p.planned_scene_id!,
      plan_beat: p.plan_beat.trim(),
    })),
  }))
  emit('save-plan', {
    total_pages: draftTotalPages.value,
    sections: sectionsPayload,
  })
  planDirty.value = false
}

const openQuickSceneDialog = () => {
  quickSceneForm.name = ''
  quickSceneForm.location_type = ''
  quickSceneForm.environment_details = ''
  quickSceneForm.color_palette = ''
  quickSceneForm.negative_constraints = ''
  quickSceneVisible.value = true
}

const submitQuickScene = () => {
  if (!quickSceneForm.name.trim() || props.creatingScene) return
  emit('create-scene', {
    name: quickSceneForm.name.trim(),
    location_type: quickSceneForm.location_type.trim(),
    environment_details: quickSceneForm.environment_details.trim(),
    color_palette: quickSceneForm.color_palette.trim(),
    negative_constraints: quickSceneForm.negative_constraints.trim(),
  })
  quickSceneVisible.value = false
}
</script>

<template>
  <div class="plan-step">
    <!-- 顶部规划操作栏 -->
    <div class="plan-step__toolbar sheet">
      <div class="plan-step__toolbar-left">
        <el-tag
          :type="isConfirmed ? 'success' : script.plan_status === 'draft' ? 'warning' : 'info'"
          effect="plain"
        >
          {{ t(`scripts.plan.status.${script.plan_status}`) }}
        </el-tag>
        <span class="plan-step__pages-input">
          <span>{{ t('scripts.config.totalPages') }}</span>
          <el-input-number
            v-model="draftTotalPages"
            size="small"
            :min="1"
            :max="500"
            :disabled="isLocked"
            @change="markDirty"
          />
        </span>
        <el-button
          v-if="!isConfirmed"
          size="small"
          plain
          :icon="Plus"
          :disabled="isLocked"
          @click="openQuickSceneDialog"
        >
          {{ t('scripts.plan.quickCreateScene') }}
        </el-button>
      </div>

      <div class="plan-step__toolbar-right">
        <template v-if="!isConfirmed">
          <OutputLanguageSelect
            v-model="localOutputLanguage"
            variant="compact"
            :disabled="isLocked || llmConfigMissing"
          />
          <el-button
            size="small"
            class="ai-gradient-button"
            type="primary"
            :icon="MagicStick"
            :loading="planningActive"
            :disabled="isLocked || llmConfigMissing"
            @click="emit('generate-plan', planRequirement)"
          >
            {{
              draftSections.length > 0
                ? t('scripts.plan.regenerateAi')
                : t('scripts.plan.generateAi')
            }}
          </el-button>
          <el-button
            size="small"
            plain
            :icon="Plus"
            :disabled="isLocked"
            @click="addSection"
          >
            {{ t('scripts.plan.addSection') }}
          </el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :loading="savingPlan"
            :disabled="isLocked || !planDirty || Boolean(validationError)"
            @click="handleSavePlan"
          >
            {{ t('scripts.plan.savePlan') }}
          </el-button>
          <el-button
            size="small"
            type="success"
            :icon="Check"
            :loading="confirmingPlan"
            :disabled="isLocked || planDirty || draftSections.length === 0 || Boolean(validationError)"
            @click="emit('confirm-plan')"
          >
            {{ t('scripts.plan.confirmPlan') }}
          </el-button>
        </template>
        <template v-else>
          <el-button
            size="small"
            plain
            :icon="Unlock"
            :loading="unlockingPlan"
            @click="emit('unlock-plan')"
          >
            {{ t('scripts.plan.unlockPlan') }}
          </el-button>
          <RouterLink :to="visualSettingsTo" class="plan-step__link-btn">
            <el-button size="small" plain>
              {{ t('scripts.plan.goVisualSettings') }}
            </el-button>
          </RouterLink>
          <el-button size="small" type="primary" @click="emit('go-write')">
            {{ t('scripts.plan.goStep2') }}
          </el-button>
        </template>
      </div>
    </div>

    <!-- AI 规划补充要求栏（未锁定时可随时微调） -->
    <div v-if="!isConfirmed" class="plan-step__req-bar sheet">
      <el-input
        v-model="planRequirement"
        size="small"
        :disabled="isLocked"
        :placeholder="t('scripts.config.requirementPlaceholder')"
      />
    </div>

    <el-alert
      v-if="isConfirmed"
      type="success"
      :closable="false"
      show-icon
      :title="t('scripts.plan.confirmedNoticeTitle')"
      :description="t('scripts.plan.confirmedNoticeDesc')"
    />

    <el-alert
      v-else-if="validationError && draftSections.length > 0"
      type="warning"
      :closable="false"
      show-icon
      :title="validationError"
    />

    <!-- 分段卡片列表 -->
    <div v-if="draftSections.length === 0" class="plan-step__empty sheet">
      <el-empty :description="t('scripts.plan.emptyDesc')">
        <div class="plan-step__empty-actions">
          <el-button
            type="primary"
            class="ai-gradient-button"
            :icon="MagicStick"
            :disabled="planningActive || llmConfigMissing"
            @click="emit('generate-plan', planRequirement)"
          >
            {{ t('scripts.plan.generateAi') }}
          </el-button>
          <el-button plain :icon="Plus" :disabled="planningActive" @click="addSection">
            {{ t('scripts.plan.addSectionManual') }}
          </el-button>
        </div>
      </el-empty>
    </div>

    <div v-else class="plan-step__sections">
      <article
        v-for="(section, sIdx) in draftSections"
        :key="section.id ?? `draft-${sIdx}`"
        class="plan-section sheet"
      >
        <header class="plan-section__header">
          <div class="plan-section__head-left">
            <span class="plan-section__no tabular">S{{ section.section_no }}</span>
            <el-input
              v-model="section.title"
              size="small"
              class="plan-section__title-input"
              :disabled="isLocked"
              :placeholder="t('scripts.plan.sectionTitlePlaceholder')"
              @input="markDirty"
            />
            <div class="plan-section__range">
              <span>P</span>
              <el-input-number
                v-model="section.page_start"
                size="small"
                :min="1"
                :max="500"
                :controls="false"
                :disabled="isLocked"
                class="plan-section__num"
                @change="syncSectionPages(section)"
              />
              <span>–</span>
              <el-input-number
                v-model="section.page_end"
                size="small"
                :min="section.page_start"
                :max="500"
                :controls="false"
                :disabled="isLocked"
                class="plan-section__num"
                @change="syncSectionPages(section)"
              />
            </div>
          </div>

          <el-button
            v-if="!isLocked"
            size="small"
            text
            type="danger"
            :icon="Delete"
            @click="removeSection(sIdx)"
          >
            {{ t('scripts.plan.removeSection') }}
          </el-button>
          <el-tag v-else size="small" effect="plain" type="info">
            <el-icon><Lock /></el-icon>
            {{ t('scripts.plan.lockedTag') }}
          </el-tag>
        </header>

        <el-input
          v-model="section.description"
          type="textarea"
          :rows="2"
          size="small"
          :disabled="isLocked"
          :placeholder="t('scripts.plan.sectionDescPlaceholder')"
          @input="markDirty"
        />

        <!-- 绑定固定场景 -->
        <div class="plan-section__block">
          <div class="plan-section__block-head">
            <strong>{{ t('scripts.plan.boundScenes') }}</strong>
          </div>
          <el-select
            v-model="section.scene_ids"
            multiple
            filterable
            size="small"
            :disabled="isLocked"
            :placeholder="t('scripts.plan.selectScenesPlaceholder')"
            style="width: 100%"
            @change="handleScenesChanged(section)"
          >
            <el-option
              v-for="scene in projectScenes.filter((s) => s.status !== 'archived')"
              :key="scene.id"
              :value="scene.id"
              :label="scene.name"
            />
          </el-select>
        </div>

        <!-- 分段出场人物与造型状态 -->
        <div class="plan-section__block">
          <div class="plan-section__block-head">
            <strong>{{ t('scripts.plan.sectionCharacters') }}</strong>
            <el-select
              v-if="!isLocked && availableCharactersForSection(section).length > 0"
              :model-value="null"
              size="small"
              :placeholder="t('scripts.plan.addCharacterPlaceholder')"
              style="width: 200px"
              @change="(id: number) => addCharacterToSection(section, id)"
            >
              <el-option
                v-for="char in availableCharactersForSection(section)"
                :key="char.id"
                :value="char.id"
                :label="char.name"
              />
            </el-select>
          </div>

          <div v-if="section.characters.length === 0" class="plan-section__muted">
            {{ t('scripts.plan.noSectionCharacters') }}
          </div>
          <div v-else class="plan-char-list">
            <div
              v-for="(char, cIdx) in section.characters"
              :key="`${section.section_no}-${char.character_id}`"
              class="plan-char-card"
            >
              <div class="plan-char-card__top">
                <strong>{{ characterName(char.character_id) }}</strong>
                <el-button
                  v-if="!isLocked"
                  size="small"
                  text
                  type="danger"
                  :icon="Delete"
                  @click="removeCharacterFromSection(section, cIdx)"
                />
              </div>
              <div class="plan-char-card__grid">
                <el-input
                  v-model="char.section_role"
                  size="small"
                  :disabled="isLocked"
                  :placeholder="t('scripts.bindings.attributes.section_role')"
                  @input="markDirty"
                />
                <el-input
                  v-model="char.current_hairstyle"
                  size="small"
                  :disabled="isLocked"
                  :placeholder="t('scripts.bindings.attributes.current_hairstyle')"
                  @input="markDirty"
                />
                <el-input
                  v-model="char.current_clothing"
                  size="small"
                  :disabled="isLocked"
                  :placeholder="t('scripts.bindings.attributes.current_clothing')"
                  @input="markDirty"
                />
                <el-input
                  v-model="char.current_state"
                  size="small"
                  :disabled="isLocked"
                  :placeholder="t('scripts.bindings.attributes.current_state')"
                  @input="markDirty"
                />
                <el-input
                  v-model="char.emotion"
                  size="small"
                  :disabled="isLocked"
                  :placeholder="t('scripts.bindings.attributes.emotion')"
                  @input="markDirty"
                />
                <el-input
                  v-model="char.temporary_changes"
                  size="small"
                  :disabled="isLocked"
                  :placeholder="t('scripts.bindings.attributes.temporary_changes')"
                  @input="markDirty"
                />
              </div>
            </div>
          </div>
        </div>

        <!-- 逐页情节与固定场景规划 -->
        <div class="plan-section__block">
          <div class="plan-section__block-head">
            <strong>{{ t('scripts.plan.pagePlansTitle') }}</strong>
          </div>
          <div class="plan-pages-table">
            <div v-for="page in section.page_plans" :key="page.page_no" class="plan-page-row">
              <PageFolioBadge :page-no="page.page_no" />
              <el-select
                v-if="!isLocked"
                v-model="page.planned_scene_id"
                size="small"
                :placeholder="t('scripts.bindings.selectScene')"
                class="plan-page-row__scene"
                @change="markDirty"
              >
                <el-option
                  v-for="sid in section.scene_ids"
                  :key="sid"
                  :value="sid"
                  :label="sceneName(sid)"
                />
              </el-select>
              <span v-else class="plan-page-row__scene-readonly">
                {{ sceneName(page.planned_scene_id) }}
              </span>
              <el-input
                v-model="page.plan_beat"
                size="small"
                :disabled="isLocked"
                :placeholder="t('scripts.plan.pageBeatPlaceholder')"
                @input="markDirty"
              />
            </div>
          </div>
        </div>
      </article>
    </div>

    <!-- 快速新建项目场景弹窗 -->
    <el-dialog
      v-model="quickSceneVisible"
      :title="t('scripts.plan.quickCreateScene')"
      width="min(520px, 94vw)"
      append-to-body
    >
      <el-form label-position="top">
        <el-form-item :label="t('visualSettings.scenes.name')" required>
          <el-input v-model="quickSceneForm.name" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.location_type')">
          <el-input v-model="quickSceneForm.location_type" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.environment_details')">
          <el-input v-model="quickSceneForm.environment_details" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.color_palette')">
          <el-input v-model="quickSceneForm.color_palette" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.negativeConstraints')">
          <el-input v-model="quickSceneForm.negative_constraints" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="quickSceneVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="creatingScene"
          :disabled="!quickSceneForm.name.trim()"
          @click="submitQuickScene"
        >
          {{ t('visualSettings.scenes.addButton') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.plan-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.plan-step__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
}

.plan-step__toolbar-left,
.plan-step__toolbar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.plan-step__toolbar-right :deep(.el-button + .el-button) {
  margin-left: 0;
}

.plan-step__pages-input {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--c-ink-secondary);
}

.plan-step__req-bar {
  padding: 10px 16px;
}

.plan-step__empty {
  padding: 28px 16px;
}

.plan-step__empty-actions {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 10px;
}

.plan-step__sections {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.plan-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
}

.plan-section__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.plan-section__head-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex: 1;
  min-width: 0;
}

.plan-section__no {
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 700;
}

.plan-section__title-input {
  width: min(280px, 100%);
}

.plan-section__range {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--c-ink-secondary);
}

.plan-section__num {
  width: 62px;
}

.plan-section__block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.plan-section__block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.plan-section__muted {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.plan-char-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr));
  gap: 10px;
}

.plan-char-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.plan-char-card__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
}

.plan-char-card__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}

.plan-pages-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.plan-page-row {
  display: grid;
  grid-template-columns: auto 180px minmax(0, 1fr);
  align-items: center;
  gap: 8px;
}

.plan-page-row__scene-readonly {
  color: var(--c-ink-secondary);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plan-step__link-btn {
  text-decoration: none;
}

@media (max-width: 767.98px) {
  .plan-page-row {
    grid-template-columns: auto minmax(0, 1fr);
  }
}
</style>
