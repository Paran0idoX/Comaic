<script setup lang="ts">
import { ArrowDown, ArrowRight, ArrowUp, Delete, RefreshLeft, WarningFilled } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ImagePromptType, ImageSpec } from '@/api/imageSpecs'
import type { VisualAsset, VisualEntityType } from '@/api/visualSettings'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import type { ReferencePlanData } from '@/components/workspace/referencePlan'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { formatReferenceSlotLabel } from '@/utils/comfyWorkflowParser'
import { thumbnailUrl } from '@/utils/imageUrl'

export type ManualSpecCreateTarget = {
  page_id: number
  page_no: number
  prompt_type: ImagePromptType
  plan_beat?: string | null
  script_scene_name?: string | null
  script_visual_description?: string | null
  script_composition?: string | null
  script_dialogue?: string | null
}

// 单页 ImageSpec 人工编辑与手动创建抽屉：支持修改已有规格或无 LLM 直接创建人工版本，内置未保存拦截与脚本参考摘要。
const props = defineProps<{
  visible: boolean
  spec: ImageSpec | null
  createTarget?: ManualSpecCreateTarget | null
  pageContext?: Partial<ManualSpecCreateTarget> | null
  approvedAssets: VisualAsset[]
  assetOwnerLabel: (asset: VisualAsset) => string
  labelFormat?: 'image_N' | 'picture_N' | 'bracket_N'
  saving?: boolean
  resetting?: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  save: [
    specId: number,
    payload: {
      positive_prompt: string
      reference_asset_ids: number[]
    },
  ]
  create: [
    pageId: number,
    payload: {
      prompt_type: ImagePromptType
      positive_prompt: string
      reference_asset_ids: number[]
    },
  ]
  reset: [specId: number]
}>()

const { locale, t, te } = useI18n()

const referenceSlotLabel = (index: number) =>
  formatReferenceSlotLabel(
    index + 1,
    selectedAssets.value.length,
    props.labelFormat ?? 'image_N',
    locale.value === 'en' ? 'en' : 'zh',
  )

const positivePrompt = ref('')
const selectedAssetIds = ref<number[]>([])
const baselinePrompt = ref('')
const baselineAssetIds = ref<number[]>([])
const assetFilter = ref<'all' | VisualEntityType>('all')
const assetToAdd = ref<number | null>(null)
const droppedUnapprovedCount = ref(0)
const promptTouched = ref(false)
const contextExpanded = ref(false)

const isCreateMode = computed(() => props.spec === null && Boolean(props.createTarget))
const hasTarget = computed(() => props.spec !== null || Boolean(props.createTarget))

const activePageNo = computed(() => props.spec?.page_no ?? props.createTarget?.page_no ?? null)
const activePromptType = computed<ImagePromptType | null>(
  () => props.spec?.prompt_type ?? props.createTarget?.prompt_type ?? null,
)

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const approvedAssetMap = computed(() => {
  const map = new Map<number, VisualAsset>()
  for (const asset of props.approvedAssets) {
    map.set(asset.id, asset)
  }
  return map
})

const extractInitialAssetState = (
  spec: ImageSpec | null,
): { ids: number[]; droppedCount: number } => {
  if (!spec) return { ids: [], droppedCount: 0 }
  const plan = (spec.spec?.reference_plan ?? null) as ReferencePlanData | null
  const items = Array.isArray(plan?.items) ? plan.items : []
  const ids: number[] = []
  const droppedIds = new Set<number>()
  for (const item of items) {
    const id = typeof item.asset_id === 'number' ? item.asset_id : null
    if (id === null) continue
    if (approvedAssetMap.value.has(id)) {
      if (!ids.includes(id)) ids.push(id)
    } else {
      droppedIds.add(id)
    }
  }
  return { ids, droppedCount: droppedIds.size }
}

const sameIdList = (left: readonly number[], right: readonly number[]) =>
  left.length === right.length && left.every((value, idx) => value === right[idx])

const syncBaseline = () => {
  baselinePrompt.value = positivePrompt.value
  baselineAssetIds.value = [...selectedAssetIds.value]
}

