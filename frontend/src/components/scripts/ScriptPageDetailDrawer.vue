<script setup lang="ts">
import { EditPen } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  PageCharacterBinding,
  SceneConditions,
  ScriptPage,
  ScriptSectionCharacter,
  ScriptSectionSceneItem,
} from '@/api/scripts'
import ScriptReviewAnnotationBlock from '@/components/scripts/ScriptReviewAnnotationBlock.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'

const props = withDefaults(
  defineProps<{
    visible: boolean
    page: ScriptPage | null
    characterBindings: PageCharacterBinding[]
    characterDetails: ScriptSectionCharacter[]
    sceneName: string
    sceneDetails?: ScriptSectionSceneItem | null
    conditions: SceneConditions
    canEdit: boolean
    reviewStatusLabel: string
    reviewStatusTagType: 'success' | 'danger' | 'warning' | 'info'
  }>(),
  {
    sceneDetails: null,
  },
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
  edit: [page: ScriptPage]
}>()

const { locale, t } = useI18n()
const listSeparator = computed(() => (locale.value.toLowerCase().startsWith('zh') ? '、' : ', '))

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const baselineFields = [
  'name',
  'role',
  'background',
  'appearance',
  'default_hairstyle',
  'default_clothing',
  'default_accessories',
  'default_color_palette',
] as const

const sectionCharacterFields = [
  'section_role',
  'current_hairstyle',
  'current_clothing',
  'current_accessories',
  'temporary_changes',
] as const

const fixedSceneFields = [
  'location_type',
  'environment_details',
  'color_palette',
] as const

const conditionFields: Array<keyof SceneConditions> = [
  'time_of_day',
  'weather',
  'lighting',
  'atmosphere',
]

const detailFieldValue = (value: unknown) =>
  typeof value === 'string' && value.trim() ? value : t('scripts.bindings.unspecified')

const characterDetailById = computed(() => {
  const map = new Map<number, ScriptSectionCharacter>()
  for (const item of props.characterDetails) {
    map.set(item.id, item)
  }
  return map
})

