<script setup lang="ts">
import { Check, Delete, EditPen, Picture, Plus } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import { listImageGenerationTools, type ImageGenerationTool } from '@/api/imageGeneration'
import { listProjectCharacters, type ProjectCharacter } from '@/api/outline'
import type { ReferenceTask } from '@/api/references'
import {
  listProjectScripts,
  listScriptCharacters,
  type ComicScript,
  type ScriptSectionCharacter,
} from '@/api/scripts'
import {
  assignOutfitVariant,
  createOutfit,
  createProjectProp,
  createProjectScene,
  deleteOutfitDraft,
  deleteProjectProp,
  deleteProjectScene,
  listOutfits,
  listProjectProps,
  listProjectScenes,
  listVisualAssets,
  setOutfitStatus,
  setProjectPropStatus,
  setProjectSceneStatus,
  updateCharacterVisualType,
  updateProjectProp,
  updateProjectScene,
  type CharacterVisualType,
  type OutfitVariant,
  type ProjectProp,
  type ProjectScene,
  type VisualAsset,
} from '@/api/visualSettings'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import ReferenceLibrary from '@/components/referenceLibrary/ReferenceLibrary.vue'
import { outfitLabel } from '@/components/referenceLibrary/referenceLibrary'
import {
  buildOutfitBindingLookups,
  formatArrayText,
  parseJsonArray,
  parseJsonObject,
  parseVisualSettingsTab,
  resolveAutoApplyCharacterForDraftOutfit,
  splitCommaValues,
  type VisualSettingsTab,
} from '@/components/visualSettings/visualSettingsUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import VisualSettingDetails from '@/components/workspace/VisualSettingDetails.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useProjectContextStore } from '@/stores/projectContext'
import {
  normalizeActivityStatus,
  positiveId,
  taskProgressPercent,
} from '@/utils/workspaceActivity'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const { selectedProjectId, loadingProjects } = storeToRefs(projectContext)

const loading = ref(false)
const projectManagerVisible = ref(false)
const activeTab = ref<VisualSettingsTab>(parseVisualSettingsTab(route.query.tab))

const characters = ref<ProjectCharacter[]>([])
const scenes = ref<ProjectScene[]>([])
const propsList = ref<ProjectProp[]>([])
const outfits = ref<OutfitVariant[]>([])
const assets = ref<VisualAsset[]>([])
const tools = ref<ImageGenerationTool[]>([])
const scripts = ref<ComicScript[]>([])
const selectedScriptId = ref<number | null>(null)
const sectionCharacters = ref<ScriptSectionCharacter[]>([])

const approvingOutfitId = ref<number | null>(null)
const savingModal = ref(false)

// 服装创建/编辑弹窗
const outfitDialogVisible = ref(false)
const outfitApplyTarget = ref<{
  section_character_id: number
  script_id: number
  expected_outfit_variant_id: number | null
} | null>(null)
const outfitForm = reactive({
  character_id: null as number | null,
  key: '',
  name: '',
  garment_components: '',
  layer_order: '',
  colors: '',
  materials: '',
  patterns: '',
  accessories: '',
  trigger_tokens: '',
  negative_constraints: '',
})

// 固定场景创建/编辑弹窗
const sceneDialogVisible = ref(false)
const editingSceneId = ref<number | null>(null)
const sceneForm = reactive({
  name: '',
  location_type: '',
  environment_details: '',
  color_palette: '',
  landmarks: '',
  spatial_relations: '{}',
  camera_presets: '[]',
  negative_constraints: '',
})

// 固定物品创建/编辑弹窗
const propDialogVisible = ref(false)
const editingPropId = ref<number | null>(null)
const propForm = reactive({
  name: '',
  description: '',
  negative_constraints: '',
})

// 详情查看抽屉
const detailDrawerVisible = ref(false)
const detailTarget = ref<{ kind: 'outfit' | 'scene'; title: string; value: OutfitVariant | ProjectScene } | null>(
  null,
)

let loadToken = 0

const activeCharacters = computed(() => characters.value.filter((c) => c.status !== 'archived'))
const referenceCharacters = computed(() =>
  activeCharacters.value.map((c) => ({ id: c.id, label: c.name })),
)

const outfitLookups = computed(() =>
  buildOutfitBindingLookups(sectionCharacters.value, outfits.value),
)

