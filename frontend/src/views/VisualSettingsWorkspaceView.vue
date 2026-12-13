<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Check,
  Collection,
  InfoFilled,
  Picture,
  Plus,
  Setting,
} from '@element-plus/icons-vue'
import { storeToRefs } from 'pinia'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import { listImageGenerationTools, type ImageGenerationTool } from '@/api/imageGeneration'
import type { Project } from '@/api/projects'
import {
  listOutlineReferenceCharacters,
  listProjectReferenceCharacters,
  type ReferenceCharacter,
  type ReferenceTask,
} from '@/api/references'
import {
  listProjectScriptTasks,
  listScriptTaskCharacters,
  listScriptTaskScenes,
  type ScriptCharacter,
  type ScriptScene,
  type ScriptTask,
} from '@/api/scripts'
import {
  assignOutfitVariant,
  createOutfit,
  createSceneVersion,
  deleteConfigurationDraft,
  getConfigurationUsage,
  listOutfits,
  listSceneVersions,
  listVisualAssets,
  selectSceneVisualVersion,
  setConfigurationStatus,
  updateOutlineCharacterVisualType,
  type CharacterVisualType,
  type OutfitVariant,
  type SceneVisualVersion,
  type VisualAsset,
} from '@/api/visualSettings'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import ReferenceLibrary from '@/components/referenceLibrary/ReferenceLibrary.vue'
import {
  buildBindingLookups,
  buildSceneVersionPayload,
  formatArrayText,
  normalizeCharacterVisualType,
  parseJsonArray,
  parseValidCharacterVisualType,
  parseVisualSettingsTab,
  resolveAutoApplyCharacterForDraftOutfit,
  resolveAutoApplySceneForDraftVersion,
  resolveEditedArray,
  type VisualSettingsTab,
} from '@/components/visualSettings/visualSettingsUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
import type { StageStatusItem } from '@/components/workspace/stageStatus'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import VisualSettingDetails from '@/components/workspace/VisualSettingDetails.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { normalizeActivityStatus, positiveId as queryId } from '@/utils/workspaceActivity'

const { locale, t } = useI18n()
const isZhLocale = computed(() => String(locale?.value ?? 'zh').toLowerCase().startsWith('zh'))
const listSeparator = computed(() => (isZhLocale.value ? '、' : ', '))

const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const { selectedProjectId } = storeToRefs(projectContext)

const tasks = ref<ScriptTask[]>([])
const characters = ref<ScriptCharacter[]>([])
const scenes = ref<ScriptScene[]>([])
const outfits = ref<OutfitVariant[]>([])
const sceneVersions = ref<SceneVisualVersion[]>([])
const assets = ref<VisualAsset[]>([])
const generationTools = ref<ImageGenerationTool[]>([])
const outlineCharacters = ref<ReferenceCharacter[]>([])
const projectOutlineCharacters = ref<ReferenceCharacter[]>([])
const selectedTaskId = ref<number | null>(null)
const loading = ref(false)
const taskVisualLoading = ref(false)
const projectManagerVisible = ref(false)

type SettingKind = 'outfit' | 'scene'
type SettingVersion = OutfitVariant | SceneVisualVersion

const savingConfiguration = ref<SettingKind | null>(null)
const savingCharacterTypeIds = ref<number[]>([])
const approvingOutfitId = ref<number | null>(null)
const approvingDraftKey = ref<string | null>(null)
const activeBibleTab = ref<VisualSettingsTab>(parseVisualSettingsTab(route.query.tab))
const libraryStatusFilter = ref<'draft' | 'approved' | 'archived' | 'all'>('draft')
const versionLibraryDrawer = ref(false)
const faceEvalExpanded = ref<string[]>([])
const removingConfiguration = ref<string | null>(null)
const batchApprovingKind = ref<SettingKind | null>(null)

const openVersionLibrary = (status?: 'draft' | 'approved' | 'archived' | 'all') => {
  if (status) libraryStatusFilter.value = status
  versionLibraryDrawer.value = true
}

const outfitDialog = ref(false)
const sceneDialog = ref(false)
const outfitEditorProjectId = ref<number | null>(null)
const sceneEditorProjectId = ref<number | null>(null)
const detailsDialog = ref(false)
const detailKind = ref<SettingKind>('outfit')
const detailVersion = ref<SettingVersion | null>(null)
const bindingCharacterId = ref<number | null>(null)
const bindingSceneId = ref<number | null>(null)

type SettingEditTarget = {
  id: number
  taskId: number
  previousVersionId: number | null
  label: string
}
const outfitEditTarget = ref<SettingEditTarget | null>(null)
const sceneEditTarget = ref<SettingEditTarget | null>(null)

const outfitForm = reactive({
  outline_character_id: null as number | null,
  key: '',
  name: '',
  garments: '',
  colors: '',
  materials: '',
  accessories: '',
  negative_constraints: '',
  layer_order: '[]',
  patterns: '[]',
  trigger_tokens: '[]',
})
const copiedOutfit = ref<OutfitVariant | null>(null)

const sceneForm = reactive({
  script_scene_id: null as number | null,
  landmarks: '',
  object_states: '{}',
  spatial_relations: '{}',
  lighting_state: '{}',
  camera_presets: '[]',
  color_palette: '[]',
})
const copiedScene = ref<SceneVisualVersion | null>(null)

const canApplyOutfit = computed(
  () =>
    outfitEditTarget.value !== null &&
    selectedProjectId.value === outfitEditorProjectId.value &&
    selectedTaskId.value === outfitEditTarget.value.taskId &&
    characters.value.some(
      (item) =>
        item.id === outfitEditTarget.value?.id &&
        item.outline_character_id === outfitForm.outline_character_id,
    ),
)
const canApplyScene = computed(
  () =>
    sceneEditTarget.value !== null &&
    selectedProjectId.value === sceneEditorProjectId.value &&
    selectedTaskId.value === sceneEditTarget.value.taskId &&
    sceneForm.script_scene_id === sceneEditTarget.value.id &&
    scenes.value.some((item) => item.id === sceneEditTarget.value?.id),
)

let projectLoadSequence = 0
let taskLoadSequence = 0
let lastWarnedUnavailableTaskKey: string | null = null
const CHARACTER_VISUAL_TYPES: readonly CharacterVisualType[] = [
  'realistic_human',
  'stylized_human',
  'non_human',
]

const copyData = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T
const arrayText = formatArrayText

// 预计算绑定 O(1) 查找表，消除表格模板渲染期 O(N×M) 的 filter/find 遍历。
const bindingLookups = computed(() =>
  buildBindingLookups(characters.value, scenes.value, outfits.value, sceneVersions.value),
)

const outlineCharacterOptions = computed(() => {
  const values = new Map<
    number,
    { id: number; label: string; character_key: string; visual_type: CharacterVisualType }
  >()
  outlineCharacters.value.forEach((character) => {
    values.set(character.id, {
      id: character.id,
      label: character.name,
      character_key: character.character_key,
      visual_type: normalizeCharacterVisualType(character.visual_type),
    })
  })
  characters.value.forEach((item) => {
    if (item.outline_character_id) {
      const existing = values.get(item.outline_character_id)
      // 分段角色未附带有效评测类型时保留大纲基准值，避免覆盖已配置的写实/非人类型。
      const visualType =
        parseValidCharacterVisualType(item.outline_character?.visual_type) ??
        existing?.visual_type ??
        'stylized_human'
      values.set(item.outline_character_id, {
        id: item.outline_character_id,
        label: item.name,
        character_key: item.character_key,
        visual_type: visualType,
      })
    }
  })
  return [...values.values()]
})

const referenceCharacterProps = computed(() =>
  projectOutlineCharacters.value.map((character) => ({ id: character.id, label: character.name })),
)

const unresolvedOutfitCount = computed(
  () =>
    characters.value.filter((character) => {
      const selected =
        character.outfit_variant_id !== null
          ? bindingLookups.value.outfitById.get(character.outfit_variant_id)
          : undefined
      return selected?.status !== 'approved'
    }).length,
)

const unresolvedSceneCount = computed(
  () =>
    scenes.value.filter((scene) => {
      const selected =
        scene.selected_visual_version_id !== null
          ? bindingLookups.value.sceneVersionById.get(scene.selected_visual_version_id)
          : undefined
      return selected?.status !== 'approved'
    }).length,
)

const unresolvedBindingCount = computed(
  () => unresolvedOutfitCount.value + unresolvedSceneCount.value,
)

// 场景版本归属于脚本任务；项目级缓存仍供参考素材复用，审核列表与批量确认共用任务范围。
const librarySceneVersions = computed(() => {
  if (selectedTaskId.value == null) return sceneVersions.value
  const sceneIds = new Set(
    scenes.value.filter((scene) => scene.task_id === selectedTaskId.value).map((scene) => scene.id),
  )
  return sceneVersions.value.filter((item) => sceneIds.has(item.script_scene_id))
})