const blockedAnnotations = computed(() =>
  props.page?.script_review_status === 'failed'
    ? (props.page.script_review_annotations ?? [])
    : [],
)
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(760px, 100vw)"
    class="script-detail-drawer"
    append-to-body
  >
    <template #header>
      <div class="script-detail-drawer__header">
        <PageFolioBadge v-if="page" :page-no="page.page_no" tone="accent" />
        <h2 class="script-detail-drawer__title">
          {{ t('scripts.detail.title') }}
        </h2>
        <el-tag
          v-if="page"
          size="small"
          :type="reviewStatusTagType"
          effect="light"
        >
          {{ reviewStatusLabel }}
        </el-tag>
        <el-tag
          v-if="page?.plan_outdated"
          size="small"
          type="warning"
          effect="plain"
        >
          {{ t('scripts.write.planOutdatedBadge') }}
        </el-tag>
        <span v-if="page?.script_source === 'manual'" class="field-with-info">
          <el-tag size="small" type="info" effect="plain">
            {{ t('scripts.scriptSource.manual') }}
          </el-tag>
          <InfoTip
            :content="t('scripts.scriptSource.manualHint')"
            :label="t('scripts.scriptSource.manual')"
          />
        </span>
      </div>
    </template>

    <div v-if="page" class="script-detail">
      <el-alert
        v-if="page.plan_outdated"
        type="warning"
        :title="t('scripts.detail.planOutdatedTitle')"
        :description="t('scripts.detail.planOutdatedDesc')"
        :closable="false"
        show-icon
      />

      <section v-if="page.plan_beat" class="script-detail__block script-detail__block--plan">
        <strong>{{ t('scripts.plan.pageBeatLabel') }}</strong>
        <p class="prose-measure">{{ page.plan_beat }}</p>
        <span v-if="page.planned_scene_name" class="script-detail__plan-scene">
          {{ page.planned_scene_name }}
        </span>
      </section>

      <template v-if="page.visual_description">
      <section v-if="blockedAnnotations.length > 0" class="script-detail__section">
        <h3 class="script-detail__heading">{{ t('scripts.annotations.sectionTitle') }}</h3>
        <ScriptReviewAnnotationBlock :annotations="blockedAnnotations" />
      </section>

      <el-alert
        v-else-if="page.script_review_status === 'failed' && page.script_review_error"
        type="error"
        :title="t('scripts.annotations.fallbackTitle')"
        :description="page.script_review_error"
        :closable="false"
        show-icon
      />

      <section class="script-detail__block">
        <strong>{{ t('scripts.bindings.characters') }}</strong>
        <p class="prose-measure">
          {{
            characterBindings.map((item) => item.name).join(listSeparator) ||
            t('scripts.bindings.noCharacters')
          }}
        </p>
        <details
          v-for="binding in characterBindings"
          :key="`${page.id}-${binding.id}`"
          class="script-detail__entry"
        >
          <summary>{{ binding.name }}</summary>
          <template v-if="characterDetailById.get(binding.id)">
            <h4>{{ t('scripts.bindings.identity') }}</h4>
            <dl
              v-if="characterDetailById.get(binding.id)?.baseline_character"
              class="script-detail__fields"
            >
              <div v-for="field in baselineFields" :key="field">
                <dt>{{ t(`scripts.bindings.attributes.${field}`) }}</dt>
                <dd>{{ detailFieldValue(characterDetailById.get(binding.id)?.baseline_character?.[field]) }}</dd>
              </div>
            </dl>
            <p v-else>{{ t('scripts.bindings.unbound') }}</p>
            <h4>{{ t('scripts.bindings.sectionSettings') }}</h4>
            <dl class="script-detail__fields">
              <div v-for="field in sectionCharacterFields" :key="field">
                <dt>{{ t(`scripts.bindings.attributes.${field}`) }}</dt>
                <dd>{{ detailFieldValue(characterDetailById.get(binding.id)?.[field]) }}</dd>
              </div>
            </dl>
          </template>
          <p v-else>{{ t('scripts.bindings.detailsUnavailable') }}</p>
        </details>
      </section>

      <section class="script-detail__block">
        <strong>{{ t('scripts.bindings.scene') }}</strong>
        <details
          v-if="page.scene_id"
          :key="`${page.id}-${page.scene_id}`"
          class="script-detail__entry"
        >
          <summary>{{ sceneName }}</summary>
          <dl v-if="sceneDetails" class="script-detail__fields">
            <div v-for="field in fixedSceneFields" :key="field">
              <dt>{{ t(`scripts.bindings.attributes.${field}`) }}</dt>
              <dd>{{ detailFieldValue(sceneDetails[field]) }}</dd>
            </div>
          </dl>
          <p v-else>{{ t('scripts.bindings.detailsUnavailable') }}</p>
        </details>
        <p v-else>{{ t('scripts.bindings.unbound') }}</p>
      </section>

      <section class="script-detail__block">
        <strong>{{ t('scripts.bindings.conditions') }}</strong>
        <dl class="script-detail__fields">
          <div v-for="field in conditionFields" :key="field">
            <dt>{{ t(`scripts.bindings.${field}`) }}</dt>
            <dd>{{ detailFieldValue(conditions[field]) }}</dd>
          </div>
        </dl>
      </section>

      <section class="script-detail__block">
        <strong>{{ t('scripts.fields.visualDescription') }}</strong>
        <p class="prose-measure">{{ page.visual_description }}</p>
      </section>
      <section class="script-detail__block">
        <strong>{{ t('scripts.fields.composition') }}</strong>
        <p class="prose-measure">{{ page.composition }}</p>
      </section>
      <section class="script-detail__block">
        <strong>{{ t('scripts.fields.temporaryState') }}</strong>
        <p class="prose-measure">{{ detailFieldValue(page.temporary_state) }}</p>
      </section>
      <section class="script-detail__block">
        <strong>{{ t('scripts.fields.dialogue') }}</strong>
        <p class="prose-measure">{{ detailFieldValue(page.dialogue) }}</p>
      </section>

      <details :key="page.id" class="script-technical-details">
        <summary>{{ t('visualSettings.review.technicalDetails') }}</summary>
        <div class="script-detail__block">
          <strong>{{ t('scripts.visual.sceneKey') }}</strong>
          <p class="technical-detail">{{ page.scene_key || '-' }}</p>
        </div>
        <div class="script-detail__block">
          <strong>{{ t('scripts.visual.characterKeys') }}</strong>
          <p class="technical-detail">{{ page.character_keys.join(', ') || '-' }}</p>
        </div>
      </details>
      </template>

      <el-empty v-else :description="t('scripts.pages.noScript')" :image-size="96" />
    </div>

    <el-empty v-else :description="t('scripts.pages.noScript')" :image-size="96" />

    <template #footer>
      <div class="script-detail-drawer__footer">
        <el-button @click="drawerVisible = false">{{ t('scripts.actions.close') }}</el-button>
        <el-button
          v-if="page"
          type="primary"
          :icon="EditPen"
          :disabled="!canEdit"
          @click="emit('edit', page)"
        >
          {{ t('scripts.actions.editPage') }}
        </el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.script-detail-drawer__header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.script-detail-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
}

.script-detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.script-detail__source-banner {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 13px;
}

.script-detail__section {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.script-detail__heading {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.script-detail__block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  min-width: 0;
}

.script-detail__block--plan {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.script-detail__plan-scene {
  font-size: 12px;
  color: var(--c-ink-muted);
}

.script-detail__block strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.script-detail__block p {
  margin: 0;
  color: var(--c-ink-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.script-detail__entry {
  margin-top: 6px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.script-detail__entry summary {
  cursor: pointer;
  color: var(--c-ink-primary);
  font-weight: 600;
  overflow-wrap: anywhere;
}

.script-detail__entry h4 {
  margin: 12px 0 6px;
  color: var(--c-ink-primary);
  font-size: 13px;
}

.script-detail__fields {
  margin: 6px 0 0;
}

.script-detail__fields > div {
  display: grid;
  grid-template-columns: minmax(90px, 26%) minmax(0, 1fr);
  gap: 10px;
  padding: 6px 0;
  border-bottom: 1px solid var(--c-border);
}

.script-detail__fields > div:last-child {
  border-bottom: 0;
}

.script-detail__fields dt {
  color: var(--c-ink-muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.script-detail__fields dd {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 13px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.55;
}

.script-technical-details {
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-muted);
  font-size: 13px;
}

.script-technical-details summary {
  cursor: pointer;
  font-weight: 500;
}

.script-technical-details .script-detail__block {
  margin-top: 8px;
}

.script-detail-drawer__footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}
</style>