const draftOutfits = computed(() => outfits.value.filter((o) => o.status === 'draft'))

const nextWorkspaceTo = computed<RouteLocationRaw | null>(() => {
  if (selectedProjectId.value === null || selectedScriptId.value === null) return null
  return {
    path: '/image-specs',
    query: {
      project_id: String(selectedProjectId.value),
      script_id: String(selectedScriptId.value),
    },
  }
})

const characterNameById = computed(() => new Map(characters.value.map((c) => [c.id, c.name])))

const setTab = (tab: VisualSettingsTab) => {
  activeTab.value = tab
  const nextQuery: LocationQueryRaw = { ...route.query, tab }
  if (route.query.tab !== tab) {
    void router.replace({ query: nextQuery })
  }
}

const openOwnerInReferences = (kind: 'character' | 'scene' | 'prop', id: number) => {
  const nextQuery: LocationQueryRaw = {
    project_id: selectedProjectId.value ? String(selectedProjectId.value) : undefined,
    script_id: selectedScriptId.value ? String(selectedScriptId.value) : undefined,
    tab: 'references',
    reference_category: kind,
    ...(kind === 'character' ? { character_id: String(id) } : {}),
    ...(kind === 'scene' ? { scene_id: String(id) } : {}),
    ...(kind === 'prop' ? { prop_id: String(id) } : {}),
  }
  activeTab.value = 'references'
  void router.replace({ query: nextQuery })
}

let scriptBindingsLoadToken = 0

const loadScriptBindings = async (scriptId: number | null) => {
  const token = ++scriptBindingsLoadToken
  const projectId = selectedProjectId.value
  if (scriptId === null) {
    sectionCharacters.value = []
    return
  }
  try {
    const items = await listScriptCharacters(scriptId)
    if (
      token !== scriptBindingsLoadToken ||
      selectedScriptId.value !== scriptId ||
      selectedProjectId.value !== projectId
    ) {
      return
    }
    sectionCharacters.value = items
  } catch {
    if (
      token !== scriptBindingsLoadToken ||
      selectedScriptId.value !== scriptId ||
      selectedProjectId.value !== projectId
    ) {
      return
    }
    sectionCharacters.value = []
  }
}

const loadProjectData = async () => {
  const projectId = selectedProjectId.value
  const token = ++loadToken
  if (projectId === null) {
    characters.value = []
    scenes.value = []
    propsList.value = []
    outfits.value = []
    assets.value = []
    scripts.value = []
    selectedScriptId.value = null
    sectionCharacters.value = []
    return
  }

  loading.value = true
  try {
    const [charItems, sceneItems, propItems, outfitItems, assetItems, toolItems, scriptItems] =
      await Promise.all([
        listProjectCharacters(projectId, { includeArchived: true }),
        listProjectScenes(projectId, { includeArchived: true }),
        listProjectProps(projectId, { includeArchived: true }),
        listOutfits(projectId),
        listVisualAssets(projectId),
        listImageGenerationTools(),
        listProjectScripts(projectId),
      ])
    if (token !== loadToken || projectId !== selectedProjectId.value) return
    characters.value = charItems
    scenes.value = sceneItems
    propsList.value = propItems
    outfits.value = outfitItems
    assets.value = assetItems
    tools.value = toolItems
    scripts.value = scriptItems

    const routeScriptId = positiveId(route.query.script_id)
    const rememberedScriptId = projectContext.getLastScriptId(projectId)
    const targetScriptId =
      scriptItems.find((s) => s.id === routeScriptId)?.id ??
      scriptItems.find((s) => s.id === rememberedScriptId)?.id ??
      scriptItems[0]?.id ??
      null
    selectedScriptId.value = targetScriptId
    if (targetScriptId !== null) {
      projectContext.setLastScriptId(projectId, targetScriptId)
    }
    await loadScriptBindings(targetScriptId)
  } catch (error) {
    if (token === loadToken) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    }
  } finally {
    if (token === loadToken) loading.value = false
  }
}

const handleSelectScript = async (scriptId: number | null) => {
  selectedScriptId.value = scriptId
  if (selectedProjectId.value !== null && scriptId !== null) {
    projectContext.setLastScriptId(selectedProjectId.value, scriptId)
  }
  await loadScriptBindings(scriptId)
}