const staleReasons = computed(() =>
  props.spec?.spec_stale ? [...new Set(props.spec.stale_reasons ?? [])] : [],
)
const specWarnings = computed(() => props.spec?.warnings ?? [])

const scriptContext = computed(() => {
  const fallback = props.createTarget ?? props.pageContext ?? null
  return {
    planBeat: props.spec?.plan_beat ?? fallback?.plan_beat ?? null,
    sceneName: props.spec?.script_scene_name ?? fallback?.script_scene_name ?? null,
    visualDescription:
      props.spec?.script_visual_description ?? fallback?.script_visual_description ?? null,
    composition: props.spec?.script_composition ?? fallback?.script_composition ?? null,
    dialogue: props.spec?.script_dialogue ?? fallback?.script_dialogue ?? null,
  }
})

const contextWarningCount = computed(() => staleReasons.value.length + specWarnings.value.length)
const hasScriptFields = computed(() =>
  Boolean(
    scriptContext.value.planBeat ||
      scriptContext.value.sceneName ||
      scriptContext.value.visualDescription ||
      scriptContext.value.composition ||
      scriptContext.value.dialogue,
  ),
)
const hasScriptContext = computed(() => hasScriptFields.value || contextWarningCount.value > 0)

watch(
  () =>
    [
      props.visible,
      props.spec?.id ?? null,
      props.createTarget?.page_id ?? null,
      props.createTarget?.prompt_type ?? null,
    ] as const,
  ([visible]) => {
    if (!visible || !hasTarget.value) return
    if (props.spec) {
      const initialAssets = extractInitialAssetState(props.spec)
      positivePrompt.value = props.spec.positive_prompt ?? ''
      selectedAssetIds.value = initialAssets.ids
      droppedUnapprovedCount.value = initialAssets.droppedCount
    } else {
      positivePrompt.value = ''
      selectedAssetIds.value = []
      droppedUnapprovedCount.value = 0
    }
    syncBaseline()
    promptTouched.value = false
    assetFilter.value = 'all'
    assetToAdd.value = null
    contextExpanded.value = isCreateMode.value || contextWarningCount.value > 0
  },
  { immediate: true },
)

/** 将后端告警（含原始 code 前缀）翻译为普通创作者易懂的提示文案，避免界面裸露内部错误码。 */
const formatSpecWarning = (warning: { code?: string | null; message?: string | null }): string => {
  const rawCode = (warning.code ?? '').trim()
  const rawMsg = (warning.message ?? '').trim()
  const codeFromMsg =
    !rawCode && rawMsg.includes(':') ? rawMsg.slice(0, rawMsg.indexOf(':')).trim() : ''
  const effectiveCode = rawCode || codeFromMsg
  const shortCode = effectiveCode.startsWith('image_spec.')
    ? effectiveCode.slice('image_spec.'.length)
    : effectiveCode
  const subject =
    rawMsg.includes(':') && (rawMsg.startsWith(effectiveCode) || rawMsg.startsWith('image_spec.'))
      ? rawMsg.slice(rawMsg.indexOf(':') + 1).trim()
      : ''
  if (shortCode && te(`referenceInputs.${shortCode}`)) {
    const label = t(`referenceInputs.${shortCode}`)
    return subject ? `${label}：${subject}` : label
  }
  if (shortCode && te(`imageSpecs.warnings.${shortCode}`)) {
    const label = t(`imageSpecs.warnings.${shortCode}`)
    return subject ? `${label}：${subject}` : label
  }
  return rawMsg || rawCode || t('imageSpecs.editor.contextFields.planWarnings')
}

const isDirty = computed(
  () =>
    props.visible &&
    hasTarget.value &&
    (positivePrompt.value !== baselinePrompt.value ||
      !sameIdList(selectedAssetIds.value, baselineAssetIds.value)),
)

watch(
  () => props.approvedAssets,
  () => {
    if (!props.visible || !props.spec || isDirty.value) return
    const initialAssets = extractInitialAssetState(props.spec)
    selectedAssetIds.value = initialAssets.ids
    droppedUnapprovedCount.value = initialAssets.droppedCount
    syncBaseline()
  },
)

