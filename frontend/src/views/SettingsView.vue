<script setup lang="ts">
import {
  ArrowDown,
  ArrowRight,
  Connection,
  Delete,
  Plus,
  RefreshRight,
  Select,
  Star,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteUpdate, useRoute, useRouter, type LocationQueryRaw } from 'vue-router'

import {
  getConsistencySettings,
  updateConsistencySettings,
  type ConsistencyRuntimeReadiness,
  type ConsistencyThresholds,
} from '@/api/consistencyEvaluation'
import { apiErrorMessage } from '@/api/errors'
import {
  activateLLMConfig,
  createLLMConfig,
  deleteLLMConfig,
  getAppSettings,
  listLLMConfigs,
  listLLMProviders,
  testLLMConfig,
  updateAppSettings,
  updateLLMConfig,
  type AIOutputLanguage,
  type LLMConfig,
  type LLMProvider,
  type LLMProviderOption,
} from '@/api/settings'
import ReturnToWorkspaceBar from '@/components/layout/ReturnToWorkspaceBar.vue'
import type { SettingsTabKey } from '@/components/layout/shellNavigation'
import ImageToolManager from '@/components/settings/ImageToolManager.vue'
import JevSettingsCard from '@/components/settings/JevSettingsCard.vue'
import NegativePromptPresetManager from '@/components/settings/NegativePromptPresetManager.vue'
import ScriptReviewRuleManager from '@/components/settings/ScriptReviewRuleManager.vue'
import SystemPromptManager from '@/components/settings/SystemPromptManager.vue'
import {
  parseSettingsTab,
  serializeConsistencySettings,
  serializeLlmForm,
} from '@/components/settings/settingsUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { useAppSettingsStore } from '@/stores/appSettings'
import { formatLocalDateTime } from '@/utils/datetime'

const { locale, t } = useI18n()
const route = useRoute()
const router = useRouter()
const appSettingsStore = useAppSettingsStore()

const loading = ref(false)
const saving = ref(false)
const savingAppSettings = ref(false)
const savingAiOutputLanguage = ref(false)
const loadingConsistencySettings = ref(false)
const savingConsistencySettings = ref(false)
const testing = ref(false)
const activating = ref(false)
const deleting = ref(false)
const configs = ref<LLMConfig[]>([])
const providerOptions = ref<LLMProviderOption[]>([])
const activeConfigId = ref<number | null>(null)
const selectedConfigId = ref<number | null>(null)
const isCreating = ref(false)
const modelDraft = ref('')
const providerManuallySelected = ref(false)
const isNegativePresetsDeepLink = (
  query: typeof route.query,
  hash: string | undefined,
): boolean => {
  const rawSection = Array.isArray(query.section) ? query.section[0] : query.section
  return rawSection === 'negative-presets' || hash === '#negative-presets'
}

const activeSettingsTab = ref<SettingsTabKey>(
  isNegativePresetsDeepLink(route.query, route.hash)
    ? 'image-tools'
    : parseSettingsTab(route.query.tab),
)
const isNarrowViewport = ref(false)
let narrowViewportMedia: MediaQueryList | null = null

const tabsListRef = ref<HTMLElement | null>(null)
const canScrollTabsRight = ref(false)
let tabsResizeObserver: ResizeObserver | null = null
const tabButtonRefs = new Map<SettingsTabKey, HTMLElement>()
const negativePresetsAnchorRef = ref<HTMLElement | null>(null)
const highlightNegativePresets = ref(false)
let highlightNegativePresetsTimer: ReturnType<typeof setTimeout> | null = null
let pendingNegativePresetsFocus = false

const setTabButtonRef = (key: SettingsTabKey, el: unknown) => {
  if (el && typeof (el as { focus?: unknown }).focus === 'function') {
    tabButtonRefs.set(key, el as HTMLElement)
  } else {
    tabButtonRefs.delete(key)
  }
}

const syncTabsScrollState = () => {
  const el = tabsListRef.value
  if (!el) {
    canScrollTabsRight.value = false
    return
  }
  canScrollTabsRight.value = el.scrollWidth - (el.scrollLeft + el.clientWidth) > 2
}