const draftOutfits = computed(() => outfits.value.filter((item) => item.status === 'draft'))
const draftScenes = computed(() =>
  librarySceneVersions.value.filter((item) => item.status === 'draft'),
)
const boundDraftOutfits = computed(() => {
  const map = new Map<number, OutfitVariant>()
  for (const character of characters.value) {
    if (character.outfit_variant_id === null) continue
    const outfit = bindingLookups.value.outfitById.get(character.outfit_variant_id)
    if (outfit?.status === 'draft') map.set(outfit.id, outfit)
  }
  return [...map.values()]
})
const boundDraftScenes = computed(() => {
  const map = new Map<number, SceneVisualVersion>()
  for (const scene of scenes.value) {
    if (scene.selected_visual_version_id === null) continue
    const version = bindingLookups.value.sceneVersionById.get(scene.selected_visual_version_id)
    if (version?.status === 'draft') map.set(version.id, version)
  }
  return [...map.values()]
})
const pendingDraftCount = computed(() => draftOutfits.value.length + draftScenes.value.length)
const editableAssets = computed(() =>
  assets.value.filter(
    (asset) =>
      ['character', 'scene', 'prop'].includes(asset.entity_type) && asset.status !== 'archived',
  ),
)

const filterByLibraryStatus = <T extends { status: string }>(items: T[]) =>
  libraryStatusFilter.value === 'all'
    ? items.filter((item) => item.status !== 'archived')
    : items.filter((item) => item.status === libraryStatusFilter.value)

const filteredOutfits = computed(() => filterByLibraryStatus(outfits.value))
const filteredSceneVersions = computed(() => filterByLibraryStatus(librarySceneVersions.value))

const workspaceQuery = computed(() => ({
  ...route.query,
  project_id: selectedProjectId.value == null ? undefined : String(selectedProjectId.value),
  script_task_id: selectedTaskId.value == null ? undefined : String(selectedTaskId.value),
}))

const imageSpecsHandoffTo = computed<RouteLocationRaw>(() => ({
  path: '/image-specs',
  query: {
    project_id: selectedProjectId.value == null ? undefined : String(selectedProjectId.value),
    script_task_id: selectedTaskId.value == null ? undefined : String(selectedTaskId.value),
  },
}))

/** 通用参考任务记录固定归属，页面切换后任务中心仍可准确定位到原对象。 */
const syncReferenceImageActivity = (task: ReferenceTask, scriptTaskId: number | null) => {
  const knownActivity = activityCenter.activities?.find(
    (activity) => activity.id === `reference-image-${task.id}` && activity.projectId === task.project_id,
  )
  const originalScriptTaskId = knownActivity?.scriptTaskId ?? scriptTaskId ?? null
  const query = {
    project_id: String(task.project_id),
    script_task_id: originalScriptTaskId ? String(originalScriptTaskId) : undefined,
    character_id: task.entity_type === 'character' && task.entity_id ? String(task.entity_id) : undefined,
    reference_subject_id: task.reference_subject_id ? String(task.reference_subject_id) : undefined,
    scene_visual_version_id:
      task.entity_type === 'scene' && task.entity_id ? String(task.entity_id) : undefined,
    reference_task_id: String(task.id),
    reference_task_kind: 'referenceImage',
    reference_category: task.entity_type,
    tab: 'references',
  }
  activityCenter.upsertActivity({
    id: `reference-image-${task.id}`,
    kind: 'referenceImage',
    label: task.subject_name || task.character_name || t('referenceLibrary.title'),
    status: normalizeActivityStatus(task.status),
    progress: task.progress.total
      ? Math.min(
          100,
          Math.round((((task.progress.completed || 0) + (task.progress.failed || 0)) / task.progress.total) * 100),
        )
      : 0,
    route: router.resolve({ path: '/visual-settings', query }).fullPath,
    projectId: task.project_id,
    jobId: jobsStore.getLatestJobForTarget('reference_generation_task', task.id)?.id,
    scriptTaskId: originalScriptTaskId ?? undefined,
    characterId: task.entity_type === 'character' ? (task.entity_id ?? undefined) : undefined,
    referenceSubjectId: task.reference_subject_id ?? undefined,
    entityType: task.entity_type,
    referenceTaskId: task.id,
    updatedAt: task.updated_at,
  })
}

const handleReferenceSceneBound = (sceneId: number, subjectId: number | null) => {
  const scene = bindingLookups.value.sceneById.get(sceneId)
  if (scene) Object.assign(scene, { reference_subject_id: subjectId })
}

const readinessItems = computed<StageStatusItem[]>(() => [
  {
    key: 'assignments',
    label: t('visualSettings.readiness.assignments'),
    detail:
      selectedTaskId.value === null
        ? t('visualSettings.readiness.startScripts')
        : characters.value.length + scenes.value.length === 0
          ? t('ux.notRequired')
          : unresolvedBindingCount.value === 0
            ? t('visualSettings.readiness.complete')
            : t(
                'visualSettings.readiness.assignmentPending',
                { count: unresolvedBindingCount.value },
                unresolvedBindingCount.value,
              ),
    status:
      selectedTaskId.value === null
        ? 'notStarted'
        : characters.value.length + scenes.value.length === 0
          ? 'notRequired'
          : unresolvedBindingCount.value === 0
            ? 'ready'
            : 'blocked',
    to:
      selectedTaskId.value === null
        ? { path: '/scripts', query: { project_id: selectedProjectId.value ?? undefined } }
        : { path: '/visual-settings', query: { ...workspaceQuery.value, tab: 'bindings' } },
    actionLabel: t(
      selectedTaskId.value === null
        ? 'scripts.actions.generateBatch'
        : 'visualSettings.readiness.review',
    ),
  },
  {
    key: 'references',
    label: t('referenceLibrary.title'),
    detail:
      editableAssets.value.length === 0
        ? t('ux.notStarted')
        : t('referenceLibrary.confirmedCount', {
            count: editableAssets.value.filter((asset) => asset.status === 'approved').length,
          }),
    status:
      editableAssets.value.length === 0
        ? 'notStarted'
        : editableAssets.value.some((asset) => asset.status === 'draft')
          ? 'pending'
          : 'ready',
    to: { path: '/visual-settings', query: { ...workspaceQuery.value, tab: 'references' } },
    actionLabel: t('ux.uploadExisting'),
  },
  {
    key: 'drafts',
    label: t('visualSettings.readiness.drafts'),
    detail:
      outfits.value.length + librarySceneVersions.value.length === 0
        ? t('ux.notStarted')
        : t('visualSettings.readiness.draftCount', { count: pendingDraftCount.value }),
    status:
      outfits.value.length + librarySceneVersions.value.length === 0
        ? 'notStarted'
        : pendingDraftCount.value === 0
          ? 'ready'
          : 'pending',
    to:
      selectedTaskId.value === null && outfits.value.length + librarySceneVersions.value.length === 0
        ? { path: '/scripts', query: { project_id: selectedProjectId.value ?? undefined } }
        : { path: '/visual-settings', query: { ...workspaceQuery.value, tab: 'bindings' } },
    onAction:
      selectedTaskId.value === null && outfits.value.length + librarySceneVersions.value.length === 0
        ? undefined
        : () => {
            if (selectedTaskId.value === null || unresolvedBindingCount.value === 0) {
              openVersionLibrary('draft')
            }
          },
    actionLabel: t(
      selectedTaskId.value === null && outfits.value.length + librarySceneVersions.value.length === 0
        ? 'scripts.actions.generateBatch'
        : 'visualSettings.readiness.review',
    ),
  },
])

const sceneVersionLabel = (version: SceneVisualVersion) => {
  const scene = bindingLookups.value.sceneById.get(version.script_scene_id)
  return scene ? `${scene.name} · v${version.version}` : `v${version.version}`
}

const statusTagType = (status: string) => {
  if (status === 'approved') return 'success'
  if (status === 'archived') return 'info'
  return 'warning'
}

const openSettingDetails = (kind: SettingKind, value: SettingVersion, targetId?: number) => {
  detailKind.value = kind
  detailVersion.value = copyData(value)
  bindingCharacterId.value = kind === 'outfit' ? (targetId ?? null) : null
  bindingSceneId.value = kind === 'scene' ? (targetId ?? null) : null
  detailsDialog.value = true
}

const bindingCharacterOptions = computed(() => {
  if (detailKind.value !== 'outfit' || !detailVersion.value) return []
  const outfit = detailVersion.value as OutfitVariant
  return characters.value.filter(
    (item) => item.outline_character_id === outfit.outline_character_id,
  )
})

const canUseVersion = computed(() => {
  const item = detailVersion.value
  if (!item || item.status !== 'approved' || item.project_id !== selectedProjectId.value) return false
  if (detailKind.value === 'outfit') {
    return bindingCharacterOptions.value.some(
      (character) => character.id === bindingCharacterId.value,
    )
  }
  if (detailKind.value === 'scene') {
    return bindingLookups.value.sceneById.has((item as SceneVisualVersion).script_scene_id)
  }
  return false
})

const useSettingVersion = async () => {
  const item = detailVersion.value
  if (!item || !canUseVersion.value) return
  if (detailKind.value === 'outfit') {
    const character = bindingCharacterOptions.value.find(
      (entry) => entry.id === bindingCharacterId.value,
    )
    if (character) await assignCharacterOutfit(character, item.id)
  } else if (detailKind.value === 'scene') {
    const scene = bindingLookups.value.sceneById.get((item as SceneVisualVersion).script_scene_id)
    if (scene) await assignSceneVersion(scene, item.id)
  }
}