const unsavedGuard = useUnsavedGuard({
  isDirty,
  title: () => t('imageSpecs.editor.discardTitle'),
  message: () => t('imageSpecs.editor.discardMessage'),
  confirmLabel: () => t('imageSpecs.editor.discardConfirm'),
  cancelLabel: () => t('imageSpecs.editor.discardCancel'),
})

const selectedAssets = computed(() =>
  selectedAssetIds.value
    .map((id) => approvedAssetMap.value.get(id))
    .filter((asset): asset is VisualAsset => asset !== undefined),
)

const availableAssets = computed(() =>
  props.approvedAssets.filter((asset) => {
    if (selectedAssetIds.value.includes(asset.id)) return false
    if (assetFilter.value !== 'all' && asset.entity_type !== assetFilter.value) return false
    return true
  }),
)

const roleLabel = (role: string) => {
  const key = `visualSettings.roleLabels.${role}`
  return te(key) ? t(key) : role
}

const entityLabel = (entityType: VisualEntityType) => {
  const key = `visualSettings.entityLabels.${entityType}`
  return te(key) ? t(key) : entityType
}

const staleReasonText = (reason: string) => {
  const key = `imageSpecs.freshness.reasons.${reason}`
  return te(key) ? t(key) : t('imageSpecs.freshness.reasons.inputs_changed')
}

const assetOptionLabel = (asset: VisualAsset) =>
  `${entityLabel(asset.entity_type)} · ${props.assetOwnerLabel(asset)} · ${roleLabel(asset.role)} (v${asset.version})`

const addSelectedAsset = (pickedId?: number | null) => {
  const targetId = pickedId !== undefined ? pickedId : assetToAdd.value
  if (targetId === null) return
  if (!selectedAssetIds.value.includes(targetId)) {
    selectedAssetIds.value = [...selectedAssetIds.value, targetId]
  }
  assetToAdd.value = null
}

const removeAssetAt = (index: number) => {
  selectedAssetIds.value = selectedAssetIds.value.filter((_, idx) => idx !== index)
}

const moveAsset = (index: number, delta: -1 | 1) => {
  const nextIndex = index + delta
  if (nextIndex < 0 || nextIndex >= selectedAssetIds.value.length) return
  const next = [...selectedAssetIds.value]
  const current = next[index]
  const target = next[nextIndex]
  if (current === undefined || target === undefined) return
  next[index] = target
  next[nextIndex] = current
  selectedAssetIds.value = next
}

const promptError = computed(() =>
  promptTouched.value && positivePrompt.value.trim().length === 0
    ? t('imageSpecs.editor.positivePromptRequired')
    : '',
)

const canSave = computed(
  () =>
    hasTarget.value &&
    positivePrompt.value.trim().length > 0 &&
    !props.saving &&
    !props.resetting,
)

const submit = () => {
  promptTouched.value = true
  if (!canSave.value) return
  const trimmedPrompt = positivePrompt.value.trim()
  if (props.spec) {
    emit('save', props.spec.id, {
      positive_prompt: trimmedPrompt,
      reference_asset_ids: [...selectedAssetIds.value],
    })
    return
  }
  if (props.createTarget) {
    emit('create', props.createTarget.page_id, {
      prompt_type: props.createTarget.prompt_type,
      positive_prompt: trimmedPrompt,
      reference_asset_ids: [...selectedAssetIds.value],
    })
  }
}

const requestClose = async (): Promise<boolean> => {
  if (props.saving || props.resetting) return false
  if (isDirty.value) {
    const confirmed = await unsavedGuard.confirmDiscard()
    if (!confirmed) return false
  }
  syncBaseline()
  emit('update:visible', false)
  return true
}

const handleBeforeClose = (done: () => void) => {
  void requestClose().then((ok) => {
    if (ok) done()
  })
}

const handleKeydown = (event: KeyboardEvent) => {
  if (!props.visible) return
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault()
    submit()
  }
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', handleKeydown)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', handleKeydown)
  }
})