const focusNegativePresetsSection = async () => {
  pendingNegativePresetsFocus = false
  await nextTick()
  const el = negativePresetsAnchorRef.value
  if (el && typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  highlightNegativePresets.value = true
  if (highlightNegativePresetsTimer !== null) {
    clearTimeout(highlightNegativePresetsTimer)
  }
  highlightNegativePresetsTimer = setTimeout(() => {
    highlightNegativePresets.value = false
    highlightNegativePresetsTimer = null
  }, 2000)
}

const onSettingsPanelAfterEnter = () => {
  if (pendingNegativePresetsFocus && activeSettingsTab.value === 'image-tools') {
    void focusNegativePresetsSection()
  }
}

watch(activeSettingsTab, () => {
  void nextTick().then(onSettingsPanelAfterEnter)
})

const syncNarrowViewport = () => {
  if (!narrowViewportMedia) return
  isNarrowViewport.value = narrowViewportMedia.matches
  void nextTick().then(syncTabsScrollState)
}

const runtimeDetailsExpanded = ref(false)
const appSettingsLoaded = ref(false)
const appSettings = reactive({
  script_section_max_concurrency: 10,
  ai_output_language: 'follow_ui' as AIOutputLanguage,
})
const savedAppSettings = reactive({
  script_section_max_concurrency: 10,
  ai_output_language: 'follow_ui' as AIOutputLanguage,
})

const recommendedConsistencyThresholds: ConsistencyThresholds = {
  cids_cross_min: 0.45,
  cids_self_min: 0.6,
  csd_cross_min: 0.35,
  csd_self_min: 0.6,
  occm_min: 70,
  copy_paste_max: 0.3,
}
const consistencyLoaded = ref(false)
const consistencySettings = reactive<ConsistencyThresholds>({
  ...recommendedConsistencyThresholds,
})
const savedConsistencyJson = ref(serializeConsistencySettings(recommendedConsistencyThresholds))
const consistencyRuntime = ref<ConsistencyRuntimeReadiness | null>(null)
const consistencyMetricVersion = ref('')

const llmLoaded = ref(false)
const form = reactive({
  name: '',
  provider: 'openai_compatible' as LLMProvider,
  base_url: '',
  api_key: '',
  clear_api_key: false,
  model_names: [] as string[],
  default_model: '',
})
const savedLlmFormJson = ref(serializeLlmForm(form))

// 子模块未保存状态统一汇总至页面级 useUnsavedGuard，切页或切标签时统一拦截提醒，页面内由各卡片独立保存。
const jevConnectionRef = ref<InstanceType<typeof JevSettingsCard> | null>(null)
const jevSupervisionRef = ref<InstanceType<typeof JevSettingsCard> | null>(null)
const imageToolManagerRef = ref<InstanceType<typeof ImageToolManager> | null>(null)
const negativePresetManagerRef = ref<InstanceType<typeof NegativePromptPresetManager> | null>(null)
const systemPromptManagerRef = ref<InstanceType<typeof SystemPromptManager> | null>(null)
const reviewRuleManagerRef = ref<InstanceType<typeof ScriptReviewRuleManager> | null>(null)

const jevConnectionDirty = ref(false)
const jevSupervisionDirty = ref(false)
const imageToolDirty = ref(false)
const negativePresetsDirty = ref(false)
const systemPromptsDirty = ref(false)
const systemPromptsDirtyCount = ref(0)
const reviewRulesDirty = ref(false)

const onSystemPromptsDirtyChange = (dirty: boolean, count: number) => {
  systemPromptsDirty.value = dirty
  systemPromptsDirtyCount.value = count
}

const appSettingsDirty = computed(
  () =>
    appSettingsLoaded.value &&
    appSettings.script_section_max_concurrency !== savedAppSettings.script_section_max_concurrency,
)

const aiOutputLanguageDirty = computed(
  () =>
    appSettingsLoaded.value &&
    appSettings.ai_output_language !== savedAppSettings.ai_output_language,
)

const consistencySettingsDirty = computed(
  () =>
    consistencyLoaded.value &&
    serializeConsistencySettings(consistencySettings) !== savedConsistencyJson.value,
)

const llmFormDirty = computed(
  () =>
    llmLoaded.value &&
    (serializeLlmForm(form) !== savedLlmFormJson.value || modelDraft.value.trim().length > 0),
)

const unsavedChangeCount = computed(() => {
  if (activeSettingsTab.value === 'api') {
    return (
      (llmFormDirty.value ? 1 : 0) +
      (aiOutputLanguageDirty.value ? 1 : 0) +
      (jevConnectionDirty.value ? 1 : 0)
    )
  }
  if (activeSettingsTab.value === 'image-tools') {
    return (imageToolDirty.value ? 1 : 0) + (negativePresetsDirty.value ? 1 : 0)
  }
  if (activeSettingsTab.value === 'prompts') {
    return systemPromptsDirty.value ? Math.max(1, systemPromptsDirtyCount.value) : 0
  }
  if (activeSettingsTab.value === 'review-rules') {
    return (
      (appSettingsDirty.value ? 1 : 0) +
      (jevSupervisionDirty.value ? 1 : 0) +
      (reviewRulesDirty.value ? 1 : 0)
    )
  }
  return consistencySettingsDirty.value ? 1 : 0
})

const hasUnsavedChanges = computed(() => unsavedChangeCount.value > 0)

const unsavedGuard = useUnsavedGuard({
  isDirty: hasUnsavedChanges,
})

// 拦截浏览器前进/后退引起的同路由 ?tab= 切换，防止未保存表单因切页卸载而静默丢失。
onBeforeRouteUpdate(async (to) => {
  const nextTab = isNegativePresetsDeepLink(to.query, to.hash)
    ? 'image-tools'
    : parseSettingsTab(to.query.tab)
  if (nextTab === activeSettingsTab.value || !hasUnsavedChanges.value) {
    return true
  }
  const confirmed = await unsavedGuard.confirmDiscard()
  if (!confirmed) {
    return false
  }
  discardActiveTabChanges()
  resetChildDirtyFlags()
  return true
})

const selectedConfig = computed(
  () => configs.value.find((config) => config.id === selectedConfigId.value) ?? null,
)
const selectedProviderOption = computed(
  () => providerOptions.value.find((option) => option.value === form.provider) ?? null,
)
const selectedProviderRequiresBaseUrl = computed(
  () => selectedProviderOption.value?.requires_base_url ?? form.provider === 'openai_compatible',
)

const settingsNavItems = computed<Array<{ key: SettingsTabKey; label: string }>>(() => [
  { key: 'api', label: t('settings.tabs.api') },
  { key: 'image-tools', label: t('settings.tabs.imageTools') },
  { key: 'prompts', label: t('systemPrompts.title') },
  { key: 'review-rules', label: t('settings.tabs.scriptsAndReview') },
  { key: 'evaluation', label: t('settings.tabs.evaluation') },
])

const providerLabel = (provider: LLMProvider) => {
  return providerOptions.value.find((option) => option.value === provider)?.label ?? provider
}

const snapshotLlmForm = () => {
  savedLlmFormJson.value = serializeLlmForm(form)
}

const resetForm = () => {
  form.name = ''
  form.provider = 'openai_compatible'
  form.base_url = ''
  form.api_key = ''
  form.clear_api_key = false
  form.model_names = []
  form.default_model = ''
  modelDraft.value = ''
  providerManuallySelected.value = false
}

const fillForm = (config: LLMConfig) => {
  form.name = config.name
  form.provider = config.provider
  form.base_url = config.base_url
  form.api_key = config.api_key ?? ''
  form.clear_api_key = false
  form.model_names = [...config.model_names]
  form.default_model = config.default_model
  modelDraft.value = ''
  providerManuallySelected.value = true
}

const discardLlmForm = () => {
  modelDraft.value = ''
  if (!isCreating.value && selectedConfig.value) {
    fillForm(selectedConfig.value)
    snapshotLlmForm()
    return
  }
  try {
    const parsed = JSON.parse(savedLlmFormJson.value) as typeof form
    Object.assign(form, {
      name: parsed.name,
      provider: parsed.provider,
      base_url: parsed.base_url,
      api_key: parsed.api_key,
      clear_api_key: parsed.clear_api_key,
      model_names: [...parsed.model_names],
      default_model: parsed.default_model,
    })
  } catch {
    resetForm()
    snapshotLlmForm()
  }
}

const discardAppSettings = () => {
  appSettings.script_section_max_concurrency = savedAppSettings.script_section_max_concurrency
}

const discardAiOutputLanguage = () => {
  appSettings.ai_output_language = savedAppSettings.ai_output_language
}

const discardConsistencySettings = () => {
  try {
    const parsed = JSON.parse(savedConsistencyJson.value) as ConsistencyThresholds
    Object.assign(consistencySettings, parsed)
  } catch {
    Object.assign(consistencySettings, recommendedConsistencyThresholds)
  }
}

const resetChildDirtyFlags = () => {
  jevConnectionDirty.value = false
  jevSupervisionDirty.value = false
  imageToolDirty.value = false
  negativePresetsDirty.value = false
  systemPromptsDirty.value = false
  systemPromptsDirtyCount.value = 0
  reviewRulesDirty.value = false
}

const discardActiveTabChanges = () => {
  if (activeSettingsTab.value === 'api') {
    discardLlmForm()
    discardAiOutputLanguage()
    jevConnectionRef.value?.discard()
    return
  }
  if (activeSettingsTab.value === 'image-tools') {
    imageToolManagerRef.value?.discard()
    negativePresetManagerRef.value?.discard()
    return
  }
  if (activeSettingsTab.value === 'prompts') {
    systemPromptManagerRef.value?.discardAll()
    return
  }
  if (activeSettingsTab.value === 'review-rules') {
    discardAppSettings()
    jevSupervisionRef.value?.discard()
    reviewRuleManagerRef.value?.discard()
    return
  }
  discardConsistencySettings()
}

const selectSettingsTab = async (nextTab: SettingsTabKey): Promise<boolean> => {
  if (nextTab === activeSettingsTab.value) return true
  if (hasUnsavedChanges.value) {
    const confirmed = await unsavedGuard.confirmDiscard()
    if (!confirmed) return false
    discardActiveTabChanges()
    resetChildDirtyFlags()
  }
  activeSettingsTab.value = nextTab
  const nextQuery: LocationQueryRaw = { ...route.query, tab: nextTab }
  const hadNegativeSection = nextQuery.section !== undefined
  if (hadNegativeSection) {
    delete nextQuery.section
  }
  const hadNegativeHash = route.hash === '#negative-presets'
  if (route.query.tab !== nextTab || hadNegativeSection || hadNegativeHash) {
    await router.replace(hadNegativeHash ? { query: nextQuery, hash: '' } : { query: nextQuery })
  }
  return true
}

const handleSettingsTabKeydown = async (event: KeyboardEvent, index: number) => {
  const items = settingsNavItems.value
  if (items.length === 0) return
  let targetIndex = -1
  if (event.key === 'ArrowRight') {
    targetIndex = (index + 1) % items.length
  } else if (event.key === 'ArrowLeft') {
    targetIndex = (index - 1 + items.length) % items.length
  } else if (event.key === 'Home') {
    targetIndex = 0
  } else if (event.key === 'End') {
    targetIndex = items.length - 1
  } else {
    return
  }
  event.preventDefault()
  const nextItem = items[targetIndex]
  if (!nextItem) return
  const switched = await selectSettingsTab(nextItem.key)
  if (switched) {
    await nextTick()
    tabButtonRefs.get(nextItem.key)?.focus()
  }
}

const loadConfigs = async () => {
  loading.value = true
  try {
    const [result, providers, appResult] = await Promise.all([
      listLLMConfigs(),
      listLLMProviders(),
      getAppSettings(),
    ])
    providerOptions.value = providers
    appSettings.script_section_max_concurrency = appResult.script_section_max_concurrency
    savedAppSettings.script_section_max_concurrency = appResult.script_section_max_concurrency
    appSettings.ai_output_language = appResult.ai_output_language ?? 'follow_ui'
    savedAppSettings.ai_output_language = appResult.ai_output_language ?? 'follow_ui'
    appSettingsStore.syncFromServer(appResult)
    appSettingsLoaded.value = true
    configs.value = result.items
    activeConfigId.value = result.active_config_id
    const nextSelected =
      configs.value.find((config) => config.id === selectedConfigId.value) ??
      configs.value.find((config) => config.id === result.active_config_id) ??
      configs.value[0] ??
      null
    if (nextSelected !== null) {
      selectedConfigId.value = nextSelected.id
      isCreating.value = false
      fillForm(nextSelected)
    } else {
      selectedConfigId.value = null
      isCreating.value = true
      resetForm()
    }
    snapshotLlmForm()
    llmLoaded.value = true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.loadFailed')))
  } finally {
    loading.value = false
  }
}

const saveAppSettings = async (): Promise<boolean> => {
  savingAppSettings.value = true
  try {
    const result = await updateAppSettings({
      script_section_max_concurrency: appSettings.script_section_max_concurrency,
    })
    appSettings.script_section_max_concurrency = result.script_section_max_concurrency
    savedAppSettings.script_section_max_concurrency = result.script_section_max_concurrency
    appSettingsStore.syncFromServer(result)
    appSettingsLoaded.value = true
    ElMessage.success(t('settings.messages.appSaved'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.appSaveFailed')))
    return false
  } finally {
    savingAppSettings.value = false
  }
}

const saveAiOutputLanguage = async (): Promise<boolean> => {
  savingAiOutputLanguage.value = true
  try {
    const result = await updateAppSettings({
      ai_output_language: appSettings.ai_output_language,
    })
    appSettings.ai_output_language = result.ai_output_language ?? 'follow_ui'
    savedAppSettings.ai_output_language = result.ai_output_language ?? 'follow_ui'
    appSettingsStore.syncFromServer(result)
    appSettingsLoaded.value = true
    ElMessage.success(t('aiOutputLanguage.saved'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.appSaveFailed')))
    return false
  } finally {
    savingAiOutputLanguage.value = false
  }
}

const applyConsistencySettings = (
  result: ConsistencyThresholds & {
    runtime: ConsistencyRuntimeReadiness
    metric_version: string
  },
) => {
  consistencySettings.cids_cross_min = result.cids_cross_min
  consistencySettings.cids_self_min = result.cids_self_min
  consistencySettings.csd_cross_min = result.csd_cross_min
  consistencySettings.csd_self_min = result.csd_self_min
  consistencySettings.occm_min = result.occm_min
  consistencySettings.copy_paste_max = result.copy_paste_max
  savedConsistencyJson.value = serializeConsistencySettings(consistencySettings)
  consistencyRuntime.value = result.runtime
  consistencyMetricVersion.value = result.metric_version
  consistencyLoaded.value = true
}

const loadConsistencySettings = async () => {
  loadingConsistencySettings.value = true
  try {
    const result = await getConsistencySettings()
    applyConsistencySettings(result)
    if (!result.runtime.ready) {
      runtimeDetailsExpanded.value = true
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.consistencyLoadFailed')))
  } finally {
    loadingConsistencySettings.value = false
  }
}

const applyRecommendedConsistencySettings = () => {
  Object.assign(consistencySettings, recommendedConsistencyThresholds)
  ElMessage.info(t('settings.messages.consistencyDefaultsApplied'))
}

const saveConsistencySettings = async (): Promise<boolean> => {
  savingConsistencySettings.value = true
  try {
    applyConsistencySettings(await updateConsistencySettings({ ...consistencySettings }))
    ElMessage.success(t('settings.messages.consistencySaved'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.consistencySaveFailed')))
    return false
  } finally {
    savingConsistencySettings.value = false
  }
}

const selectConfig = async (config: LLMConfig) => {
  if (!isCreating.value && selectedConfigId.value === config.id) return
  if (llmFormDirty.value) {
    const confirmed = await unsavedGuard.confirmDiscard()
    if (!confirmed) return
  }
  selectedConfigId.value = config.id
  isCreating.value = false
  fillForm(config)
  snapshotLlmForm()
}

const createNewConfig = async () => {
  if (llmFormDirty.value) {
    const confirmed = await unsavedGuard.confirmDiscard()
    if (!confirmed) return
  }
  selectedConfigId.value = null
  isCreating.value = true
  resetForm()
  form.name = t('settings.llm.newConfigName')
  snapshotLlmForm()
}

const onProviderChange = () => {
  providerManuallySelected.value = true
  if (!selectedProviderRequiresBaseUrl.value) {
    form.base_url = ''
  }
}

const maybeRecommendProvider = (modelName: string) => {
  if (!isCreating.value || providerManuallySelected.value) {
    return
  }
  const lowerModelName = modelName.toLowerCase()
  const matchedProvider = providerOptions.value.find((option) =>
    option.model_prefixes.some((prefix) => lowerModelName.startsWith(prefix.toLowerCase())),
  )
  if (matchedProvider === undefined || matchedProvider.value === form.provider) {
    return
  }
  form.provider = matchedProvider.value
  if (!matchedProvider.requires_base_url) {
    form.base_url = ''
  }
  ElMessage.info(t('settings.messages.providerRecommended', { provider: matchedProvider.label }))
}

const normalizedModels = () => {
  const seen = new Set<string>()
  const models: string[] = []
  for (const modelName of form.model_names) {
    const normalized = modelName.trim()
    if (normalized && !seen.has(normalized)) {
      models.push(normalized)
      seen.add(normalized)
    }
  }
  return models
}

const addModelName = () => {
  const normalized = modelDraft.value.trim()
  if (!normalized) {
    return
  }
  if (!form.model_names.includes(normalized)) {
    form.model_names.push(normalized)
  }
  maybeRecommendProvider(normalized)
  if (!form.default_model) {
    form.default_model = normalized
  }
  modelDraft.value = ''
}

const removeModelName = (modelName: string) => {
  form.model_names = form.model_names.filter((item) => item !== modelName)
  if (form.default_model === modelName) {
    form.default_model = form.model_names[0] ?? ''
  }
}

const saveConfig = async (): Promise<boolean> => {
  if (modelDraft.value.trim()) {
    addModelName()
  }
  saving.value = true
  try {
    const models = normalizedModels()
    const payload = {
      name: form.name.trim(),
      provider: form.provider,
      base_url: selectedProviderRequiresBaseUrl.value
        ? form.base_url.trim()
        : form.base_url.trim() || null,
      model_names: models,
      default_model: form.default_model || models[0] || null,
      api_key: form.api_key.trim() || null,
      clear_api_key: form.clear_api_key,
    }
    const saved = isCreating.value
      ? await createLLMConfig({ ...payload, is_active: configs.value.length === 0 })
      : await updateLLMConfig(selectedConfigId.value as number, payload)
    selectedConfigId.value = saved.id
    isCreating.value = false
    ElMessage.success(t('settings.messages.saved'))
    await loadConfigs()
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.saveFailed')))
    return false
  } finally {
    saving.value = false
  }
}

const activateSelectedConfig = async () => {
  if (selectedConfigId.value === null) {
    return
  }
  activating.value = true
  try {
    await activateLLMConfig(selectedConfigId.value)
    ElMessage.success(t('settings.messages.activated'))
    if (llmFormDirty.value) {
      // 保留当前表单未保存修改，只同步左侧列表的激活态。
      const result = await listLLMConfigs()
      configs.value = result.items
      activeConfigId.value = result.active_config_id
    } else {
      await loadConfigs()
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.activateFailed')))
  } finally {
    activating.value = false
  }
}

const deleteSelectedConfig = async () => {
  if (selectedConfigId.value === null || selectedConfig.value === null) {
    return
  }
  deleting.value = true
  try {
    await ElMessageBox.confirm(
      t('settings.messages.deleteConfirm', { name: selectedConfig.value.name }),
      t('settings.actions.delete'),
      { type: 'warning' },
    )
    await deleteLLMConfig(selectedConfigId.value)
    selectedConfigId.value = null
    ElMessage.success(t('settings.messages.deleted'))
    await loadConfigs()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(apiErrorMessage(error, t, t('settings.errors.deleteFailed')))
    }
  } finally {
    deleting.value = false
  }
}

const testConfig = async () => {
  testing.value = true
  try {
    const model = form.default_model || form.model_names[0] || ''
    await testLLMConfig({
      config_id: isCreating.value ? null : selectedConfigId.value,
      provider: form.provider,
      base_url: selectedProviderRequiresBaseUrl.value
        ? form.base_url.trim()
        : form.base_url.trim() || null,
      model,
      api_key: form.api_key.trim() || null,
      clear_api_key: form.clear_api_key,
    })
    ElMessage.success(t('settings.messages.testSucceeded'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.testFailed')))
  } finally {
    testing.value = false
  }
}

const formatDate = (value: string | undefined) => {
  return value ? formatLocalDateTime(value, locale.value) : '-'
}

watch(
  () => [route.query.tab, route.query.section, route.hash] as const,
  ([rawTab, , rawHash]) => {
    const wantsNegativePresets = isNegativePresetsDeepLink(route.query, rawHash)
    const parsed = wantsNegativePresets ? 'image-tools' : parseSettingsTab(rawTab)
    const tabChanged = parsed !== activeSettingsTab.value
    if (tabChanged) {
      resetChildDirtyFlags()
      activeSettingsTab.value = parsed
    }
    if (wantsNegativePresets) {
      if (tabChanged) {
        pendingNegativePresetsFocus = true
      } else {
        void focusNegativePresetsSection()
      }
    }
  },
)

watch(locale, () => {
  void nextTick().then(syncTabsScrollState)
})

watch(activeSettingsTab, (tab) => {
  if (tab === 'evaluation' && consistencyRuntime.value === null && !loadingConsistencySettings.value) {
    void loadConsistencySettings()
  }
})

onMounted(() => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    narrowViewportMedia = window.matchMedia('(max-width: 767.98px)')
    syncNarrowViewport()
    narrowViewportMedia.addEventListener('change', syncNarrowViewport)
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', syncTabsScrollState)
  }
  if (typeof ResizeObserver === 'function' && tabsListRef.value) {
    tabsResizeObserver = new ResizeObserver(syncTabsScrollState)
    tabsResizeObserver.observe(tabsListRef.value)
  }
  void nextTick().then(syncTabsScrollState)
  void loadConfigs()
  if (activeSettingsTab.value === 'evaluation') {
    void loadConsistencySettings()
  }
  if (isNegativePresetsDeepLink(route.query, route.hash)) {
    void focusNegativePresetsSection()
  }
})

onBeforeUnmount(() => {
  narrowViewportMedia?.removeEventListener('change', syncNarrowViewport)
  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', syncTabsScrollState)
  }
  tabsResizeObserver?.disconnect()
  tabsResizeObserver = null
  if (highlightNegativePresetsTimer !== null) {
    clearTimeout(highlightNegativePresetsTimer)
    highlightNegativePresetsTimer = null
  }
})
const adviceOpen = ref(false)
const advice = computed(() =>
  Array.from({ length: 8 }, (_, i) => [t('workbench.topic' + i), t('workbench.guide' + i)]),
)
</script>

<template>
  <section v-loading="loading" class="settings-page">
    <ReturnToWorkspaceBar />

    <!-- 顶部吸顶水平分段导航，释放左侧 238px 工作宽度，全页严格零渐变。 -->
    <nav
      class="sheet settings-tabs"
      :class="{ 'settings-tabs--can-scroll-right': canScrollTabsRight }"
      :aria-label="t('settings.title')"
    >
      <div
        ref="tabsListRef"
        class="settings-tabs__list"
        role="tablist"
        :aria-label="t('settings.title')"
        @scroll="syncTabsScrollState"
      >
        <button
          v-for="(item, index) in settingsNavItems"
          :id="`settings-tab-${item.key}`"
          :key="item.key"
          :ref="(el) => setTabButtonRef(item.key, el)"
          type="button"
          role="tab"
          class="settings-tabs__item"
          :class="{ 'is-active': activeSettingsTab === item.key }"
          :aria-selected="activeSettingsTab === item.key"
          :aria-controls="`settings-panel-${item.key}`"
          :tabindex="activeSettingsTab === item.key ? 0 : -1"
          :data-testid="`settings-tab-${item.key}`"
          @click="selectSettingsTab(item.key)"
          @keydown="handleSettingsTabKeydown($event, index)"
        >
          {{ item.label }}
        </button>
      </div>
    </nav>

    <el-dialog
      v-model="adviceOpen"
      :title="t('workbench.guidance')"
      width="min(820px, calc(100vw - 32px))"
      top="6vh"
      class="settings-advice-dialog"
      append-to-body
    >
      <div class="editor-advice">
        <small>{{ t('workbench.guidanceIntro') }}</small>
        <section v-for="[k, text] in advice" :key="k">
          <b>{{ k }}</b>
          <p>{{ text }}</p>
        </section>
      </div>
    </el-dialog>

    <div class="settings-content">
      <div
        v-if="activeSettingsTab === 'api'"
        id="settings-panel-api"
        key="api"
        role="tabpanel"
        aria-labelledby="settings-tab-api"
        class="settings-panel-group"
      >
        <section
          class="sheet api-workspace"
          :class="{ 'api-workspace--single': configs.length === 0 }"
        >
          <aside v-if="configs.length" class="api-workspace__list">
            <header class="api-list-header">
              <div class="api-list-header__title">
                <h2>{{ t('settings.llm.configs') }}</h2>
                <span class="count-pill tabular">{{ configs.length }}</span>
              </div>
              <el-button size="small" :icon="Plus" @click="createNewConfig">
                {{ t('settings.actions.addConfigShort') }}
              </el-button>
            </header>

            <div class="config-items">
              <button
                v-for="config in configs"
                :key="config.id"
                type="button"
                class="config-item"
                :class="{ 'config-item--selected': !isCreating && config.id === selectedConfigId }"
                :aria-pressed="!isCreating && config.id === selectedConfigId"
                @click="selectConfig(config)"
              >
                <span class="config-item__title">
                  <strong>{{ config.name }}</strong>
                  <el-tag
                    v-if="config.is_active"
                    type="success"
                    size="small"
                    effect="plain"
                    :disable-transitions="true"
                  >
                    {{ t('settings.llm.active') }}
                  </el-tag>
                </span>
                <span v-if="config.base_url" class="config-item__url">{{ config.base_url }}</span>
                <small class="config-item__meta tabular">
                  <span>
                    {{ providerLabel(config.provider) }} ·
                    {{ t('settings.llm.modelCount', { count: config.model_names.length }, config.model_names.length) }}
                  </span>
                  <span
                    v-if="config.default_model"
                    class="config-item__model"
                    :title="config.default_model"
                  >
                    {{ config.default_model }}
                  </span>
                </small>
                <span class="config-item__tags">
                  <el-tag
                    :type="config.api_key_set ? 'success' : 'warning'"
                    size="small"
                    effect="plain"
                    :disable-transitions="true"
                  >
                    {{
                      config.api_key_set
                        ? t('settings.llm.keyConfigured')
                        : t('settings.llm.keyMissing')
                    }}
                  </el-tag>
                </span>
              </button>
            </div>
          </aside>

          <div class="api-workspace__detail">
            <header class="panel-header">
              <div class="panel-header__copy">
                <h2>{{ isCreating ? t('settings.llm.createTitle') : t('settings.llm.editTitle') }}</h2>
              </div>
              <div class="panel-header__meta">
                <el-tag
                  v-if="!isCreating && selectedConfig"
                  :type="selectedConfig.api_key_set ? 'success' : 'warning'"
                  effect="plain"
                  size="small"
                  :disable-transitions="true"
                  class="status-tag"
                >
                  {{
                    selectedConfig.api_key_set
                      ? t('settings.llm.keyConfigured')
                      : t('settings.llm.keyMissing')
                  }}
                </el-tag>
                <el-button
                  v-if="configs.length === 0"
                  size="small"
                  :icon="Plus"
                  @click="createNewConfig"
                >
                  {{ t('settings.actions.addConfig') }}
                </el-button>
              </div>
            </header>

            <el-form label-position="top" class="settings-form" @submit.prevent="saveConfig">
              <div class="api-form-grid">
                <el-form-item :label="t('settings.llm.name')">
                  <el-input v-model="form.name" :aria-label="t('settings.llm.name')" />
                </el-form-item>
                <el-form-item :label="t('settings.llm.provider')">
                  <el-select
                    v-model="form.provider"
                    :aria-label="t('settings.llm.provider')"
                    @change="onProviderChange"
                  >
                    <el-option
                      v-for="provider in providerOptions"
                      :key="provider.value"
                      :label="provider.label"
                      :value="provider.value"
                    />
                  </el-select>
                </el-form-item>
              </div>

              <el-form-item
                v-if="selectedProviderRequiresBaseUrl"
                :label="t('settings.llm.baseUrl')"
              >
                <el-input
                  v-model="form.base_url"
                  type="url"
                  :spellcheck="false"
                  :aria-label="t('settings.llm.baseUrl')"
                  placeholder="https://api.openai.com/v1…"
                />
              </el-form-item>

              <el-form-item :label="t('settings.llm.apiKey')" class="api-key-item">
                <el-input
                  v-model="form.api_key"
                  type="password"
                  show-password
                  autocomplete="off"
                  :spellcheck="false"
                  :disabled="form.clear_api_key"
                  :placeholder="t('settings.llm.newKeyPlaceholder')"
                  :aria-label="t('settings.llm.apiKey')"
                />
                <div class="api-key-meta">
                  <el-checkbox v-model="form.clear_api_key">
                    {{ t('settings.llm.clearKey') }}
                  </el-checkbox>
                </div>
              </el-form-item>

              <el-form-item :label="t('settings.llm.modelNames')">
                <div class="model-editor">
                  <div v-if="form.model_names.length" class="model-tags">
                    <el-tag
                      v-for="modelName in form.model_names"
                      :key="modelName"
                      closable
                      :disable-transitions="true"
                      @close="removeModelName(modelName)"
                    >
                      {{ modelName }}
                    </el-tag>
                  </div>
                  <div class="model-input">
                    <el-input
                      v-model="modelDraft"
                      :spellcheck="false"
                      :placeholder="t('settings.llm.modelPlaceholder')"
                      :aria-label="t('settings.llm.modelNames')"
                      @keydown.enter.prevent="addModelName"
                    />
                    <el-button :icon="Plus" @click="addModelName">
                      {{ t('settings.actions.addModel') }}
                    </el-button>
                  </div>
                </div>
              </el-form-item>

              <el-form-item :label="t('settings.llm.defaultModel')" class="api-default-model">
                <el-select
                  v-model="form.default_model"
                  :aria-label="t('settings.llm.defaultModel')"
                >
                  <el-option
                    v-for="modelName in form.model_names"
                    :key="modelName"
                    :label="modelName"
                    :value="modelName"
                  />
                </el-select>
              </el-form-item>
            </el-form>

            <footer class="settings-footer">
              <span class="updated-at tabular">
                {{ t('settings.llm.updatedAt') }}{{ t('reviewRules.labelSeparator') }}{{ isCreating ? '-' : formatDate(selectedConfig?.updated_at) }}
              </span>
              <div class="settings-actions">
                <el-button :icon="Connection" :loading="testing" @click="testConfig">
                  {{ t('settings.actions.test') }}
                </el-button>
                <el-button
                  v-if="!isCreating && selectedConfig && !selectedConfig.is_active"
                  :icon="Star"
                  :loading="activating"
                  @click="activateSelectedConfig"
                >
                  {{ t('settings.actions.activate') }}
                </el-button>
                <el-button
                  v-if="!isCreating"
                  text
                  type="danger"
                  :icon="Delete"
                  :loading="deleting"
                  @click="deleteSelectedConfig"
                >
                  {{ t('settings.actions.delete') }}
                </el-button>
                <el-button type="primary" :icon="Select" :loading="saving" @click="saveConfig">
                  {{ t('settings.actions.save') }}
                </el-button>
              </div>
            </footer>
          </div>
        </section>

        <section class="sheet ai-language-card" data-testid="settings-ai-output-language-card">
          <header class="panel-header">
            <div class="panel-header__copy">
              <h2>{{ t('aiOutputLanguage.cardTitle') }}</h2>
            </div>
          </header>
          <div class="ai-language-card__body">
            <el-form
              label-position="top"
              class="ai-language-card__form"
              @submit.prevent="saveAiOutputLanguage"
            >
              <el-form-item for="" :label="t('aiOutputLanguage.defaultLabel')">
                <template #label>
                  <span class="field-with-info">
                    {{ t('aiOutputLanguage.defaultLabel') }}
                    <InfoTip
                      :content="t('aiOutputLanguage.defaultHelp')"
                      :label="t('aiOutputLanguage.defaultLabel')"
                    />
                  </span>
                </template>
                <el-select
                  v-model="appSettings.ai_output_language"
                  :aria-label="t('aiOutputLanguage.defaultLabel')"
                  data-testid="settings-ai-output-language-select"
                >
                  <el-option
                    value="follow_ui"
                    :label="
                      t('aiOutputLanguage.followUiWithCurrent', {
                        current: t(`aiOutputLanguage.names.${locale === 'en' ? 'en' : 'zh'}`),
                      })
                    "
                  />
                  <el-option value="zh" :label="t('aiOutputLanguage.options.zh')" />
                  <el-option value="en" :label="t('aiOutputLanguage.options.en')" />
                </el-select>
              </el-form-item>
            </el-form>
            <footer class="ai-language-card__footer">
              <el-button
                type="primary"
                :icon="Select"
                :loading="savingAiOutputLanguage"
                data-testid="settings-ai-output-language-save"
                @click="saveAiOutputLanguage"
              >
                {{ t('aiOutputLanguage.saveAction') }}
              </el-button>
            </footer>
          </div>
        </section>

        <JevSettingsCard
          ref="jevConnectionRef"
          mode="connection"
          @dirty-change="jevConnectionDirty = $event"
        />
        </div>

        <div
          v-else-if="activeSettingsTab === 'image-tools'"
          id="settings-panel-image-tools"
          key="image-tools"
          role="tabpanel"
          aria-labelledby="settings-tab-image-tools"
          class="settings-panel-group"
        >
          <ImageToolManager
            ref="imageToolManagerRef"
            @dirty-change="imageToolDirty = $event"
          />
          <div
            id="negative-presets"
            ref="negativePresetsAnchorRef"
            class="settings-anchor-target"
            :class="{ 'is-highlighted': highlightNegativePresets }"
          >
            <NegativePromptPresetManager
              ref="negativePresetManagerRef"
              @dirty-change="negativePresetsDirty = $event"
            />
          </div>
        </div>

        <div
          v-else-if="activeSettingsTab === 'prompts'"
          id="settings-panel-prompts"
          key="prompts"
          role="tabpanel"
          aria-labelledby="settings-tab-prompts"
          class="settings-panel-group"
        >
          <div class="prompts-tab-actions">
            <el-button size="small" plain @click="adviceOpen = true">
              {{ t('workbench.guidance') }}
            </el-button>
          </div>
          <SystemPromptManager
            ref="systemPromptManagerRef"
            @dirty-change="onSystemPromptsDirtyChange"
          />
        </div>

        <div
          v-else-if="activeSettingsTab === 'review-rules'"
          id="settings-panel-review-rules"
          key="review-rules"
          role="tabpanel"
          aria-labelledby="settings-tab-review-rules"
          class="settings-panel-group"
        >
          <!-- 拆分为两张独立边界的纸面卡片，配合下方审查规则卡片形成清晰的三卡层级。 -->
          <div class="scripts-runtime-grid">
            <section class="sheet scripts-runtime-card">
              <header class="runtime-pane-header">
                <h2>{{ t('settings.generation.title') }}</h2>
              </header>
              <el-form
                label-position="top"
                class="runtime-pane-form"
                @submit.prevent="saveAppSettings"
              >
                <el-form-item for="" :label="t('settings.generation.scriptSectionMaxConcurrency')">
                  <template #label>
                    <span class="field-with-info">
                      {{ t('settings.generation.scriptSectionMaxConcurrency') }}
                      <InfoTip
                        :content="t('settings.generation.scriptSectionMaxConcurrencyHint')"
                        :label="t('settings.generation.scriptSectionMaxConcurrency')"
                      />
                    </span>
                  </template>
                  <el-input-number
                    v-model="appSettings.script_section_max_concurrency"
                    class="tabular"
                    :min="1"
                    :max="20"
                    :aria-label="t('settings.generation.scriptSectionMaxConcurrency')"
                  />
                </el-form-item>
              </el-form>
              <footer class="runtime-pane-footer">
                <el-button
                  type="primary"
                  :icon="Select"
                  :loading="savingAppSettings"
                  @click="saveAppSettings"
                >
                  {{ t('settings.actions.saveGeneration') }}
                </el-button>
              </footer>
            </section>

            <JevSettingsCard
              ref="jevSupervisionRef"
              mode="supervision"
              @dirty-change="jevSupervisionDirty = $event"
            />
          </div>

          <ScriptReviewRuleManager
            ref="reviewRuleManagerRef"
            @dirty-change="reviewRulesDirty = $event"
          />
        </div>

        <div
          v-else-if="activeSettingsTab === 'evaluation'"
          id="settings-panel-evaluation"
          key="evaluation"
          role="tabpanel"
          aria-labelledby="settings-tab-evaluation"
          class="settings-panel-group"
        >
        <!-- 卡片 1，只读本地评测环境，与可编辑阈值彻底解耦。 -->
        <section v-loading="loadingConsistencySettings" class="sheet settings-card">
          <header class="panel-header">
            <div class="panel-header__copy">
              <div class="panel-header__title-row">
                <h2>{{ t('settings.consistency.title') }}</h2>
                <el-tag
                  v-if="consistencyRuntime"
                  :type="consistencyRuntime.ready ? 'success' : 'danger'"
                  effect="plain"
                  size="small"
                  :disable-transitions="true"
                  class="status-tag"
                >
                  {{
                    consistencyRuntime.ready
                      ? t('settings.consistency.runtimeReady')
                      : t('settings.consistency.runtimeNotReady')
                  }}
                </el-tag>
              </div>
            </div>
            <el-button
              :icon="RefreshRight"
              :loading="loadingConsistencySettings"
              @click="loadConsistencySettings"
            >
              {{ t('settings.consistency.recheckRuntime') }}
            </el-button>
          </header>

          <div class="runtime-card-body">
            <div class="runtime-disclosure-box">
              <button
                type="button"
                class="runtime-disclosure"
                :aria-expanded="runtimeDetailsExpanded"
                data-testid="consistency-runtime-toggle"
                @click="runtimeDetailsExpanded = !runtimeDetailsExpanded"
              >
                <span class="runtime-disclosure__main">
                  <el-icon class="runtime-disclosure__icon" aria-hidden="true">
                    <ArrowDown v-if="runtimeDetailsExpanded" />
                    <ArrowRight v-else />
                  </el-icon>
                  <strong>{{ t('settings.consistency.runtimeSection') }}</strong>
                </span>
                <span class="runtime-disclosure__action">
                  {{
                    runtimeDetailsExpanded
                      ? t('reviewRules.collapseContext')
                      : t('settings.consistency.expandDetails')
                  }}
                </span>
              </button>

              <div v-if="runtimeDetailsExpanded && consistencyRuntime" class="runtime-descriptions">
                <el-descriptions :column="isNarrowViewport ? 1 : 2" border>
                  <el-descriptions-item :label="t('settings.consistency.metricVersion')">
                    <span class="tabular">{{ consistencyMetricVersion }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item :label="t('settings.consistency.device')">
                    {{ consistencyRuntime.cuda_device || '-' }}
                  </el-descriptions-item>
                  <el-descriptions-item :label="t('settings.consistency.torchVersion')">
                    <span class="tabular">{{ consistencyRuntime.torch_version || '-' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item :label="t('settings.consistency.arcfaceProvider')">
                    {{ consistencyRuntime.arcface_provider.toUpperCase() }}
                  </el-descriptions-item>
                  <el-descriptions-item :label="t('settings.consistency.python')">
                    <span class="technical-detail">{{ consistencyRuntime.python_executable }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item
                    v-if="
                      consistencyRuntime.missing_modules.length ||
                      consistencyRuntime.missing_source_files.length ||
                      consistencyRuntime.missing_weights.length ||
                      consistencyRuntime.invalid_source_files.length ||
                      consistencyRuntime.invalid_weights.length
                    "
                    :label="t('settings.consistency.runtimeIssues')"
                    :span="isNarrowViewport ? 1 : 2"
                  >
                    <span class="technical-detail">
                      {{
                        [
                          ...consistencyRuntime.missing_modules,
                          ...consistencyRuntime.missing_source_files,
                          ...consistencyRuntime.missing_weights,
                          ...consistencyRuntime.invalid_source_files,
                          ...consistencyRuntime.invalid_weights,
                        ].join(', ')
                      }}
                    </span>
                  </el-descriptions-item>
                </el-descriptions>
              </div>
            </div>
          </div>
        </section>

        <!-- 卡片 2，可编辑评测参考阈值（各项说明收进 InfoTip 按需悬停查看）。 -->
        <section v-loading="loadingConsistencySettings" class="sheet settings-card">
          <header class="panel-header">
            <div class="panel-header__copy">
              <div class="title-with-info">
                <h2>{{ t('settings.consistency.thresholdSection') }}</h2>
                <InfoTip
                  :content="`${t('settings.consistency.thresholdHint')} ${t('settings.consistency.snapshotHint')}`"
                  :label="t('settings.consistency.thresholdSection')"
                />
              </div>
            </div>
            <el-button :icon="RefreshRight" @click="applyRecommendedConsistencySettings">
              {{ t('settings.consistency.restoreDefaults') }}
            </el-button>
          </header>

          <div class="settings-form">
            <el-form
              label-position="top"
              class="consistency-threshold-grid"
              @submit.prevent="saveConsistencySettings"
            >
              <el-form-item
                for=""
                :label="t('settings.consistency.cidsCrossMin')"
                class="threshold-cell"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('settings.consistency.cidsCrossMin') }}
                    <InfoTip
                      :content="t('settings.consistency.metricHints.cidsCross')"
                      :label="t('settings.consistency.cidsCrossMin')"
                    />
                  </span>
                </template>
                <el-input-number
                  v-model="consistencySettings.cids_cross_min"
                  class="tabular"
                  :min="0"
                  :max="1"
                  :step="0.01"
                  :precision="2"
                  :aria-label="t('settings.consistency.cidsCrossMin')"
                />
              </el-form-item>
              <el-form-item
                for=""
                :label="t('settings.consistency.cidsSelfMin')"
                class="threshold-cell"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('settings.consistency.cidsSelfMin') }}
                    <InfoTip
                      :content="t('settings.consistency.metricHints.cidsSelf')"
                      :label="t('settings.consistency.cidsSelfMin')"
                    />
                  </span>
                </template>
                <el-input-number
                  v-model="consistencySettings.cids_self_min"
                  class="tabular"
                  :min="0"
                  :max="1"
                  :step="0.01"
                  :precision="2"
                  :aria-label="t('settings.consistency.cidsSelfMin')"
                />
              </el-form-item>
              <el-form-item
                for=""
                :label="t('settings.consistency.csdCrossMin')"
                class="threshold-cell"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('settings.consistency.csdCrossMin') }}
                    <InfoTip
                      :content="t('settings.consistency.metricHints.csdCross')"
                      :label="t('settings.consistency.csdCrossMin')"
                    />
                  </span>
                </template>
                <el-input-number
                  v-model="consistencySettings.csd_cross_min"
                  class="tabular"
                  :min="0"
                  :max="1"
                  :step="0.01"
                  :precision="2"
                  :aria-label="t('settings.consistency.csdCrossMin')"
                />
              </el-form-item>
              <el-form-item
                for=""
                :label="t('settings.consistency.csdSelfMin')"
                class="threshold-cell"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('settings.consistency.csdSelfMin') }}
                    <InfoTip
                      :content="t('settings.consistency.metricHints.csdSelf')"
                      :label="t('settings.consistency.csdSelfMin')"
                    />
                  </span>
                </template>
                <el-input-number
                  v-model="consistencySettings.csd_self_min"
                  class="tabular"
                  :min="0"
                  :max="1"
                  :step="0.01"
                  :precision="2"
                  :aria-label="t('settings.consistency.csdSelfMin')"
                />
              </el-form-item>
              <el-form-item
                for=""
                :label="t('settings.consistency.occmMin')"
                class="threshold-cell"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('settings.consistency.occmMin') }}
                    <InfoTip
                      :content="t('settings.consistency.metricHints.occm')"
                      :label="t('settings.consistency.occmMin')"
                    />
                  </span>
                </template>
                <el-input-number
                  v-model="consistencySettings.occm_min"
                  class="tabular"
                  :min="0"
                  :max="100"
                  :step="1"
                  :precision="1"
                  :aria-label="t('settings.consistency.occmMin')"
                />
              </el-form-item>
              <el-form-item
                for=""
                :label="t('settings.consistency.copyPasteMax')"
                class="threshold-cell"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('settings.consistency.copyPasteMax') }}
                    <InfoTip
                      :content="t('settings.consistency.metricHints.copyPaste')"
                      :label="t('settings.consistency.copyPasteMax')"
                    />
                  </span>
                </template>
                <el-input-number
                  v-model="consistencySettings.copy_paste_max"
                  class="tabular"
                  :min="0"
                  :max="1"
                  :step="0.01"
                  :precision="2"
                  :aria-label="t('settings.consistency.copyPasteMax')"
                />
              </el-form-item>
            </el-form>
          </div>

          <footer class="settings-footer">
            <div class="settings-actions">
              <el-button
                type="primary"
                :icon="Select"
                :loading="savingConsistencySettings"
                @click="saveConsistencySettings"
              >
                {{ t('settings.actions.saveConsistency') }}
              </el-button>
            </div>
          </footer>
        </section>
      </div>
    </div>
  </section>