const openOutfitEditor = (item?: OutfitVariant, characterId?: number | null) => {
  copiedOutfit.value = item ? copyData(item) : null
  outfitEditorProjectId.value = item?.project_id ?? selectedProjectId.value
  // 只继承用户点开的分段角色，不按同名或相同大纲角色猜测应用范围。
  const character = characters.value.find(
    (entry) =>
      entry.id === characterId && (!item || entry.outline_character_id === item.outline_character_id),
  )
  outfitEditTarget.value =
    character && selectedTaskId.value !== null
      ? {
          id: character.id,
          taskId: selectedTaskId.value,
          previousVersionId: character.outfit_variant_id,
          label: `${character.name} · ${t('scripts.sections.sectionNo', { sectionNo: character.section_no ?? '?' })}`,
        }
      : null
  Object.assign(outfitForm, {
    outline_character_id: item?.outline_character_id ?? character?.outline_character_id ?? null,
    key: item?.key ?? `manual_${crypto.randomUUID()}`,
    name: item?.name ?? '',
    garments: arrayText(item?.garment_components ?? []),
    colors: arrayText(item?.colors ?? []),
    materials: arrayText(item?.materials ?? []),
    accessories: arrayText(item?.accessories ?? []),
    negative_constraints: item?.negative_constraints ?? '',
    layer_order: JSON.stringify(item?.layer_order ?? [], null, 2),
    patterns: JSON.stringify(item?.patterns ?? [], null, 2),
    trigger_tokens: JSON.stringify(item?.trigger_tokens ?? [], null, 2),
  })
  outfitDialog.value = true
}

const openSceneEditor = (item?: SceneVisualVersion, sceneId?: number | null) => {
  copiedScene.value = item ? copyData(item) : null
  sceneEditorProjectId.value = item?.project_id ?? selectedProjectId.value
  const scene = scenes.value.find(
    (entry) => entry.id === sceneId && (!item || entry.id === item.script_scene_id),
  )
  sceneEditTarget.value =
    scene && selectedTaskId.value !== null
      ? {
          id: scene.id,
          taskId: selectedTaskId.value,
          previousVersionId: scene.selected_visual_version_id,
          label: scene.name,
        }
      : null
  Object.assign(sceneForm, {
    script_scene_id: item?.script_scene_id ?? scene?.id ?? null,
    landmarks: arrayText(item?.landmarks ?? []),
    spatial_relations: JSON.stringify(item?.spatial_relations ?? {}, null, 2),
    object_states: JSON.stringify(item?.object_states ?? {}, null, 2),
    lighting_state: JSON.stringify(item?.lighting_state ?? {}, null, 2),
    camera_presets: JSON.stringify(item?.camera_presets ?? [], null, 2),
    color_palette: JSON.stringify(item?.color_palette ?? [], null, 2),
  })
  sceneDialog.value = true
}

const copySettingVersion = () => {
  if (!detailVersion.value) return
  if (detailKind.value === 'outfit') {
    openOutfitEditor(detailVersion.value as OutfitVariant, bindingCharacterId.value)
  } else {
    openSceneEditor(detailVersion.value as SceneVisualVersion, bindingSceneId.value)
  }
  detailsDialog.value = false
}

const loadProjectData = async () => {
  const projectId = selectedProjectId.value
  const requestId = ++projectLoadSequence
  if (projectId === null) return
  loading.value = true
  try {
    const result = await Promise.all([
      listProjectScriptTasks(projectId, { status: 'succeeded' }),
      listOutfits(projectId),
      listSceneVersions(projectId),
      listVisualAssets(projectId),
      listImageGenerationTools(),
      listProjectReferenceCharacters(projectId),
    ])
    if (requestId !== projectLoadSequence || projectId !== selectedProjectId.value) return
    ;[
      tasks.value,
      outfits.value,
      sceneVersions.value,
      assets.value,
      generationTools.value,
      outlineCharacters.value,
    ] = result
    projectOutlineCharacters.value = result[5]

    const requestedTaskId = queryId(route.query.script_task_id)
    const cachedTaskId = projectContext.getLastScriptTaskId?.(projectId) ?? null
    const requestedExists =
      requestedTaskId !== null && tasks.value.some((item) => item.id === requestedTaskId)
    const cachedExists =
      cachedTaskId !== null && tasks.value.some((item) => item.id === cachedTaskId)

    // 深链或本地缓存的脚本任务已失效时，立刻清理 projectContext 残留。
    if (
      (requestedTaskId !== null && !requestedExists) ||
      (cachedTaskId !== null && !cachedExists)
    ) {
      projectContext.clearLastScriptTaskId?.(projectId)
    }

    const nextTaskId =
      requestedTaskId !== null
        ? requestedExists
          ? requestedTaskId
          : null
        : route.query.activity_legacy === '1' ||
            queryId(route.query.character_id) !== null ||
            queryId(route.query.reference_task_id) !== null
          ? null
          : tasks.value.some((item) => item.id === selectedTaskId.value)
            ? selectedTaskId.value
            : cachedExists
              ? cachedTaskId
              : (tasks.value[0]?.id ?? null)

    if (requestedTaskId !== null && !requestedExists) {
      const warnKey = `${projectId}:${requestedTaskId}`
      if (lastWarnedUnavailableTaskKey !== warnKey) {
        lastWarnedUnavailableTaskKey = warnKey
        ElMessage.warning(t('visualSettings.errors.targetUnavailable'))
      }
    } else {
      lastWarnedUnavailableTaskKey = null
    }
    if (nextTaskId !== selectedTaskId.value) {
      selectedTaskId.value = nextTaskId
    } else {
      await loadTaskVisuals()
    }
  } catch (error) {
    if (requestId === projectLoadSequence && projectId === selectedProjectId.value) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    }
  } finally {
    if (requestId === projectLoadSequence) loading.value = false
  }
}

const loadTaskVisuals = async () => {
  const projectId = selectedProjectId.value
  const taskId = typeof selectedTaskId.value === 'number' ? selectedTaskId.value : null
  const requestId = ++taskLoadSequence
  if (projectId === null) return
  taskVisualLoading.value = true
  if (taskId === null) {
    characters.value = []
    scenes.value = []
    outlineCharacters.value = projectOutlineCharacters.value
    if (requestId === taskLoadSequence) taskVisualLoading.value = false
    return
  }
  try {
    const selectedTask = tasks.value.find((task) => task.id === taskId)
    const result = await Promise.all([
      listScriptTaskCharacters(taskId),
      listScriptTaskScenes(taskId),
      selectedTask?.outline_version_id
        ? listOutlineReferenceCharacters(selectedTask.outline_version_id)
        : Promise.resolve(outlineCharacters.value),
    ])
    if (
      requestId !== taskLoadSequence ||
      projectId !== selectedProjectId.value ||
      taskId !== selectedTaskId.value
    ) {
      return
    }
    ;[characters.value, scenes.value, outlineCharacters.value] = result
  } catch (error) {
    if (requestId === taskLoadSequence && projectId === selectedProjectId.value) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    }
  } finally {
    if (requestId === taskLoadSequence) taskVisualLoading.value = false
  }
}