// 角色视觉类型
const handleVisualTypeChange = async (characterId: number, visualType: CharacterVisualType) => {
  try {
    await updateCharacterVisualType(characterId, visualType)
    characters.value = characters.value.map((c) =>
      c.id === characterId ? { ...c, visual_type: visualType } : c,
    )
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

// 服装造型 CRUD & 审批 & 绑定
const openCreateOutfit = (
  characterId: number | null = null,
  applyTo: typeof outfitApplyTarget.value = null,
  copyFrom?: OutfitVariant,
) => {
  outfitApplyTarget.value = applyTo
  outfitForm.character_id = copyFrom?.character_id ?? characterId ?? activeCharacters.value[0]?.id ?? null
  outfitForm.key = copyFrom?.key ?? ''
  outfitForm.name = copyFrom?.name ?? ''
  outfitForm.garment_components = copyFrom ? formatArrayText(copyFrom.garment_components) : ''
  outfitForm.layer_order = copyFrom ? formatArrayText(copyFrom.layer_order) : ''
  outfitForm.colors = copyFrom ? formatArrayText(copyFrom.colors) : ''
  outfitForm.materials = copyFrom ? formatArrayText(copyFrom.materials) : ''
  outfitForm.patterns = copyFrom ? formatArrayText(copyFrom.patterns) : ''
  outfitForm.accessories = copyFrom ? formatArrayText(copyFrom.accessories) : ''
  outfitForm.trigger_tokens = copyFrom ? formatArrayText(copyFrom.trigger_tokens) : ''
  outfitForm.negative_constraints = copyFrom?.negative_constraints ?? ''
  outfitDialogVisible.value = true
}

const submitOutfit = async () => {
  const projectId = selectedProjectId.value
  if (
    projectId === null ||
    outfitForm.character_id === null ||
    !outfitForm.name.trim() ||
    savingModal.value
  ) {
    return
  }
  savingModal.value = true
  try {
    const key =
      outfitForm.key.trim() ||
      outfitForm.name
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '_')
        .slice(0, 60) ||
      `outfit_${Date.now()}`
    await createOutfit(projectId, {
      character_id: outfitForm.character_id,
      key,
      name: outfitForm.name.trim(),
      garment_components: splitCommaValues(outfitForm.garment_components),
      layer_order: splitCommaValues(outfitForm.layer_order),
      colors: splitCommaValues(outfitForm.colors),
      materials: splitCommaValues(outfitForm.materials),
      patterns: splitCommaValues(outfitForm.patterns),
      accessories: splitCommaValues(outfitForm.accessories),
      trigger_tokens: splitCommaValues(outfitForm.trigger_tokens),
      negative_constraints: outfitForm.negative_constraints.trim(),
      ...(outfitApplyTarget.value ? { apply_to: outfitApplyTarget.value } : {}),
    })
    outfitDialogVisible.value = false
    await loadProjectData()
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingModal.value = false
  }
}

const handleApproveOutfit = async (outfitId: number) => {
  approvingOutfitId.value = outfitId
  try {
    await setOutfitStatus(outfitId, 'approved')
    const outfit = outfits.value.find((o) => o.id === outfitId)
    if (outfit) {
      const autoTarget = resolveAutoApplyCharacterForDraftOutfit(
        outfit,
        sectionCharacters.value,
        outfitLookups.value.outfitById,
      )
      if (autoTarget) {
        await assignOutfitVariant(autoTarget.id, outfit.id).catch(() => undefined)
      }
    }
    await loadProjectData()
    ElMessage.success(t('visualSettings.approved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    approvingOutfitId.value = null
  }
}

const handleArchiveOutfit = async (outfitId: number) => {
  try {
    await setOutfitStatus(outfitId, 'archived')
    await loadProjectData()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleDeleteOutfit = async (outfit: OutfitVariant) => {
  try {
    await ElMessageBox.confirm(
      t('visualSettings.deleteConfirm', { name: outfit.name }),
      t('visualSettings.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteOutfitDraft(outfit.id)
    await loadProjectData()
    ElMessage.success(t('visualSettings.deleted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleAssignOutfit = async (sectionCharacterId: number, outfitId: number | null) => {
  try {
    await assignOutfitVariant(sectionCharacterId, outfitId)
    sectionCharacters.value = sectionCharacters.value.map((sc) =>
      sc.id === sectionCharacterId ? { ...sc, outfit_variant_id: outfitId } : sc,
    )
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

// 项目固定场景 CRUD
const openSceneDialog = (scene?: ProjectScene) => {
  editingSceneId.value = scene?.id ?? null
  sceneForm.name = scene?.name ?? ''
  sceneForm.location_type = scene?.location_type ?? ''
  sceneForm.environment_details = scene?.environment_details ?? ''
  sceneForm.color_palette = scene?.color_palette ?? ''
  sceneForm.landmarks = scene ? formatArrayText(scene.landmarks) : ''
  sceneForm.spatial_relations = scene ? JSON.stringify(scene.spatial_relations ?? {}, null, 2) : '{}'
  sceneForm.camera_presets = scene ? JSON.stringify(scene.camera_presets ?? [], null, 2) : '[]'
  sceneForm.negative_constraints = scene?.negative_constraints ?? ''
  sceneDialogVisible.value = true
}

const submitScene = async () => {
  const projectId = selectedProjectId.value
  if (projectId === null || !sceneForm.name.trim() || savingModal.value) return
  let spatialRelations: Record<string, unknown>
  let cameraPresets: unknown[]
  try {
    spatialRelations = parseJsonObject(sceneForm.spatial_relations, 'spatial_relations')
    cameraPresets = parseJsonArray(sceneForm.camera_presets, 'camera_presets must be a JSON array')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : t('visualSettings.errors.invalidJson'))
    return
  }
  savingModal.value = true
  try {
    const payload = {
      name: sceneForm.name.trim(),
      location_type: sceneForm.location_type.trim(),
      environment_details: sceneForm.environment_details.trim(),
      color_palette: sceneForm.color_palette.trim(),
      landmarks: splitCommaValues(sceneForm.landmarks),
      spatial_relations: spatialRelations,
      camera_presets: cameraPresets,
      negative_constraints: sceneForm.negative_constraints.trim(),
    }
    if (editingSceneId.value === null) {
      await createProjectScene(projectId, payload)
    } else {
      await updateProjectScene(editingSceneId.value, payload)
    }
    sceneDialogVisible.value = false
    await loadProjectData()
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingModal.value = false
  }
}

const handleSceneStatus = async (scene: ProjectScene, status: 'draft' | 'approved' | 'archived') => {
  try {
    await setProjectSceneStatus(scene.id, status)
    await loadProjectData()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleDeleteScene = async (scene: ProjectScene) => {
  try {
    await ElMessageBox.confirm(
      t('visualSettings.deleteConfirm', { name: scene.name }),
      t('visualSettings.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteProjectScene(scene.id)
    await loadProjectData()
    ElMessage.success(t('visualSettings.deleted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

// 项目固定物品 CRUD
const openPropDialog = (prop?: ProjectProp) => {
  editingPropId.value = prop?.id ?? null
  propForm.name = prop?.name ?? ''
  propForm.description = prop?.description ?? ''
  propForm.negative_constraints = prop?.negative_constraints ?? ''
  propDialogVisible.value = true
}

const submitProp = async () => {
  const projectId = selectedProjectId.value
  if (projectId === null || !propForm.name.trim() || savingModal.value) return
  savingModal.value = true
  try {
    const payload = {
      name: propForm.name.trim(),
      description: propForm.description.trim(),
      negative_constraints: propForm.negative_constraints.trim(),
    }
    if (editingPropId.value === null) {
      await createProjectProp(projectId, payload)
    } else {
      await updateProjectProp(editingPropId.value, payload)
    }
    propDialogVisible.value = false
    await loadProjectData()
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingModal.value = false
  }
}

const handlePropStatus = async (prop: ProjectProp, status: 'draft' | 'approved' | 'archived') => {
  try {
    await setProjectPropStatus(prop.id, status)
    await loadProjectData()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleDeleteProp = async (prop: ProjectProp) => {
  try {
    await ElMessageBox.confirm(
      t('visualSettings.deleteConfirm', { name: prop.name }),
      t('visualSettings.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteProjectProp(prop.id)
    await loadProjectData()
    ElMessage.success(t('visualSettings.deleted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const openDetailDrawer = (kind: 'outfit' | 'scene', title: string, value: OutfitVariant | ProjectScene) => {
  detailTarget.value = { kind, title, value }
  detailDrawerVisible.value = true
}

const handleReferenceTask = (task: ReferenceTask, scriptId: number | null) => {
  activityCenter.upsertActivity({
    id: `reference-image-${task.id}`,
    kind: 'referenceImage',
    label: task.subject_name || `#${task.id}`,
    status: normalizeActivityStatus(task.status),
    progress: taskProgressPercent(task.progress),
    route: `/visual-settings?project_id=${task.project_id}${scriptId ? `&script_id=${scriptId}` : ''}&tab=references&reference_task_id=${task.id}`,
    projectId: task.project_id,
    scriptId: scriptId ?? undefined,
    characterId: task.character_id ?? undefined,
    sceneId: task.scene_id ?? undefined,
    propId: task.prop_id ?? undefined,
    referenceTaskId: task.id,
    entityType: task.entity_type,
    updatedAt: task.updated_at,
  })
}

onMounted(async () => {
  await projectContext.refreshProjects().catch(() => undefined)
  await loadProjectData()
})

watch(selectedProjectId, (next, prev) => {
  if (next === prev) return
  void loadProjectData()
})

watch(
  () => route.query.tab,
  (raw) => {
    if (raw !== undefined) {
      activeTab.value = parseVisualSettingsTab(raw)
    }
  },
)
</script>

<template>
  <section class="visual-page" :aria-busy="loadingProjects || loading">
    <EmptyGuidance
      v-if="selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <WorkspaceContextBar
        :aria-label="t('nav.visualSettings')"
        :next-label="nextWorkspaceTo ? t('visualSettings.openImageSpecs') : undefined"
        :next-to="nextWorkspaceTo"
      >
        <el-select
          v-if="scripts.length > 0"
          :model-value="selectedScriptId"
          clearable
          size="small"
          class="visual-page__script-select"
          :placeholder="t('visualSettings.selectScriptOptional')"
          @change="handleSelectScript"
        >
          <el-option
            v-for="item in scripts"
            :key="item.id"
            :value="item.id"
            :label="`${item.title} (${item.total_pages}P)`"
          />
        </el-select>
        <span class="visual-page__summary tabular">
          {{
            t('visualSettings.summaryBar', {
              characters: activeCharacters.length,
              scenes: scenes.filter((s) => s.status !== 'archived').length,
              props: propsList.filter((p) => p.status !== 'archived').length,
            })
          }}
        </span>
      </WorkspaceContextBar>

      <el-tabs
        :model-value="activeTab"
        class="visual-page__tabs"
        @tab-change="(tab: string | number) => setTab(String(tab) as VisualSettingsTab)"
      >
        <!-- Tab 1: 角色造型、固定场景与物品 -->
        <el-tab-pane name="settings" :label="t('visualSettings.tabs.settings')">
          <div class="visual-sections">
            <!-- 1. 待确认造型草稿提示 -->
            <section v-if="draftOutfits.length > 0" class="visual-card sheet">
              <header class="visual-card__header">
                <h3>{{ t('visualSettings.draftOutfitsTitle') }}</h3>
                <span class="count-pill tabular">{{ draftOutfits.length }}</span>
              </header>
              <div class="entity-grid">
                <article v-for="outfit in draftOutfits" :key="outfit.id" class="entity-item">
                  <div class="entity-item__head">
                    <strong>{{ outfitLabel(outfit) }}</strong>
                    <el-tag size="small" type="warning" effect="plain">
                      {{ t('visualSettings.status.draft') }}
                    </el-tag>
                  </div>
                  <p class="entity-item__meta">
                    {{ characterNameById.get(outfit.character_id) || `#${outfit.character_id}` }}
                  </p>
                  <div class="entity-item__actions">
                    <el-button
                      size="small"
                      text
                      @click="openDetailDrawer('outfit', outfit.name, outfit)"
                    >
                      {{ t('visualSettings.viewDetails') }}
                    </el-button>
                    <el-button
                      size="small"
                      type="success"
                      plain
                      :icon="Check"
                      :loading="approvingOutfitId === outfit.id"
                      @click="handleApproveOutfit(outfit.id)"
                    >
                      {{ t('visualSettings.approve') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      @click="handleDeleteOutfit(outfit)"
                    />
                  </div>
                </article>
              </div>
            </section>

            <!-- 2. 项目角色与服装造型库 -->
            <section class="visual-card sheet">
              <header class="visual-card__header">
                <h3>{{ t('visualSettings.charactersTitle') }}</h3>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="Plus"
                  :disabled="activeCharacters.length === 0"
                  @click="openCreateOutfit()"
                >
                  {{ t('visualSettings.addOutfit') }}
                </el-button>
              </header>

              <el-empty
                v-if="activeCharacters.length === 0"
                :description="t('visualSettings.noCharacters')"
              />
              <div v-else class="entity-grid">
                <article
                  v-for="char in activeCharacters"
                  :key="char.id"
                  class="entity-item"
                >
                  <div class="entity-item__head">
                    <strong>{{ char.name }}</strong>
                    <el-select
                      :model-value="char.visual_type"
                      size="small"
                      style="width: 145px"
                      @change="(val: CharacterVisualType) => handleVisualTypeChange(char.id, val)"
                    >
                      <el-option
                        value="stylized_human"
                        :label="t('visualSettings.visualType.stylized_human')"
                      />
                      <el-option
                        value="realistic_human"
                        :label="t('visualSettings.visualType.realistic_human')"
                      />
                      <el-option
                        value="non_human"
                        :label="t('visualSettings.visualType.non_human')"
                      />
                    </el-select>
                  </div>
                  <p class="entity-item__meta">{{ char.appearance }}</p>
                  <div class="outfit-chips">
                    <div
                      v-for="outfit in outfits.filter((o) => o.character_id === char.id && o.status !== 'archived')"
                      :key="outfit.id"
                      class="outfit-chip"
                    >
                      <span @click="openDetailDrawer('outfit', outfit.name, outfit)">
                        {{ outfit.name }} (v{{ outfit.version }})
                      </span>
                      <el-tag
                        size="small"
                        :type="outfit.status === 'approved' ? 'success' : 'warning'"
                        effect="plain"
                      >
                        {{ t(`visualSettings.status.${outfit.status}`) }}
                      </el-tag>
                      <el-button
                        size="small"
                        text
                        @click="openCreateOutfit(char.id, null, outfit)"
                      >
                        {{ t('visualSettings.copyOutfit') }}
                      </el-button>
                      <el-button
                        v-if="outfit.status === 'approved'"
                        size="small"
                        text
                        type="warning"
                        @click="handleArchiveOutfit(outfit.id)"
                      >
                        {{ t('visualSettings.archive') }}
                      </el-button>
                    </div>
                  </div>
                  <div class="entity-item__actions">
                    <el-button
                      size="small"
                      text
                      :icon="Plus"
                      @click="openCreateOutfit(char.id)"
                    >
                      {{ t('visualSettings.addOutfit') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="Picture"
                      @click="openOwnerInReferences('character', char.id)"
                    >
                      {{ t('visualSettings.openReferences') }}
                    </el-button>
                  </div>
                </article>
              </div>
            </section>

            <!-- 3. 当前剧本分段角色造型绑定 -->
            <section v-if="selectedScriptId !== null && sectionCharacters.length > 0" class="visual-card sheet">
              <header class="visual-card__header">
                <h3>{{ t('visualSettings.sectionBindingsTitle') }}</h3>
              </header>
              <div class="binding-list">
                <div v-for="sc in sectionCharacters" :key="sc.id" class="binding-row">
                  <div class="binding-row__info">
                    <span class="binding-row__sec tabular">S{{ sc.section_no }}</span>
                    <strong>{{ sc.name }}</strong>
                    <span class="binding-row__clothing">{{ sc.current_clothing || '-' }}</span>
                  </div>
                  <div class="binding-row__controls">
                    <el-select
                      :model-value="sc.outfit_variant_id"
                      clearable
                      size="small"
                      :placeholder="t('referenceLibrary.anyOutfit')"
                      style="width: 220px"
                      @change="(val: number | null) => handleAssignOutfit(sc.id, val ?? null)"
                    >
                      <el-option
                        v-for="opt in outfitLookups.characterOutfitOptions.get(sc.id) ?? []"
                        :key="opt.id"
                        :value="opt.id"
                        :label="outfitLabel(opt)"
                      />
                    </el-select>
                    <el-button
                      size="small"
                      plain
                      :icon="Plus"
                      @click="
                        openCreateOutfit(sc.character_id, {
                          section_character_id: sc.id,
                          script_id: selectedScriptId!,
                          expected_outfit_variant_id: sc.outfit_variant_id,
                        })
                      "
                    >
                      {{ t('visualSettings.newAndBindOutfit') }}
                    </el-button>
                  </div>
                </div>
              </div>
            </section>

            <!-- 4. 项目固定场景（统一 ProjectScene） -->
            <section class="visual-card sheet">
              <header class="visual-card__header">
                <h3>{{ t('visualSettings.scenes.title') }}</h3>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="Plus"
                  @click="openSceneDialog()"
                >
                  {{ t('visualSettings.scenes.addButton') }}
                </el-button>
              </header>
              <el-empty
                v-if="scenes.length === 0"
                :description="t('visualSettings.scenes.empty')"
              />
              <div v-else class="entity-grid">
                <article
                  v-for="scene in scenes"
                  :key="scene.id"
                  class="entity-item"
                  :class="{ 'is-archived': scene.status === 'archived' }"
                >
                  <div class="entity-item__head">
                    <strong>{{ scene.name }}</strong>
                    <el-tag
                      size="small"
                      :type="
                        scene.status === 'approved'
                          ? 'success'
                          : scene.status === 'draft'
                            ? 'warning'
                            : 'info'
                      "
                      effect="plain"
                    >
                      {{ t(`visualSettings.status.${scene.status}`) }}
                    </el-tag>
                  </div>
                  <p class="entity-item__meta">
                    {{ scene.location_type ? `[${scene.location_type}] ` : '' }}
                    {{ scene.environment_details || '-' }}
                  </p>
                  <div class="entity-item__actions">
                    <el-button
                      size="small"
                      text
                      :icon="EditPen"
                      @click="openSceneDialog(scene)"
                    >
                      {{ t('visualSettings.edit') }}
                    </el-button>
                    <el-button
                      v-if="scene.status !== 'approved'"
                      size="small"
                      text
                      type="success"
                      :icon="Check"
                      @click="handleSceneStatus(scene, 'approved')"
                    >
                      {{ t('visualSettings.approve') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="Picture"
                      @click="openOwnerInReferences('scene', scene.id)"
                    >
                      {{ t('visualSettings.openReferences') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      @click="handleDeleteScene(scene)"
                    />
                  </div>
                </article>
              </div>
            </section>

            <!-- 5. 项目固定物品（ProjectProp） -->
            <section class="visual-card sheet">
              <header class="visual-card__header">
                <h3>{{ t('visualSettings.props.title') }}</h3>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="Plus"
                  @click="openPropDialog()"
                >
                  {{ t('visualSettings.props.addButton') }}
                </el-button>
              </header>
              <el-empty
                v-if="propsList.length === 0"
                :description="t('visualSettings.props.empty')"
              />
              <div v-else class="entity-grid">
                <article
                  v-for="prop in propsList"
                  :key="prop.id"
                  class="entity-item"
                  :class="{ 'is-archived': prop.status === 'archived' }"
                >
                  <div class="entity-item__head">
                    <strong>{{ prop.name }}</strong>
                    <el-tag
                      size="small"
                      :type="
                        prop.status === 'approved'
                          ? 'success'
                          : prop.status === 'draft'
                            ? 'warning'
                            : 'info'
                      "
                      effect="plain"
                    >
                      {{ t(`visualSettings.status.${prop.status}`) }}
                    </el-tag>
                  </div>
                  <p class="entity-item__meta">{{ prop.description || '-' }}</p>
                  <div class="entity-item__actions">
                    <el-button size="small" text :icon="EditPen" @click="openPropDialog(prop)">
                      {{ t('visualSettings.edit') }}
                    </el-button>
                    <el-button
                      v-if="prop.status !== 'approved'"
                      size="small"
                      text
                      type="success"
                      :icon="Check"
                      @click="handlePropStatus(prop, 'approved')"
                    >
                      {{ t('visualSettings.approve') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="Picture"
                      @click="openOwnerInReferences('prop', prop.id)"
                    >
                      {{ t('visualSettings.openReferences') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      @click="handleDeleteProp(prop)"
                    />
                  </div>
                </article>
              </div>
            </section>
          </div>
        </el-tab-pane>

        <!-- Tab 2: 参考原图与批量生成 -->
        <el-tab-pane name="references" :label="t('visualSettings.tabs.references')">
          <ReferenceLibrary
            :project-id="selectedProjectId"
            :script-id="selectedScriptId"
            :characters="referenceCharacters"
            :scenes="scenes"
            :props-list="propsList"
            :outfits="outfits"
            :current-characters="sectionCharacters"
            :assets="assets"
            :tools="tools"
            :approving-outfit-id="approvingOutfitId"
            @changed="loadProjectData"
            @task="handleReferenceTask"
            @approve-outfit="handleApproveOutfit"
          />
        </el-tab-pane>
      </el-tabs>
    </template>

    <!-- 服装创建弹窗 -->
    <el-dialog
      v-model="outfitDialogVisible"
      :title="t('visualSettings.addOutfit')"
      width="min(580px, 94vw)"
      append-to-body
    >
      <el-form label-position="top">
        <el-form-item :label="t('outline.characters.title')" required>
          <el-select v-model="outfitForm.character_id" style="width: 100%">
            <el-option
              v-for="char in activeCharacters"
              :key="char.id"
              :value="char.id"
              :label="char.name"
            />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('visualSettings.outfitName')" required>
          <el-input v-model="outfitForm.name" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.garments')">
          <el-input v-model="outfitForm.garment_components" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.colors')">
          <el-input v-model="outfitForm.colors" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.materials')">
          <el-input v-model="outfitForm.materials" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.accessories')">
          <el-input v-model="outfitForm.accessories" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.negativeConstraints')">
          <el-input v-model="outfitForm.negative_constraints" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="outfitDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="savingModal"
          :disabled="outfitForm.character_id === null || !outfitForm.name.trim()"
          @click="submitOutfit"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 固定场景编辑弹窗 -->
    <el-dialog
      v-model="sceneDialogVisible"
      :title="editingSceneId === null ? t('visualSettings.scenes.addButton') : t('visualSettings.scenes.editTitle')"
      width="min(620px, 94vw)"
      append-to-body
    >
      <el-form label-position="top">
        <el-form-item :label="t('visualSettings.scenes.name')" required>
          <el-input v-model="sceneForm.name" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.location_type')">
          <el-input v-model="sceneForm.location_type" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.environment_details')">
          <el-input v-model="sceneForm.environment_details" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.color_palette')">
          <el-input v-model="sceneForm.color_palette" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.landmarks')">
          <el-input v-model="sceneForm.landmarks" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.negativeConstraints')">
          <el-input v-model="sceneForm.negative_constraints" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="sceneDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="savingModal"
          :disabled="!sceneForm.name.trim()"
          @click="submitScene"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 固定物品编辑弹窗 -->
    <el-dialog
      v-model="propDialogVisible"
      :title="editingPropId === null ? t('visualSettings.props.addButton') : t('visualSettings.props.editTitle')"
      width="min(560px, 94vw)"
      append-to-body
    >
      <el-form label-position="top">
        <el-form-item :label="t('visualSettings.props.name')" required>
          <el-input v-model="propForm.name" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.props.description')">
          <el-input v-model="propForm.description" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.negativeConstraints')">
          <el-input v-model="propForm.negative_constraints" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="propDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="savingModal"
          :disabled="!propForm.name.trim()"
          @click="submitProp"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 详情抽屉 -->
    <el-drawer
      v-model="detailDrawerVisible"
      :title="detailTarget?.title ?? ''"
      size="min(520px, 94vw)"
      append-to-body
    >
      <VisualSettingDetails
        v-if="detailTarget"
        :kind="detailTarget.kind"
        :value="detailTarget.value"
      />
    </el-drawer>

    <ProjectManagerDialog v-model="projectManagerVisible" />
  </section>
</template>

<style scoped>
.visual-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.visual-page__script-select {
  width: min(240px, 55vw);
}

.visual-page__summary {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.visual-sections {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.visual-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
}

.visual-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.visual-card__header h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.entity-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr));
  gap: 12px;
}

.entity-item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.entity-item.is-archived {
  opacity: 0.7;
}

.entity-item__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.entity-item__meta {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.outfit-chips {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.outfit-chip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  font-size: 12px;
  cursor: pointer;
}

.entity-item__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 4px;
  margin-top: auto;
}

.binding-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.binding-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.binding-row__info,
.binding-row__controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.binding-row__sec {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 700;
  color: var(--c-accent-text);
}

.binding-row__clothing {
  color: var(--c-ink-muted);
  font-size: 12px;
}
</style>