</template>

<style scoped>
.settings-page {
  display: grid;
  gap: 12px;
  min-width: 0;
}

.settings-tabs {
  position: sticky;
  top: var(--topbar-height);
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 44px;
  padding-right: 10px;
  overflow: hidden;
}

.settings-tabs__list {
  display: flex;
  align-items: center;
  flex: 1 1 auto;
  min-width: 0;
  gap: 4px;
  min-height: 44px;
  padding: 0 12px;
  overflow-x: auto;
  scrollbar-width: none;
}

.workspace-advice {
  flex-shrink: 0;
}

.editor-advice {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 68vh;
  overflow: auto;
  overscroll-behavior: contain;
  padding-right: 4px;
}

.editor-advice small {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.editor-advice section {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 10px;
  border-top: 1px solid var(--c-border);
}

.editor-advice b {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.editor-advice p {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.settings-tabs__list::-webkit-scrollbar {
  display: none;
}

.settings-tabs__item {
  position: relative;
  flex: 0 0 auto;
  padding: 11px 14px;
  border: 0;
  background: transparent;
  color: var(--c-ink-secondary);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
  cursor: pointer;
  transition: color 140ms ease;
}

.settings-tabs__item:hover {
  color: var(--c-ink-primary);
}

/* 设置页二级导航采用平面底部强调条，全页严格零渐变。 */
.settings-tabs__item.is-active {
  color: var(--c-accent-text);
  font-weight: 600;
}

.settings-tabs__item.is-active::after {
  content: '';
  position: absolute;
  left: 10px;
  right: 10px;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--c-accent);
}

.settings-content {
  container-type: inline-size;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  min-width: 0;
}

.settings-panel-group {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  min-width: 0;
}

.settings-anchor-target {
  min-width: 0;
  scroll-margin-top: calc(var(--topbar-height) + 60px);
  border-radius: var(--radius-md);
  transition: box-shadow 220ms ease;
}

.settings-anchor-target.is-highlighted {
  box-shadow:
    0 0 0 2px var(--c-accent),
    0 0 0 6px var(--c-accent-ring);
}

/* 设置页二级页签切换，使用非阻塞入场轻淡过渡，规避 Transition mode="out-in" 在重组件切换时的竞态卡滞。 */
@keyframes settings-panel-enter {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

.settings-panel-group {
  animation: settings-panel-enter 110ms ease-out;
}

.prompts-tab-actions {
  display: flex;
  justify-content: flex-end;
}

.settings-card {
  min-width: 0;
}

/* 模型与 API：统一单纸面 Master-Detail，去除外部漂浮按钮与双层嵌套卡片边框。 */
.api-workspace {
  display: grid;
  grid-template-columns: 280px minmax(0, 1fr);
  overflow: hidden;
  min-width: 0;
}

.api-workspace--single {
  grid-template-columns: minmax(0, 1fr);
}

.api-workspace__list {
  display: flex;
  flex-direction: column;
  min-width: 0;
  border-right: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.api-list-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--c-border);
}

.api-list-header__title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.api-list-header__title h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

.api-workspace__detail {
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: var(--c-surface);
}

.panel-header,
.settings-footer,
.config-item__title,
.settings-actions,
.model-input {
  display: flex;
}

.panel-header,
.settings-footer,
.config-item__title {
  gap: 14px;
  justify-content: space-between;
  align-items: flex-start;
}

.panel-header {
  flex-wrap: wrap;
  padding: 14px 20px;
  border-bottom: 1px solid var(--c-border);
}

.panel-header__copy {
  min-width: 0;
}

.panel-header__meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.panel-header__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.panel-header h2,
.runtime-pane-header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.panel-subtitle {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.status-tag {
  align-self: flex-start;
  flex-shrink: 0;
}

.settings-actions,
.model-input {
  align-items: center;
  gap: 8px;
}

.settings-actions {
  flex-wrap: wrap;
}

.settings-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.config-items {
  display: grid;
  align-content: start;
  gap: 8px;
  padding: 12px;
}

.config-item {
  display: grid;
  gap: 5px;
  width: 100%;
  min-width: 0;
  padding: 11px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: var(--c-surface);
  color: var(--c-ink-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  overflow-wrap: anywhere;
  transition:
    background-color 140ms ease,
    border-color 140ms ease;
}

.config-item:hover {
  border-color: var(--c-border-strong);
  background: var(--c-surface);
}

.config-item--selected {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.config-item--selected:hover {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.config-item__url,
.config-item small {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.config-item__meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.config-item__model {
  display: block;
  min-width: 0;
  color: var(--c-ink-secondary);
  font-family: var(--font-mono);
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.config-item__url {
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.config-item__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.settings-form {
  padding: 14px 20px 6px;
}

.api-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 16px;
}

.api-key-item {
  margin-bottom: 14px;
}

.api-key-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 16px;
  width: 100%;
  margin-top: 6px;
}

.api-default-model {
  max-width: 360px;
}

.field-hint {
  width: 100%;
  margin: 6px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.field-hint--inline {
  width: auto;
  margin-top: 0;
}

.model-editor {
  display: grid;
  width: 100%;
  gap: 10px;
}

.model-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.settings-footer {
  align-items: center;
  flex-wrap: wrap;
  margin-top: auto;
  padding: 10px 20px 14px;
  border-top: 1px solid var(--c-border);
}

.settings-footer__note,
.updated-at {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.settings-footer > .settings-actions {
  margin-left: auto;
}

/* AI 文本输出语言全局默认卡片 */
.ai-language-card {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-width: 0;
}

.ai-language-card__body {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 18px 24px 20px;
}

.ai-language-card__form {
  flex: 1 1 280px;
  max-width: 360px;
}

.ai-language-card__form :deep(.el-form-item) {
  margin-bottom: 0;
}

.ai-language-card__form :deep(.el-select) {
  width: 100%;
}

.ai-language-card__footer {
  display: flex;
  align-items: center;
}

/* 脚本与监督顶部双独立卡片网格，各卡保留独立边界与底栏保存按钮 */
.scripts-runtime-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
  gap: 16px;
  align-items: stretch;
  min-width: 0;
}

.scripts-runtime-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 18px 22px;
}

.runtime-pane-header {
  margin-bottom: 16px;
}

.runtime-pane-form {
  flex: 1;
}

.runtime-pane-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding-top: 12px;
}

/* 一致性评测：本地环境折叠与 3×2 阈值格 */
.runtime-card-body {
  padding: 16px 24px 20px;
}

.runtime-disclosure-box {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  overflow: hidden;
}

.runtime-disclosure {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding: 11px 14px;
  border: 0;
  background: transparent;
  color: var(--c-ink-primary);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease;
}

.runtime-disclosure:hover {
  background: var(--c-surface-hover);
}

.runtime-disclosure__main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.runtime-disclosure__main strong {
  font-weight: 600;
}

.runtime-disclosure__icon {
  color: var(--c-ink-secondary);
  flex-shrink: 0;
}

.runtime-disclosure__action {
  color: var(--c-accent-text);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
}

.runtime-descriptions {
  max-width: 100%;
  padding: 14px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface);
  overflow-x: auto;
}

.consistency-threshold-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}

.threshold-cell {
  margin-bottom: 0;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

@container (max-width: 920px) {
  .settings-content .api-workspace {
    grid-template-columns: minmax(0, 1fr);
  }

  .settings-content .api-workspace__list {
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }

  .settings-content .scripts-runtime-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .settings-content .consistency-threshold-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@container (max-width: 600px) {
  .settings-content .api-form-grid,
  .settings-content .consistency-threshold-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 767.98px) {
  .settings-tabs {
    flex-wrap: wrap;
    gap: 0;
    padding-right: 0;
  }

  .settings-tabs__list {
    width: 100%;
  }

  .workspace-advice {
    width: 100%;
    justify-content: flex-end;
    min-height: 32px;
    padding: 4px 12px;
    border-top: 1px solid var(--c-border);
    border-radius: 0;
  }

  .settings-tabs--can-scroll-right::after {
    content: '';
    position: absolute;
    top: 0;
    right: 0;
    height: 44px;
    width: 32px;
    pointer-events: none;
    box-shadow: var(--shadow-scroll-fade-right);
  }

  .panel-header,
  .settings-form,
  .settings-footer,
  .runtime-card-body {
    padding-right: 16px;
    padding-left: 16px;
  }

  .scripts-runtime-card {
    padding: 16px;
  }

  .panel-header,
  .settings-footer {
    flex-direction: column;
    align-items: flex-start;
  }

  .settings-footer > .settings-actions {
    margin-left: 0;
    justify-content: flex-start;
  }
}
</style>