const saveOutfit = async (apply = false) => {
  const projectId = outfitEditorProjectId.value
  if (
    projectId === null ||
    outfitForm.outline_character_id === null ||
    savingConfiguration.value !== null
  ) {
    return
  }
  if (apply && !canApplyOutfit.value) return
  const target = apply ? outfitEditTarget.value : null
  savingConfiguration.value = 'outfit'
  try {
    const created = await createOutfit(projectId, {
      outline_character_id: outfitForm.outline_character_id,
      key: outfitForm.key,
      name: outfitForm.name,
      garment_components: resolveEditedArray(
        outfitForm.garments,
        copiedOutfit.value?.garment_components,
      ),
      layer_order: parseJsonArray(outfitForm.layer_order, t('visualSettings.errors.save')),
      colors: resolveEditedArray(outfitForm.colors, copiedOutfit.value?.colors),
      materials: resolveEditedArray(outfitForm.materials, copiedOutfit.value?.materials),
      patterns: parseJsonArray(outfitForm.patterns, t('visualSettings.errors.save')),
      accessories: resolveEditedArray(outfitForm.accessories, copiedOutfit.value?.accessories),
      trigger_tokens: parseJsonArray(outfitForm.trigger_tokens, t('visualSettings.errors.save')),
      negative_constraints: outfitForm.negative_constraints,
      ...(target
        ? {
            apply_to: {
              script_character_id: target.id,
              script_task_id: target.taskId,
              expected_outfit_variant_id: target.previousVersionId,
            },
          }
        : {}),
    })
    outfitDialog.value = false
    if (projectId === selectedProjectId.value) {
      await loadProjectData()
      if (target) {
        if (selectedTaskId.value === target.taskId) activeBibleTab.value = 'bindings'
      } else {
        activeBibleTab.value = 'bindings'
        versionLibraryDrawer.value = true
        libraryStatusFilter.value = 'draft'
        openSettingDetails('outfit', created)
      }
    }
    ElMessage.success(t(target ? 'visualSettings.details.applied' : 'visualSettings.messages.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingConfiguration.value = null
  }
}

const saveScene = async (apply = false) => {
  const projectId = sceneEditorProjectId.value
  if (
    projectId === null ||
    sceneForm.script_scene_id === null ||
    savingConfiguration.value !== null
  ) {
    return
  }
  if (apply && !canApplyScene.value) return
  const target = apply ? sceneEditTarget.value : null
  savingConfiguration.value = 'scene'
  try {
    const payload = buildSceneVersionPayload(
      sceneForm,
      copiedScene.value,
      target,
      t('visualSettings.errors.save'),
    )
    const created = await createSceneVersion(projectId, payload)
    sceneDialog.value = false
    if (projectId === selectedProjectId.value) {
      await loadProjectData()
      if (target) {
        if (selectedTaskId.value === target.taskId) activeBibleTab.value = 'bindings'
      } else {
        activeBibleTab.value = 'bindings'
        versionLibraryDrawer.value = true
        libraryStatusFilter.value = 'draft'
        openSettingDetails('scene', created)
      }
    }
    ElMessage.success(t(target ? 'visualSettings.details.applied' : 'visualSettings.messages.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingConfiguration.value = null
  }
}

const approveConfig = async (kind: SettingKind, id: number) => {
  const projectId = selectedProjectId.value
  if (kind === 'outfit' && approvingOutfitId.value === id) return
  if (kind === 'outfit') approvingOutfitId.value = id
  try {
    await setConfigurationStatus(kind, id, 'approved')
    if (detailVersion.value?.id === id && detailKind.value === kind) {
      detailVersion.value.status = 'approved'
    }
    if (projectId === selectedProjectId.value) await loadProjectData()
    ElMessage.success(t('visualSettings.messages.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    if (kind === 'outfit' && approvingOutfitId.value === id) {
      approvingOutfitId.value = null
    }
  }
}

/** 草稿审核箱一键「确认并应用」：确认状态，并在任务上下文未切换且目标唯一无冲突时自动应用到当前脚本任务。 */
const approveAndApplyDraft = async (kind: SettingKind, item: SettingVersion) => {
  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  const key = `${kind}-${item.id}`
  if (
    approvingDraftKey.value !== null ||
    removingConfiguration.value !== null ||
    batchApprovingKind.value !== null
  ) {
    return
  }
  approvingDraftKey.value = key
  let statusApproved = false
  let appliedOrBound = false
  try {
    await setConfigurationStatus(kind, item.id, 'approved')
    statusApproved = true
    if (detailVersion.value?.id === item.id && detailKind.value === kind) {
      detailVersion.value.status = 'approved'
    }
    if (projectId === selectedProjectId.value) {
      const sameTaskContext = taskId === selectedTaskId.value && !taskVisualLoading.value
      if (sameTaskContext) {
        if (kind === 'outfit') {
          const outfit = item as OutfitVariant
          const alreadyBound = characters.value.some(
            (character) => character.outfit_variant_id === outfit.id,
          )
          const autoTarget = resolveAutoApplyCharacterForDraftOutfit(
            outfit,
            characters.value,
            bindingLookups.value.outfitById,
          )
          if (autoTarget) {
            await assignOutfitVariant(autoTarget.id, outfit.id)
            autoTarget.outfit_variant_id = outfit.id
            appliedOrBound = true
          } else if (alreadyBound) {
            appliedOrBound = true
          }
        } else {
          const version = item as SceneVisualVersion
          const existingScene = bindingLookups.value.sceneById.get(version.script_scene_id)
          const alreadyBound = existingScene?.selected_visual_version_id === version.id
          const autoScene = resolveAutoApplySceneForDraftVersion(
            version,
            bindingLookups.value.sceneById,
            bindingLookups.value.sceneVersionById,
          )
          if (autoScene) {
            await selectSceneVisualVersion(autoScene.id, version.id)
            autoScene.selected_visual_version_id = version.id
            appliedOrBound = true
          } else if (alreadyBound) {
            appliedOrBound = true
          }
        }
      }
      await loadProjectData()
    }
    ElMessage.success(
      t(appliedOrBound ? 'visualSettings.review.approvedAndApplied' : 'visualSettings.messages.saved'),
    )
  } catch (error) {
    if (statusApproved && projectId === selectedProjectId.value) {
      await loadProjectData()
    }
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    approvingDraftKey.value = null
  }
}

const removeConfiguration = async (kind: SettingKind, item: SettingVersion) => {
  if (
    removingConfiguration.value !== null ||
    approvingDraftKey.value !== null ||
    batchApprovingKind.value !== null ||
    item.status === 'archived'
  ) {
    return
  }
  const projectId = selectedProjectId.value
  const action = item.status === 'draft' ? 'delete' : 'archive'
  removingConfiguration.value = `${kind}-${item.id}`
  try {
    const usage = await getConfigurationUsage(kind, item.id)
    if (projectId !== selectedProjectId.value) return
    const name =
      kind === 'outfit' ? (item as OutfitVariant).name : sceneVersionLabel(item as SceneVisualVersion)
    const impact = usage.binding_count
      ? t(
          `visualSettings.review.${action}Bindings`,
          {
            count: usage.binding_count,
            names: usage.bindings
              .map((binding) => `${binding.name} (#${binding.id})`)
              .join(listSeparator.value),
          },
          usage.binding_count,
        )
      : t('visualSettings.review.noBindings')
    await ElMessageBox.confirm(
      t(`visualSettings.review.${action}Confirm`, { name, impact }),
      t(`visualSettings.review.${action}`),
      {
        type: 'warning',
        confirmButtonText: t(`visualSettings.review.${action}`),
        cancelButtonText: t('projects.cancel'),
      },
    )
    if (projectId !== selectedProjectId.value) return
    if (action === 'delete') await deleteConfigurationDraft(kind, item.id)
    else await setConfigurationStatus(kind, item.id, 'archived')
    if (projectId === selectedProjectId.value) {
      if (detailKind.value === kind && detailVersion.value?.id === item.id) {
        detailsDialog.value = false
      }
      await loadProjectData()
      ElMessage.success(t(`visualSettings.review.${action}Success`))
    }
  } catch (error) {
    if (error !== 'cancel' && error !== 'close' && projectId === selectedProjectId.value) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
    }
  } finally {
    removingConfiguration.value = null
  }
}

const approveAllDrafts = async (kind: SettingKind, scope: 'bound' | 'library' = 'library') => {
  if (
    batchApprovingKind.value !== null ||
    approvingDraftKey.value !== null ||
    removingConfiguration.value !== null
  ) {
    return
  }
  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  if ((kind === 'scene' || scope === 'bound') && taskVisualLoading.value) return
  const items =
    kind === 'outfit'
      ? scope === 'bound'
        ? boundDraftOutfits.value
        : draftOutfits.value
      : scope === 'bound'
        ? boundDraftScenes.value
        : draftScenes.value
  if (items.length === 0) return
  try {
    await ElMessageBox.confirm(
      t('visualSettings.review.approveAllConfirm', { count: items.length }, items.length),
      t('visualSettings.review.approveAll'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  // 确认弹窗期间若切换了任务，不再提交旧范围的审批。
  if (
    projectId !== selectedProjectId.value ||
    ((kind === 'scene' || scope === 'bound') &&
      (taskId !== selectedTaskId.value || taskVisualLoading.value))
  ) {
    return
  }
  batchApprovingKind.value = kind
  try {
    await Promise.all(items.map((item) => setConfigurationStatus(kind, item.id, 'approved')))
    if (projectId === selectedProjectId.value) await loadProjectData()
    ElMessage.success(
      t('visualSettings.review.approvedCount', { count: items.length }, items.length),
    )
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    batchApprovingKind.value = null
  }
}

const assignCharacterOutfit = async (character: ScriptCharacter, value: number | null) => {
  try {
    await assignOutfitVariant(character.id, value)
    character.outfit_variant_id = value
    ElMessage.success(t('visualSettings.messages.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const assignSceneVersion = async (scene: ScriptScene, value: number | null) => {
  try {
    await selectSceneVisualVersion(scene.id, value)
    scene.selected_visual_version_id = value
    ElMessage.success(t('visualSettings.messages.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleCharacterOutfitChange = (character: ScriptCharacter, value: unknown) =>
  assignCharacterOutfit(character, typeof value === 'number' ? value : null)

const handleCharacterVisualTypeChange = async (characterId: number, value: unknown) => {
  if (value !== 'realistic_human' && value !== 'stylized_human' && value !== 'non_human') {
    return
  }
  const projectId = selectedProjectId.value
  savingCharacterTypeIds.value = [...savingCharacterTypeIds.value, characterId]
  try {
    const result = await updateOutlineCharacterVisualType(characterId, value)
    if (projectId !== selectedProjectId.value) return
    characters.value.forEach((character) => {
      if (character.outline_character_id === characterId) {
        character.outline_character = {
          ...character.outline_character,
          visual_type: result.visual_type,
        }
      }
    })
    const outlineCharacter = outlineCharacters.value.find((item) => item.id === characterId)
    if (outlineCharacter) outlineCharacter.visual_type = result.visual_type
    const projectCharacter = projectOutlineCharacters.value.find((item) => item.id === characterId)
    if (projectCharacter) projectCharacter.visual_type = result.visual_type
    ElMessage.success(t('visualSettings.messages.characterTypeSaved'))
  } catch (error) {
    if (projectId === selectedProjectId.value) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.characterTypeSave')))
    }
  } finally {
    savingCharacterTypeIds.value = savingCharacterTypeIds.value.filter((id) => id !== characterId)
  }
}

const handleSceneVersionChange = (scene: ScriptScene, value: unknown) =>
  assignSceneVersion(scene, typeof value === 'number' ? value : null)

const handleProjectCreated = (project: Project) => {
  selectedProjectId.value = project.id
}

const handleScriptTaskSelection = (value?: unknown) => {
  // Element Plus clearable 兼容：将空值统一归一化为 null，避免产生 script_task_id=undefined。
  const normalized =
    value === undefined
      ? typeof selectedTaskId.value === 'number'
        ? selectedTaskId.value
        : null
      : typeof value === 'number'
        ? value
        : null
  if (selectedTaskId.value !== normalized) {
    selectedTaskId.value = normalized
  }
  if (selectedProjectId.value !== null && normalized === null) {
    projectContext.clearLastScriptTaskId?.(selectedProjectId.value)
  }
  void router.replace({
    query: { ...workspaceQuery.value, character_id: undefined, reference_task_id: undefined },
  })
}

watch(selectedProjectId, () => {
  taskLoadSequence += 1
  lastWarnedUnavailableTaskKey = null
  tasks.value = []
  characters.value = []
  scenes.value = []
  outfits.value = []
  sceneVersions.value = []
  assets.value = []
  outlineCharacters.value = []
  projectOutlineCharacters.value = []
  taskVisualLoading.value = false
  selectedTaskId.value = null
  if (selectedProjectId.value === null) {
    projectLoadSequence += 1
    loading.value = false
    return
  }
  void loadProjectData()
})

watch(selectedTaskId, (nextValue) => {
  if (nextValue === undefined) {
    selectedTaskId.value = null
    return
  }
  characters.value = []
  scenes.value = []
  if (selectedProjectId.value !== null && nextValue !== null) {
    projectContext.setLastScriptTaskId?.(selectedProjectId.value, nextValue)
  }
  void loadTaskVisuals()
})

watch(activeBibleTab, (tab) => {
  if (route.query.tab === tab) return
  if (tab === 'references' && route.query.tab === undefined) return
  void router.replace({ query: { ...route.query, tab } })
})

watch(
  () => route.query,
  (query) => {
    const nextTab = parseVisualSettingsTab(query.tab)
    if (activeBibleTab.value !== nextTab) {
      activeBibleTab.value = nextTab
    } else if (query.tab !== undefined && query.tab !== nextTab) {
      void router.replace({ query: { ...query, tab: nextTab } })
    }
    const projectId = queryId(query.project_id)
    if (projectId !== null && projectId !== selectedProjectId.value) {
      selectedProjectId.value = projectId
      return
    }
    const taskId = queryId(query.script_task_id)
    if (taskId !== null && !loading.value && taskId !== selectedTaskId.value) {
      const exists = tasks.value.some((item) => item.id === taskId)
      if (!exists && selectedProjectId.value !== null) {
        projectContext.clearLastScriptTaskId?.(selectedProjectId.value)
      }
      selectedTaskId.value = exists ? taskId : null
    }
  },
)

onMounted(async () => {
  if (route.query.tab !== undefined && route.query.tab !== activeBibleTab.value) {
    void router.replace({ query: { ...route.query, tab: activeBibleTab.value } })
  }
  const projectId = queryId(route.query.project_id)
  if (projectId !== null && projectId !== selectedProjectId.value) {
    selectedProjectId.value = projectId
  } else {
    await loadProjectData()
  }
})
</script>

<template>
  <div class="visual-settings-page" v-loading="loading || taskVisualLoading">
    <EmptyGuidance
      v-if="selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <WorkspaceContextBar
        :next-label="t('visualSettings.next.handoffToSpecs')"
        :next-to="imageSpecsHandoffTo"
        :next-disabled="selectedProjectId === null"
        :aria-label="t('visualSettings.title')"
      >
        <el-select
          v-model="selectedTaskId"
          class="script-task-select"
          clearable
          :value-on-clear="null"
          filterable
          :disabled="tasks.length === 0"
          :placeholder="t('visualSettings.scriptTaskPlaceholder')"
          :aria-label="t('visualSettings.scriptTask')"
          @change="handleScriptTaskSelection"
        >
          <template #prefix>
            <span class="selector-prefix">{{ t('visualSettings.scriptTask') }}</span>
          </template>
          <el-option
            v-for="task in tasks"
            :key="task.id"
            :label="`#${task.id} · ${t('scripts.config.pagesCount', { count: task.total_pages }, task.total_pages)}`"
            :value="task.id"
          />
        </el-select>
      </WorkspaceContextBar>

      <StageStatusStrip :items="readinessItems" />

      <el-tabs v-model="activeBibleTab" class="workspace-tabs visual-settings-tabs">
        <!-- Tab 1：参考素材库（默认首屏） -->
        <el-tab-pane name="references">
          <template #label>
            <el-icon aria-hidden="true"><Picture /></el-icon>
            <span>{{ t('visualSettings.tabs.references') }}</span>
          </template>
          <ReferenceLibrary
            :project-id="selectedProjectId"
            :script-task-id="selectedTaskId"
            :characters="referenceCharacterProps"
            :outfits="outfits"
            :current-characters="characters"
            :scenes="scenes"
            :scene-versions="sceneVersions"
            :assets="assets"
            :tools="generationTools"
            :approving-outfit-id="approvingOutfitId"
            @changed="loadProjectData"
            @task="syncReferenceImageActivity"
            @bound="handleReferenceSceneBound"
            @approve-outfit="approveConfig('outfit', $event)"
          />
        </el-tab-pane>

        <!-- Tab 2：造型与场景（融合当前任务绑定与就地确认，历史版本管理收进右侧版本库抽屉） -->
        <el-tab-pane name="bindings">
          <template #label>
            <el-icon aria-hidden="true"><Setting /></el-icon>
            <span>{{ t('visualSettings.tabs.bindings') }}</span>
            <span v-if="unresolvedBindingCount > 0" class="count-pill tabular">
              {{ unresolvedBindingCount }}
            </span>
          </template>

          <div v-if="selectedTaskId === null" class="bindings-empty-stack">
            <EmptyGuidance kind="missing-script" compact />
            <div v-if="outfits.length + sceneVersions.length > 0" class="bindings-empty-library">
              <el-button plain :icon="Collection" @click="openVersionLibrary()">
                <span>{{ t('visualSettings.tabs.library') }}</span>
                <span v-if="pendingDraftCount > 0" class="count-pill tabular btn-pill">
                  {{ pendingDraftCount }}
                </span>
              </el-button>
            </div>
          </div>

          <div v-else class="bindings-stack">
            <!-- 上区：服装绑定与就地确认 -->
            <section class="sheet section-card">
              <header class="section-card__heading section-card__heading--row">
                <div class="section-card__title-group">
                  <div class="title-with-info">
                    <h2>{{ t('visualSettings.assignments.outfitBindings') }}</h2>
                    <InfoTip
                      :content="t('visualSettings.assignments.hint')"
                      :label="t('visualSettings.assignments.outfitBindings')"
                    />
                  </div>
                  <span v-if="characters.length > 0" class="count-pill tabular">
                    {{ characters.length }}
                  </span>
                </div>
                <div class="review-toolbar">
                  <el-button
                    v-if="boundDraftOutfits.length > 0"
                    size="small"
                    type="primary"
                    plain
                    :icon="Check"
                    :loading="batchApprovingKind === 'outfit'"
                    :disabled="
                      approvingDraftKey !== null ||
                      removingConfiguration !== null ||
                      (batchApprovingKind !== null && batchApprovingKind !== 'outfit')
                    "
                    @click="approveAllDrafts('outfit', 'bound')"
                  >
                    {{ t('visualSettings.review.approveAllCount', { count: boundDraftOutfits.length }) }}
                  </el-button>
                  <el-button
                    size="small"
                    plain
                    :icon="Collection"
                    @click="openVersionLibrary()"
                  >
                    <span>{{ t('visualSettings.tabs.library') }}</span>
                    <span v-if="pendingDraftCount > 0" class="count-pill tabular btn-pill">
                      {{ pendingDraftCount }}
                    </span>
                  </el-button>
                </div>
              </header>

              <div class="section-card__body">
                <el-empty
                  v-if="characters.length === 0"
                  :image-size="56"
                  :description="t('visualSettings.assignments.emptyCharacters')"
                />

                <el-table v-else :data="characters" row-key="id" max-height="460" class="binding-table">
                  <el-table-column :label="t('visualSettings.character')" min-width="170">
                    <template #default="{ row }">
                      <strong>{{ row.name }}</strong>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.review.section')" width="84">
                    <template #default="{ row }">
                      <span class="tabular">§{{ row.section_no ?? '-' }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.outfits.title')" min-width="260">
                    <template #default="{ row }">
                      <el-select
                        class="binding-select"
                        :model-value="row.outfit_variant_id"
                        clearable
                        :value-on-clear="null"
                        :aria-label="`${row.name} · ${t('visualSettings.outfits.title')}`"
                        :placeholder="t('visualSettings.assignments.defaultOutfit')"
                        @change="handleCharacterOutfitChange(row, $event)"
                      >
                        <el-option
                          v-for="outfit in bindingLookups.characterOutfitOptions.get(row.id) ?? []"
                          :key="outfit.id"
                          :label="`${outfit.name} · v${outfit.version} · ${t(`visualSettings.status.${outfit.status}`)}`"
                          :value="outfit.id"
                        />
                      </el-select>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.details.status')" width="124">
                    <template #default="{ row }">
                      <el-tag
                        v-if="
                          row.outfit_variant_id !== null &&
                          bindingLookups.outfitById.get(row.outfit_variant_id)
                        "
                        size="small"
                        :type="
                          statusTagType(bindingLookups.outfitById.get(row.outfit_variant_id)!.status)
                        "
                      >
                        {{
                          t(
                            `visualSettings.status.${bindingLookups.outfitById.get(row.outfit_variant_id)!.status}`,
                          )
                        }}
                      </el-tag>
                      <span v-else class="binding-status-muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.actionsColumn')" min-width="240">
                    <template #default="{ row }">
                      <div class="table-row-actions">
                        <el-button
                          v-if="
                            row.outfit_variant_id !== null &&
                            bindingLookups.outfitById.get(row.outfit_variant_id)?.status === 'draft'
                          "
                          size="small"
                          type="primary"
                          plain
                          :icon="Check"
                          :loading="approvingDraftKey === `outfit-${row.outfit_variant_id}`"
                          :disabled="
                            removingConfiguration !== null ||
                            batchApprovingKind !== null ||
                            (approvingDraftKey !== null &&
                              approvingDraftKey !== `outfit-${row.outfit_variant_id}`)
                          "
                          @click="
                            approveAndApplyDraft(
                              'outfit',
                              bindingLookups.outfitById.get(row.outfit_variant_id)!,
                            )
                          "
                        >
                          {{ t('visualSettings.approve') }}
                        </el-button>
                        <el-button
                          v-if="
                            row.outfit_variant_id !== null &&
                            bindingLookups.outfitById.get(row.outfit_variant_id)
                          "
                          link
                          type="primary"
                          @click="
                            openSettingDetails(
                              'outfit',
                              bindingLookups.outfitById.get(row.outfit_variant_id)!,
                              row.id,
                            )
                          "
                        >
                          {{ t('ux.details') }}
                        </el-button>
                        <el-button
                          v-if="row.outline_character_id"
                          link
                          type="primary"
                          @click="
                            openOutfitEditor(
                              row.outfit_variant_id !== null
                                ? bindingLookups.outfitById.get(row.outfit_variant_id)
                                : undefined,
                              row.id,
                            )
                          "
                        >
                          {{ t('ux.copyAndEdit') }}
                        </el-button>
                      </div>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </section>

            <!-- 中区：场景绑定与就地确认 -->
            <section class="sheet section-card">
              <header class="section-card__heading section-card__heading--row">
                <div class="section-card__title-group">
                  <h2>{{ t('visualSettings.assignments.sceneBindings') }}</h2>
                  <span v-if="scenes.length > 0" class="count-pill tabular">
                    {{ scenes.length }}
                  </span>
                </div>
                <div v-if="boundDraftScenes.length > 0" class="review-toolbar">
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="Check"
                    :loading="batchApprovingKind === 'scene'"
                    :disabled="
                      approvingDraftKey !== null ||
                      removingConfiguration !== null ||
                      (batchApprovingKind !== null && batchApprovingKind !== 'scene')
                    "
                    @click="approveAllDrafts('scene', 'bound')"
                  >
                    {{ t('visualSettings.review.approveAllCount', { count: boundDraftScenes.length }) }}
                  </el-button>
                </div>
              </header>

              <div class="section-card__body">
                <el-empty
                  v-if="scenes.length === 0"
                  :image-size="56"
                  :description="t('visualSettings.assignments.emptyScenes')"
                />

                <el-table v-else :data="scenes" row-key="id" max-height="480" class="binding-table">
                  <el-table-column :label="t('visualSettings.scenes.scene')" min-width="210">
                    <template #default="{ row }">
                      <strong>{{ row.name }}</strong>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.scenes.title')" min-width="260">
                    <template #default="{ row }">
                      <el-select
                        class="binding-select"
                        :model-value="row.selected_visual_version_id"
                        clearable
                        :value-on-clear="null"
                        :aria-label="`${row.name} · ${t('visualSettings.scenes.title')}`"
                        :placeholder="t('visualSettings.assignments.noSceneVersion')"
                        @change="handleSceneVersionChange(row, $event)"
                      >
                        <el-option
                          v-for="version in bindingLookups.sceneVersionOptions.get(row.id) ?? []"
                          :key="version.id"
                          :label="`v${version.version} · ${t(`visualSettings.status.${version.status}`)}`"
                          :value="version.id"
                        />
                      </el-select>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.details.status')" width="124">
                    <template #default="{ row }">
                      <el-tag
                        v-if="
                          row.selected_visual_version_id !== null &&
                          bindingLookups.sceneVersionById.get(row.selected_visual_version_id)
                        "
                        size="small"
                        :type="
                          statusTagType(
                            bindingLookups.sceneVersionById.get(row.selected_visual_version_id)!
                              .status,
                          )
                        "
                      >
                        {{
                          t(
                            `visualSettings.status.${bindingLookups.sceneVersionById.get(row.selected_visual_version_id)!.status}`,
                          )
                        }}
                      </el-tag>
                      <span v-else class="binding-status-muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('visualSettings.actionsColumn')" min-width="240">
                    <template #default="{ row }">
                      <div class="table-row-actions">
                        <el-button
                          v-if="
                            row.selected_visual_version_id !== null &&
                            bindingLookups.sceneVersionById.get(row.selected_visual_version_id)
                              ?.status === 'draft'
                          "
                          size="small"
                          type="primary"
                          plain
                          :icon="Check"
                          :loading="approvingDraftKey === `scene-${row.selected_visual_version_id}`"
                          :disabled="
                            removingConfiguration !== null ||
                            batchApprovingKind !== null ||
                            (approvingDraftKey !== null &&
                              approvingDraftKey !== `scene-${row.selected_visual_version_id}`)
                          "
                          @click="
                            approveAndApplyDraft(
                              'scene',
                              bindingLookups.sceneVersionById.get(row.selected_visual_version_id)!,
                            )
                          "
                        >
                          {{ t('visualSettings.approve') }}
                        </el-button>
                        <el-button
                          v-if="
                            row.selected_visual_version_id !== null &&
                            bindingLookups.sceneVersionById.get(row.selected_visual_version_id)
                          "
                          link
                          type="primary"
                          @click="
                            openSettingDetails(
                              'scene',
                              bindingLookups.sceneVersionById.get(row.selected_visual_version_id)!,
                              row.id,
                            )
                          "
                        >
                          {{ t('ux.details') }}
                        </el-button>
                        <el-button
                          link
                          type="primary"
                          @click="
                            openSceneEditor(
                              row.selected_visual_version_id !== null
                                ? bindingLookups.sceneVersionById.get(row.selected_visual_version_id)
                                : undefined,
                              row.id,
                            )
                          "
                        >
                          {{ t('ux.copyAndEdit') }}
                        </el-button>
                      </div>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </section>

            <!-- 下区：可选的一致性评测人脸类型（默认折叠，不抢占造型与场景首屏） -->
            <section v-if="outlineCharacterOptions.length > 0" class="sheet section-card face-eval-card">
              <el-collapse v-model="faceEvalExpanded" class="face-eval-collapse">
                <el-collapse-item
                  name="face-eval"
                  :title="t('visualSettings.assignments.faceEvalTypeOptional')"
                >
                  <p class="face-eval-hint">
                    {{ t('visualSettings.assignments.characterTypesHint') }}
                  </p>
                  <el-table
                    :data="outlineCharacterOptions"
                    row-key="id"
                    class="binding-table face-type-table"
                  >
                    <el-table-column :label="t('visualSettings.character')" min-width="200">
                      <template #default="{ row }">
                        <strong>{{ row.label }}</strong>
                      </template>
                    </el-table-column>
                    <el-table-column
                      :label="t('visualSettings.assignments.faceEvalType')"
                      min-width="240"
                    >
                      <template #default="{ row }">
                        <el-select
                          class="face-type-select"
                          :model-value="row.visual_type"
                          :aria-label="`${row.label} · ${t('visualSettings.assignments.faceEvalType')}`"
                          :loading="savingCharacterTypeIds.includes(row.id)"
                          @change="handleCharacterVisualTypeChange(row.id, $event)"
                        >
                          <el-option
                            v-for="value in CHARACTER_VISUAL_TYPES"
                            :key="value"
                            :label="t(`visualSettings.characterVisualTypes.${value}`)"
                            :value="value"
                          />
                        </el-select>
                      </template>
                    </el-table-column>
                  </el-table>
                </el-collapse-item>
              </el-collapse>
            </section>
          </div>
        </el-tab-pane>
      </el-tabs>
    </template>

    <!-- 版本库抽屉：管理项目全量服装/场景版本、未绑定草稿、新增、删除与归档 -->
    <el-drawer
      v-model="versionLibraryDrawer"
      :title="t('visualSettings.tabs.library')"
      size="min(680px, 96vw)"
      append-to-body
    >
      <div class="version-library-drawer">
        <div class="version-library-drawer__filter">
          <el-segmented
            v-model="libraryStatusFilter"
            :options="[
              { label: t('visualSettings.review.draft'), value: 'draft' },
              { label: t('visualSettings.review.approved'), value: 'approved' },
              { label: t('visualSettings.status.archived'), value: 'archived' },
              { label: t('visualSettings.review.all'), value: 'all' },
            ]"
          />
        </div>

        <div class="drafts-stack">
          <!-- 服装版本分区 -->
          <section class="drafts-group">
            <div class="drafts-group__bar">
              <div class="section-card__title-group">
                <h3>{{ t('visualSettings.outfits.title') }}</h3>
                <span v-if="filteredOutfits.length > 0" class="count-pill tabular">
                  {{ filteredOutfits.length }}
                </span>
              </div>
              <div class="review-toolbar">
                <el-button
                  size="small"
                  :icon="Plus"
                  :disabled="selectedProjectId === null"
                  @click="openOutfitEditor()"
                >
                  {{ t('visualSettings.add') }}
                </el-button>
                <el-button
                  v-if="draftOutfits.length > 0"
                  size="small"
                  type="primary"
                  plain
                  :icon="Check"
                  :loading="batchApprovingKind === 'outfit'"
                  :disabled="
                    approvingDraftKey !== null ||
                    removingConfiguration !== null ||
                    (batchApprovingKind !== null && batchApprovingKind !== 'outfit')
                  "
                  @click="approveAllDrafts('outfit')"
                >
                  {{ t('visualSettings.review.approveAllCount', { count: draftOutfits.length }) }}
                </el-button>
              </div>
            </div>

            <div class="review-list">
              <el-empty
                v-if="filteredOutfits.length === 0"
                :image-size="52"
                :description="t('visualSettings.empty')"
              />
              <article v-for="item in filteredOutfits" :key="item.id" class="review-row">
                <div class="review-row__content">
                  <div class="review-row__title">
                    <strong class="tabular">{{ item.name }} · v{{ item.version }}</strong>
                    <el-tag size="small" :type="statusTagType(item.status)">
                      {{ t(`visualSettings.status.${item.status}`) }}
                    </el-tag>
                  </div>
                  <p v-if="item.garment_components.length">{{ arrayText(item.garment_components) }}</p>
                  <div class="review-row__links">
                    <el-button link type="primary" @click="openSettingDetails('outfit', item)">
                      {{ t('ux.details') }}
                    </el-button>
                    <el-button link type="primary" @click="openOutfitEditor(item)">
                      {{ t('ux.copyAndEdit') }}
                    </el-button>
                    <el-popover placement="bottom-start" :width="340" trigger="click">
                      <template #reference>
                        <el-button link :icon="InfoFilled">
                          {{ t('visualSettings.review.technicalDetails') }}
                        </el-button>
                      </template>
                      <span class="technical-detail">{{ item.key }}</span>
                    </el-popover>
                  </div>
                </div>

                <div class="review-row-actions">
                  <el-button
                    v-if="item.status === 'draft'"
                    size="small"
                    type="primary"
                    plain
                    :icon="Check"
                    :loading="approvingDraftKey === `outfit-${item.id}`"
                    :disabled="
                      removingConfiguration !== null ||
                      batchApprovingKind !== null ||
                      (approvingDraftKey !== null && approvingDraftKey !== `outfit-${item.id}`)
                    "
                    @click="approveAndApplyDraft('outfit', item)"
                  >
                    {{ t('visualSettings.review.approveAndApply') }}
                  </el-button>
                  <el-button
                    v-if="item.status !== 'archived'"
                    size="small"
                    type="danger"
                    plain
                    :disabled="
                      removingConfiguration !== null ||
                      batchApprovingKind !== null ||
                      approvingDraftKey !== null
                    "
                    @click="removeConfiguration('outfit', item)"
                  >
                    {{ t(`visualSettings.review.${item.status === 'draft' ? 'delete' : 'archive'}`) }}
                  </el-button>
                </div>
              </article>
            </div>
          </section>

          <!-- 场景版本分区 -->
          <section class="drafts-group">
            <div class="drafts-group__bar">
              <div class="section-card__title-group">
                <h3>{{ t('visualSettings.scenes.title') }}</h3>
                <span v-if="filteredSceneVersions.length > 0" class="count-pill tabular">
                  {{ filteredSceneVersions.length }}
                </span>
              </div>
              <div class="review-toolbar">
                <el-button
                  size="small"
                  :icon="Plus"
                  :disabled="selectedProjectId === null"
                  @click="openSceneEditor()"
                >
                  {{ t('visualSettings.add') }}
                </el-button>
                <el-button
                  v-if="draftScenes.length > 0"
                  size="small"
                  type="primary"
                  plain
                  :icon="Check"
                  :loading="batchApprovingKind === 'scene'"
                  :disabled="
                    approvingDraftKey !== null ||
                    removingConfiguration !== null ||
                    (batchApprovingKind !== null && batchApprovingKind !== 'scene')
                  "
                  @click="approveAllDrafts('scene')"
                >
                  {{ t('visualSettings.review.approveAllCount', { count: draftScenes.length }) }}
                </el-button>
              </div>
            </div>

            <div class="review-list">
              <el-empty
                v-if="filteredSceneVersions.length === 0"
                :image-size="52"
                :description="t('visualSettings.empty')"
              />
              <article v-for="item in filteredSceneVersions" :key="item.id" class="review-row">
                <div class="review-row__content">
                  <div class="review-row__title">
                    <strong class="tabular">{{ sceneVersionLabel(item) }}</strong>
                    <el-tag size="small" :type="statusTagType(item.status)">
                      {{ t(`visualSettings.status.${item.status}`) }}
                    </el-tag>
                  </div>
                  <p v-if="item.landmarks.length">{{ arrayText(item.landmarks) }}</p>
                  <div class="review-row__links">
                    <el-button link type="primary" @click="openSettingDetails('scene', item)">
                      {{ t('ux.details') }}
                    </el-button>
                    <el-button link type="primary" @click="openSceneEditor(item)">
                      {{ t('ux.copyAndEdit') }}
                    </el-button>
                    <el-popover placement="bottom-start" :width="340" trigger="click">
                      <template #reference>
                        <el-button link :icon="InfoFilled">
                          {{ t('visualSettings.review.technicalDetails') }}
                        </el-button>
                      </template>
                      <span class="technical-detail tabular">scene #{{ item.script_scene_id }}</span>
                    </el-popover>
                  </div>
                </div>

                <div class="review-row-actions">
                  <el-button
                    v-if="item.status === 'draft'"
                    size="small"
                    type="primary"
                    plain
                    :icon="Check"
                    :loading="approvingDraftKey === `scene-${item.id}`"
                    :disabled="
                      removingConfiguration !== null ||
                      batchApprovingKind !== null ||
                      (approvingDraftKey !== null && approvingDraftKey !== `scene-${item.id}`)
                    "
                    @click="approveAndApplyDraft('scene', item)"
                  >
                    {{ t('visualSettings.review.approveAndApply') }}
                  </el-button>
                  <el-button
                    v-if="item.status !== 'archived'"
                    size="small"
                    type="danger"
                    plain
                    :disabled="
                      removingConfiguration !== null ||
                      batchApprovingKind !== null ||
                      approvingDraftKey !== null
                    "
                    @click="removeConfiguration('scene', item)"
                  >
                    {{ t(`visualSettings.review.${item.status === 'draft' ? 'delete' : 'archive'}`) }}
                  </el-button>
                </div>
              </article>
            </div>
          </section>
        </div>
      </div>
    </el-drawer>

    <ProjectManagerDialog v-model="projectManagerVisible" @created="handleProjectCreated" />

    <el-drawer
      v-model="detailsDialog"
      :title="t('visualSettings.details.title')"
      size="min(640px, 96vw)"
      append-to-body
    >
      <template v-if="detailVersion">
        <div class="detail-drawer__heading">
          <h3>
            {{
              detailKind === 'scene'
                ? sceneVersionLabel(detailVersion as SceneVisualVersion)
                : (detailVersion as OutfitVariant).name
            }}
          </h3>
          <el-tag :type="statusTagType(detailVersion.status)" class="tabular">
            {{ t(`visualSettings.status.${detailVersion.status}`) }} · v{{ detailVersion.version }}
          </el-tag>
        </div>
        <VisualSettingDetails :kind="detailKind" :value="detailVersion" />
        <el-form
          v-if="detailKind === 'outfit' && detailVersion.status === 'approved'"
          label-position="top"
        >
          <el-form-item :label="t('visualSettings.details.selectCharacter')">
            <el-select
              v-model="bindingCharacterId"
              :placeholder="t('visualSettings.details.selectCharacter')"
            >
              <el-option
                v-for="character in bindingCharacterOptions"
                :key="character.id"
                :value="character.id"
                :label="`${character.name} · ${t('scripts.sections.sectionNo', { sectionNo: character.section_no ?? '?' })}`"
              />
            </el-select>
          </el-form-item>
        </el-form>
        <el-collapse>
          <el-collapse-item :title="t('ux.advancedSettings')" name="technical">
            <dl class="setting-technical-details">
              <dt>{{ t('visualSettings.key') }}</dt>
              <dd>
                {{
                  'key' in detailVersion
                    ? detailVersion.key
                    : (detailVersion as SceneVisualVersion).script_scene_id
                }}
              </dd>
              <dt>ID</dt>
              <dd class="tabular">{{ detailVersion.id }}</dd>
            </dl>
          </el-collapse-item>
        </el-collapse>
      </template>
      <template #footer>
        <div v-if="detailVersion" class="detail-actions">
          <el-button @click="copySettingVersion">{{ t('ux.copyAndEdit') }}</el-button>
          <el-button
            v-if="detailVersion.status === 'draft'"
            type="primary"
            plain
            @click="approveConfig(detailKind, detailVersion.id)"
          >
            {{ t('visualSettings.approve') }}
          </el-button>
          <el-button
            v-if="detailVersion.status === 'approved'"
            type="primary"
            :disabled="!canUseVersion"
            @click="useSettingVersion"
          >
            {{ t('ux.useVersion') }}
          </el-button>
          <el-button
            v-if="detailVersion.status !== 'archived'"
            type="danger"
            plain
            :disabled="removingConfiguration !== null"
            @click="removeConfiguration(detailKind, detailVersion)"
          >
            {{ t(`visualSettings.review.${detailVersion.status === 'draft' ? 'delete' : 'archive'}`) }}
          </el-button>
        </div>
      </template>
    </el-drawer>

    <el-dialog
      v-model="outfitDialog"
      :title="copiedOutfit ? t('ux.copyAndEdit') : t('visualSettings.outfits.add')"
      width="min(620px, 96vw)"
    >
      <template #header>
        <div class="title-with-info">
          <span class="el-dialog__title">
            {{ copiedOutfit ? t('ux.copyAndEdit') : t('visualSettings.outfits.add') }}
          </span>
          <InfoTip
            v-if="copiedOutfit"
            :content="t('visualSettings.details.copyHint')"
            :label="t('ux.copyAndEdit')"
          />
        </div>
      </template>
      <el-alert
        v-if="outfitEditTarget"
        class="dialog-apply-alert"
        :title="
          canApplyOutfit
            ? t('visualSettings.details.applyTarget', { target: outfitEditTarget.label })
            : t('visualSettings.details.applyContextChanged')
        "
        :type="canApplyOutfit ? 'info' : 'warning'"
        :closable="false"
      />
      <el-form label-position="top">
        <el-form-item :label="t('visualSettings.character')">
          <el-select
            v-model="outfitForm.outline_character_id"
            :disabled="copiedOutfit !== null || outfitEditTarget !== null"
          >
            <el-option
              v-for="option in outlineCharacterOptions"
              :key="option.id"
              :label="option.label"
              :value="option.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('visualSettings.name')">
          <el-input v-model="outfitForm.name" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.outfits.garments')">
          <el-input v-model="outfitForm.garments" />
        </el-form-item>
        <div class="form-grid">
          <el-form-item :label="t('visualSettings.outfits.colors')">
            <el-input v-model="outfitForm.colors" />
          </el-form-item>
          <el-form-item :label="t('visualSettings.outfits.materials')">
            <el-input v-model="outfitForm.materials" />
          </el-form-item>
        </div>
        <el-form-item :label="t('visualSettings.outfits.accessories')">
          <el-input v-model="outfitForm.accessories" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.negativeConstraints')">
          <el-input v-model="outfitForm.negative_constraints" type="textarea" :rows="3" />
        </el-form-item>
        <el-collapse>
          <el-collapse-item :title="t('ux.advancedSettings')" name="advanced">
            <el-form-item :label="t('visualSettings.key')">
              <el-input v-model="outfitForm.key" :disabled="copiedOutfit !== null" />
            </el-form-item>
            <el-form-item :label="t('visualSettings.details.layerOrder')">
              <el-input v-model="outfitForm.layer_order" type="textarea" />
            </el-form-item>
            <el-form-item :label="t('visualSettings.details.patterns')">
              <el-input v-model="outfitForm.patterns" type="textarea" />
            </el-form-item>
            <el-form-item :label="t('visualSettings.details.triggerTokens')">
              <el-input v-model="outfitForm.trigger_tokens" type="textarea" />
            </el-form-item>
          </el-collapse-item>
        </el-collapse>
      </el-form>
      <template #footer>
        <el-button @click="outfitDialog = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          :type="outfitEditTarget ? 'default' : 'primary'"
          :loading="savingConfiguration === 'outfit'"
          @click="saveOutfit(false)"
        >
          {{ t('visualSettings.details.saveDraft') }}
        </el-button>
        <el-button
          v-if="outfitEditTarget"
          type="primary"
          :disabled="!canApplyOutfit"
          :loading="savingConfiguration === 'outfit'"
          @click="saveOutfit(true)"
        >
          {{ t('visualSettings.details.saveAndApply') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="sceneDialog"
      :title="copiedScene ? t('ux.copyAndEdit') : t('visualSettings.scenes.add')"
      width="min(680px, 96vw)"
    >
      <template #header>
        <div class="title-with-info">
          <span class="el-dialog__title">
            {{ copiedScene ? t('ux.copyAndEdit') : t('visualSettings.scenes.add') }}
          </span>
          <InfoTip
            v-if="copiedScene"
            :content="t('visualSettings.details.copyHint')"
            :label="t('ux.copyAndEdit')"
          />
        </div>
      </template>
      <el-alert
        v-if="sceneEditTarget"
        class="dialog-apply-alert"
        :title="
          canApplyScene
            ? t('visualSettings.details.applyTarget', { target: sceneEditTarget.label })
            : t('visualSettings.details.applyContextChanged')
        "
        :type="canApplyScene ? 'info' : 'warning'"
        :closable="false"
      />
      <el-form label-position="top">
        <el-form-item :label="t('visualSettings.scenes.scene')">
          <el-select
            v-model="sceneForm.script_scene_id"
            :disabled="copiedScene !== null || sceneEditTarget !== null"
          >
            <el-option v-for="scene in scenes" :key="scene.id" :label="scene.name" :value="scene.id" />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('visualSettings.scenes.landmarks')">
          <el-input v-model="sceneForm.landmarks" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.spatialRelations')">
          <el-input v-model="sceneForm.spatial_relations" type="textarea" />
        </el-form-item>
        <el-collapse>
          <el-collapse-item :title="t('ux.advancedSettings')" name="advanced">
            <el-form-item :label="t('visualSettings.details.cameraPresets')">
              <el-input v-model="sceneForm.camera_presets" type="textarea" />
            </el-form-item>
            <el-form-item :label="t('visualSettings.details.colorPalette')">
              <el-input v-model="sceneForm.color_palette" type="textarea" />
            </el-form-item>
          </el-collapse-item>
        </el-collapse>
      </el-form>
      <template #footer>
        <el-button @click="sceneDialog = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          :type="sceneEditTarget ? 'default' : 'primary'"
          :loading="savingConfiguration === 'scene'"
          @click="saveScene(false)"
        >
          {{ t('visualSettings.details.saveDraft') }}
        </el-button>
        <el-button
          v-if="sceneEditTarget"
          type="primary"
          :disabled="!canApplyScene"
          :loading="savingConfiguration === 'scene'"
          @click="saveScene(true)"
        >
          {{ t('visualSettings.details.saveAndApply') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.visual-settings-page {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 14px;
}

.script-task-select {
  width: 360px;
  max-width: 100%;
  min-width: 220px;
}

.selector-prefix {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.visual-settings-tabs :deep(.el-tabs__item) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.bindings-stack,
.drafts-stack {
  display: grid;
  gap: 16px;
  min-width: 0;
}

.section-card {
  min-width: 0;
  overflow: hidden;
}

.section-card__heading {
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--c-border);
}

.section-card__heading--row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.section-card__heading h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.section-card__title-group {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.section-card__title-group h2,
.section-card__title-group h3 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.section-card__hint {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.5;
}

.section-card__body {
  padding: 16px 20px 20px;
  min-width: 0;
}

.bindings-empty-stack {
  display: grid;
  gap: 12px;
}

.bindings-empty-library {
  display: flex;
  justify-content: flex-end;
}

.btn-pill {
  margin-left: 6px;
}

.binding-status-muted {
  color: var(--c-ink-muted);
}

.face-eval-card {
  padding: 0;
}

.face-eval-collapse {
  border: 0;
}

.face-eval-collapse :deep(.el-collapse-item__header) {
  padding: 14px 20px;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  border-bottom-color: var(--c-border);
}

.face-eval-collapse :deep(.el-collapse-item__wrap) {
  border-bottom: 0;
}

.face-eval-collapse :deep(.el-collapse-item__content) {
  padding: 14px 20px 20px;
}

.face-eval-hint {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.version-library-drawer {
  display: grid;
  gap: 16px;
}

.version-library-drawer__filter {
  display: flex;
  align-items: center;
  justify-content: flex-start;
}

.face-type-select,
.binding-select {
  width: 100%;
  min-width: 180px;
}

.binding-table {
  width: 100%;
}

.table-row-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.table-row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.drafts-group {
  min-width: 0;
}

.drafts-group + .drafts-group {
  padding-top: 18px;
  border-top: 1px solid var(--c-border);
}

.drafts-group__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
}

.review-toolbar {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.review-toolbar :deep(.el-button + .el-button) {
  margin-left: 0;
}

.review-list {
  display: grid;
  gap: 10px;
}

.review-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.review-row__content {
  min-width: 0;
  flex: 1 1 auto;
}

.review-row__title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.review-row__title strong {
  color: var(--c-ink-primary);
  font-size: 14px;
}

.review-row__content p {
  margin: 6px 0 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.review-row__links {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 6px;
}

.review-row__links :deep(.el-button.is-link) {
  padding: 0;
  margin-left: 0;
}

/* 草稿卡片右侧操作横向并排，避免纵向堆叠重复按钮。 */
.review-row-actions {
  display: inline-flex;
  flex-direction: row;
  align-items: center;
  flex-wrap: nowrap;
  gap: 8px;
  flex-shrink: 0;
}

.review-row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.detail-drawer__heading {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}

.detail-drawer__heading h3 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
}

.detail-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

.detail-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.setting-technical-details {
  overflow-wrap: anywhere;
}

.setting-technical-details dd {
  margin: 4px 0 12px;
}

.dialog-copy-hint {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.5;
}

.dialog-apply-alert {
  margin-bottom: 14px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 1023.98px) {
  .section-card__heading,
  .section-card__body {
    padding-left: 16px;
    padding-right: 16px;
  }
}

@media (max-width: 767.98px) {
  .script-task-select {
    width: 100%;
    min-width: 0;
  }

  .review-row {
    flex-direction: column;
    align-items: stretch;
  }

  .review-row-actions {
    justify-content: flex-end;
    flex-wrap: wrap;
  }

  .form-grid {
    grid-template-columns: minmax(0, 1fr);
    gap: 0;
  }
}
</style>