defineExpose({
  isDirty,
  isCreateMode,
  droppedUnapprovedCount,
  requestClose,
  handleKeydown,
  syncBaseline,
})
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(720px, 96vw)"
    class="spec-editor-drawer"
    :before-close="handleBeforeClose"
    append-to-body
  >
    <template #header>
      <div class="spec-editor-drawer__header">
        <div class="spec-editor-drawer__title-row">
          <h2>
            {{ isCreateMode ? t('imageSpecs.editor.createTitle') : t('imageSpecs.editor.title') }}
          </h2>
          <PageFolioBadge v-if="activePageNo !== null" :page-no="activePageNo" />
          <el-tag v-if="activePromptType" size="small">
            {{ t(`imageSpecs.promptTypes.${activePromptType}`) }}
          </el-tag>
          <el-tag v-if="spec?.source === 'manual'" size="small" type="primary" effect="plain">
            {{ t('imageSpecs.source.manual') }}
          </el-tag>
          <span v-if="isDirty" class="spec-editor-drawer__dirty-pill">
            {{ t('imageSpecs.editor.unsavedBadge') }}
          </span>
        </div>
        <p class="spec-editor-drawer__hint">
          {{ isCreateMode ? t('imageSpecs.editor.createHint') : t('imageSpecs.editor.hint') }}
        </p>
      </div>
    </template>

    <div v-if="hasTarget" class="spec-editor-drawer__body">
      <section v-if="hasScriptContext" class="spec-editor-context">
        <button
          type="button"
          class="spec-editor-context__toggle"
          :aria-expanded="contextExpanded"
          aria-controls="spec-editor-context-panel"
          @click="contextExpanded = !contextExpanded"
        >
          <el-icon class="spec-editor-context__arrow" aria-hidden="true">
            <ArrowDown v-if="contextExpanded" />
            <ArrowRight v-else />
          </el-icon>
          <span class="spec-editor-context__title">{{ t('imageSpecs.editor.contextTitle') }}</span>
          <span v-if="contextWarningCount > 0" class="spec-editor-context__warn-pill tabular">
            <el-icon aria-hidden="true"><WarningFilled /></el-icon>
            {{ contextWarningCount }}
          </span>
        </button>

        <div v-if="contextExpanded" id="spec-editor-context-panel" class="spec-editor-context__body">
          <div v-if="staleReasons.length > 0" class="spec-editor-context__alerts">
            <el-alert
              type="warning"
              :closable="false"
              :title="t('imageSpecs.editor.contextFields.staleWarnings')"
            >
              <p v-for="reason in staleReasons" :key="reason" class="spec-editor-context__alert-line">
                {{ staleReasonText(reason) }}
              </p>
            </el-alert>
          </div>
          <div v-if="specWarnings.length > 0" class="spec-editor-context__alerts">
            <el-alert
              v-for="(warning, idx) in specWarnings"
              :key="`${warning.code ?? 'warn'}-${idx}`"
              type="warning"
              :closable="false"
              :title="formatSpecWarning(warning)"
            />
          </div>
          <dl v-if="hasScriptFields" class="spec-editor-context__fields">
            <div v-if="scriptContext.sceneName" class="spec-editor-context__row">
              <dt>{{ t('imageSpecs.editor.contextFields.scene') }}</dt>
              <dd>{{ scriptContext.sceneName }}</dd>
            </div>
            <div v-if="scriptContext.planBeat" class="spec-editor-context__row">
              <dt>{{ t('imageSpecs.editor.contextFields.planBeat') }}</dt>
              <dd>{{ scriptContext.planBeat }}</dd>
            </div>
            <div v-if="scriptContext.visualDescription" class="spec-editor-context__row">
              <dt>{{ t('imageSpecs.editor.contextFields.visualDescription') }}</dt>
              <dd>{{ scriptContext.visualDescription }}</dd>
            </div>
            <div v-if="scriptContext.composition" class="spec-editor-context__row">
              <dt>{{ t('imageSpecs.editor.contextFields.composition') }}</dt>
              <dd>{{ scriptContext.composition }}</dd>
            </div>
            <div v-if="scriptContext.dialogue" class="spec-editor-context__row">
              <dt>{{ t('imageSpecs.editor.contextFields.dialogue') }}</dt>
              <dd>{{ scriptContext.dialogue }}</dd>
            </div>
          </dl>
        </div>
      </section>

      <el-form label-position="top" @submit.prevent="submit">
        <el-form-item :label="t('imageSpecs.positivePrompt')" required>
          <el-input
            v-model="positivePrompt"
            type="textarea"
            :rows="8"
            :disabled="saving || resetting"
            @blur="promptTouched = true"
          />
          <p v-if="promptError" class="spec-editor-drawer__field-error" role="alert">
            {{ promptError }}
          </p>
        </el-form-item>

        <el-form-item :label="t('imageSpecs.editor.references')">
          <div class="spec-editor-refs">
            <el-alert
              v-if="droppedUnapprovedCount > 0"
              type="info"
              :closable="false"
              :title="
                t(
                  'imageSpecs.editor.droppedUnapprovedNotice',
                  { count: droppedUnapprovedCount },
                  droppedUnapprovedCount,
                )
              "
            />
            <div class="spec-editor-refs__picker">
              <el-select
                v-model="assetFilter"
                size="small"
                class="spec-editor-refs__filter"
                :disabled="saving || resetting"
                :aria-label="t('imageSpecs.editor.categoryFilter')"
              >
                <el-option :label="t('imageSpecs.editor.allCategories')" value="all" />
                <el-option :label="t('visualSettings.entityLabels.character')" value="character" />
                <el-option :label="t('visualSettings.entityLabels.scene')" value="scene" />
                <el-option :label="t('visualSettings.entityLabels.prop')" value="prop" />
              </el-select>
              <el-select
                v-model="assetToAdd"
                size="small"
                filterable
                clearable
                class="spec-editor-refs__select"
                :disabled="saving || resetting || availableAssets.length === 0"
                :placeholder="t('imageSpecs.editor.selectAssetPlaceholder')"
                :aria-label="t('imageSpecs.editor.selectAssetLabel')"
                @change="(value: number | null) => addSelectedAsset(value)"
              >
                <el-option
                  v-for="asset in availableAssets"
                  :key="asset.id"
                  :label="assetOptionLabel(asset)"
                  :value="asset.id"
                >
                  <div class="spec-editor-refs__option">
                    <img
                      :src="thumbnailUrl(asset.object_url, 160)"
                      :alt="assetOptionLabel(asset)"
                      width="28"
                      height="28"
                      loading="lazy"
                      decoding="async"
                      class="spec-editor-refs__option-thumb"
                    />
                    <span class="spec-editor-refs__option-label">{{ assetOptionLabel(asset) }}</span>
                  </div>
                </el-option>
              </el-select>
            </div>

            <div v-if="selectedAssets.length > 0" class="spec-editor-refs__list">
              <article
                v-for="(asset, index) in selectedAssets"
                :key="asset.id"
                class="spec-editor-refs__item"
              >
                <span class="spec-editor-refs__order tabular">#{{ index + 1 }}</span>
                <span class="spec-editor-refs__slot-tag">{{ referenceSlotLabel(index) }}</span>
                <el-image
                  :src="thumbnailUrl(asset.object_url, 160)"
                  :alt="assetOptionLabel(asset)"
                  fit="contain"
                  lazy
                  class="spec-editor-refs__thumb"
                  preview-teleported
                  :preview-src-list="[asset.object_url]"
                />
                <div class="spec-editor-refs__meta">
                  <strong>{{ assetOwnerLabel(asset) }}</strong>
                  <span>
                    {{ entityLabel(asset.entity_type) }} · {{ roleLabel(asset.role) }} · v{{ asset.version }}
                  </span>
                </div>
                <div class="spec-editor-refs__actions">
                  <el-button
                    size="small"
                    circle
                    class="spec-editor-refs__action-btn"
                    :icon="ArrowUp"
                    :disabled="index === 0 || saving || resetting"
                    :aria-label="t('imageSpecs.editor.moveUp')"
                    @click="moveAsset(index, -1)"
                  />
                  <el-button
                    size="small"
                    circle
                    class="spec-editor-refs__action-btn"
                    :icon="ArrowDown"
                    :disabled="index === selectedAssets.length - 1 || saving || resetting"
                    :aria-label="t('imageSpecs.editor.moveDown')"
                    @click="moveAsset(index, 1)"
                  />
                  <el-button
                    size="small"
                    circle
                    type="danger"
                    plain
                    class="spec-editor-refs__action-btn"
                    :icon="Delete"
                    :disabled="saving || resetting"
                    :aria-label="t('projects.delete')"
                    @click="removeAssetAt(index)"
                  />
                </div>
              </article>
            </div>
            <p v-else class="spec-editor-refs__empty">
              {{ t('imageSpecs.editor.emptyReferences') }}
            </p>
          </div>
        </el-form-item>
      </el-form>
    </div>

    <template #footer>
      <div class="spec-editor-drawer__footer">
        <el-button
          v-if="!isCreateMode && spec?.source === 'manual'"
          plain
          type="warning"
          :icon="RefreshLeft"
          :loading="resetting"
          :disabled="saving"
          @click="spec && emit('reset', spec.id)"
        >
          {{ t('imageSpecs.editor.resetToCompiled') }}
        </el-button>
        <span class="spec-editor-drawer__footer-spacer" />
        <el-button :disabled="saving || resetting" @click="requestClose">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button type="primary" :loading="saving" :disabled="!canSave" @click="submit">
          {{ isCreateMode ? t('imageSpecs.editor.createManual') : t('imageSpecs.editor.saveManual') }}
        </el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.spec-editor-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.spec-editor-drawer__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-editor-drawer__title-row h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
}

.spec-editor-drawer__dirty-pill {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  font-weight: 500;
}

.spec-editor-drawer__hint {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.spec-editor-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.spec-editor-drawer__field-error {
  margin: 6px 0 0;
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
}

.spec-editor-context {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  overflow: hidden;
}

.spec-editor-context__toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 10px 12px;
  border: 0;
  background: transparent;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}

.spec-editor-context__toggle:hover {
  background: var(--c-surface-hover);
}

.spec-editor-context__arrow {
  font-size: 14px;
  color: var(--c-ink-secondary);
}

.spec-editor-context__title {
  flex: 1;
  min-width: 0;
}

.spec-editor-context__warn-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 20px;
  padding: 0 7px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  font-weight: 600;
}

.spec-editor-context__body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 170px;
  overflow-y: auto;
  padding: 0 12px 12px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface);
}

.spec-editor-context__alerts {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 10px;
}

.spec-editor-context__alert-line {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 1.5;
}

.spec-editor-context__fields {
  display: grid;
  gap: 8px;
  margin: 10px 0 0;
}

.spec-editor-context__row {
  display: grid;
  gap: 2px;
}

.spec-editor-context__row dt {
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 600;
}

.spec-editor-context__row dd {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.spec-editor-refs {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
}

.spec-editor-refs__picker {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-editor-refs__filter {
  width: 124px;
}

.spec-editor-refs__select {
  flex: 1;
  min-width: 220px;
}

.spec-editor-refs__option {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.spec-editor-refs__option-thumb {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-sm);
  object-fit: cover;
  background: var(--c-surface-subtle);
  flex-shrink: 0;
}

.spec-editor-refs__option-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.spec-editor-refs__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.spec-editor-refs__item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.spec-editor-refs__order {
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 600;
  min-width: 24px;
}

.spec-editor-refs__slot-tag {
  padding: 1px 6px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.spec-editor-refs__thumb {
  width: 48px;
  height: 48px;
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  flex-shrink: 0;
}

.spec-editor-refs__meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.spec-editor-refs__meta strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.spec-editor-refs__meta span {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.spec-editor-refs__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.spec-editor-refs__action-btn {
  min-width: 32px;
  min-height: 32px;
}

.spec-editor-refs__empty {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
}

.spec-editor-drawer__footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-editor-drawer__footer-spacer {
  flex: 1;
}
</style>
