<script setup lang="ts">
import {
  Connection,
  Delete,
  MoreFilled,
  Plus,
  RefreshRight,
  Select,
  Star,
  Warning,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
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
  type LLMConfig,
  type LLMProvider,
  type LLMProviderOption,
} from '@/api/settings'
import ReturnToWorkspaceBar from '@/components/layout/ReturnToWorkspaceBar.vue'
import type { SettingsTabKey } from '@/components/layout/shellNavigation'
import ImageToolManager from '@/components/settings/ImageToolManager.vue'
import JevSettingsCard from '@/components/settings/JevSettingsCard.vue'
import ScriptReviewRuleManager from '@/components/settings/ScriptReviewRuleManager.vue'
import SystemPromptManager from '@/components/settings/SystemPromptManager.vue'
import {
  parseSettingsTab,
  serializeConsistencySettings,
  serializeLlmForm,
} from '@/components/settings/settingsUi'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { formatLocalDateTime } from '@/utils/datetime'

const { locale, t } = useI18n()
const route = useRoute()
const router = useRouter()

const loading = ref(false)
const saving = ref(false)
const savingAppSettings = ref(false)
const loadingConsistencySettings = ref(false)
const savingConsistencySettings = ref(false)
const savingAll = ref(false)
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
const activeSettingsTab = ref<SettingsTabKey>(parseSettingsTab(route.query.tab))
const isNarrowViewport = ref(false)
let narrowViewportMedia: MediaQueryList | null = null

const syncNarrowViewport = () => {
  if (!narrowViewportMedia) return
  isNarrowViewport.value = narrowViewportMedia.matches
}

const consistencyAdvancedSections = ref<string[]>([])
const appSettingsLoaded = ref(false)
const appSettings = reactive({
  script_section_max_concurrency: 10,
})
const savedAppSettings = reactive({
  script_section_max_concurrency: 10,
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

// 子模块未保存状态与引用，统一汇聚到页面级 useUnsavedGuard 和底部未保存条。
const jevConnectionRef = ref<InstanceType<typeof JevSettingsCard> | null>(null)
const jevSupervisionRef = ref<InstanceType<typeof JevSettingsCard> | null>(null)
const imageToolManagerRef = ref<InstanceType<typeof ImageToolManager> | null>(null)
const systemPromptManagerRef = ref<InstanceType<typeof SystemPromptManager> | null>(null)
const reviewRuleManagerRef = ref<InstanceType<typeof ScriptReviewRuleManager> | null>(null)

const jevConnectionDirty = ref(false)
const jevSupervisionDirty = ref(false)
const imageToolDirty = ref(false)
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
  if (activeSettingsTab.value === 'general') {
    return (appSettingsDirty.value ? 1 : 0) + (consistencySettingsDirty.value ? 1 : 0)
  }
  if (activeSettingsTab.value === 'api') {
    return (llmFormDirty.value ? 1 : 0) + (jevConnectionDirty.value ? 1 : 0)
  }
  if (activeSettingsTab.value === 'image-tools') {
    return imageToolDirty.value ? 1 : 0
  }
  if (activeSettingsTab.value === 'prompts') {
    return systemPromptsDirty.value ? Math.max(1, systemPromptsDirtyCount.value) : 0
  }
  return (jevSupervisionDirty.value ? 1 : 0) + (reviewRulesDirty.value ? 1 : 0)
})

const hasUnsavedChanges = computed(() => unsavedChangeCount.value > 0)

const unsavedGuard = useUnsavedGuard({
  isDirty: hasUnsavedChanges,
})

// 拦截浏览器前进/后退引起的同路由 ?tab= 切换，防止未保存表单因切页卸载而静默丢失。
onBeforeRouteUpdate(async (to) => {
  const nextTab = parseSettingsTab(to.query.tab)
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
  { key: 'general', label: t('settings.tabs.general') },
  { key: 'api', label: t('settings.tabs.api') },
  { key: 'image-tools', label: t('settings.tabs.imageTools') },
  { key: 'prompts', label: t('systemPrompts.title') },
  { key: 'review-rules', label: t('reviewRules.title') },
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
  systemPromptsDirty.value = false
  systemPromptsDirtyCount.value = 0
  reviewRulesDirty.value = false
}

const discardActiveTabChanges = () => {
  if (activeSettingsTab.value === 'general') {
    discardAppSettings()
    discardConsistencySettings()
    return
  }
  if (activeSettingsTab.value === 'api') {
    discardLlmForm()
    jevConnectionRef.value?.discard()
    return
  }
  if (activeSettingsTab.value === 'image-tools') {
    imageToolManagerRef.value?.discard()
    return
  }
  if (activeSettingsTab.value === 'prompts') {
    systemPromptManagerRef.value?.discardAll()
    return
  }
  jevSupervisionRef.value?.discard()
  reviewRuleManagerRef.value?.discard()
}

const selectSettingsTab = async (nextTab: SettingsTabKey) => {
  if (nextTab === activeSettingsTab.value) return
  if (hasUnsavedChanges.value) {
    const confirmed = await unsavedGuard.confirmDiscard()
    if (!confirmed) return
    discardActiveTabChanges()
    resetChildDirtyFlags()
  }
  activeSettingsTab.value = nextTab
  const nextQuery: LocationQueryRaw = { ...route.query, tab: nextTab }
  if (route.query.tab !== nextTab) {
    await router.replace({ query: nextQuery })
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
    if (!result.runtime.ready && !consistencyAdvancedSections.value.includes('runtime')) {
      consistencyAdvancedSections.value.push('runtime')
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.errors.consistencyLoadFailed')))
  } finally {
    loadingConsistencySettings.value = false
  }
}

const applyRecommendedConsistencySettings = () => {
  Object.assign(consistencySettings, recommendedConsistencyThresholds)
  if (!consistencyAdvancedSections.value.includes('thresholds')) {
    consistencyAdvancedSections.value.push('thresholds')
  }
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

const saveActiveTabChanges = async () => {
  if (savingAll.value || !hasUnsavedChanges.value) return
  savingAll.value = true
  try {
    if (activeSettingsTab.value === 'general') {
      if (appSettingsDirty.value) await saveAppSettings()
      if (consistencySettingsDirty.value) await saveConsistencySettings()
      return
    }
    if (activeSettingsTab.value === 'api') {
      if (llmFormDirty.value) await saveConfig()
      if (jevConnectionDirty.value) await jevConnectionRef.value?.save()
      return
    }
    if (activeSettingsTab.value === 'image-tools') {
      if (imageToolDirty.value) await imageToolManagerRef.value?.save()
      return
    }
    if (activeSettingsTab.value === 'prompts') {
      if (systemPromptsDirty.value) await systemPromptManagerRef.value?.saveAll()
      return
    }
    if (jevSupervisionDirty.value) await jevSupervisionRef.value?.save()
    if (reviewRulesDirty.value) await reviewRuleManagerRef.value?.save()
  } finally {
    savingAll.value = false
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
  () => route.query.tab,
  (rawTab) => {
    const parsed = parseSettingsTab(rawTab)
    if (parsed !== activeSettingsTab.value) {
      resetChildDirtyFlags()
      activeSettingsTab.value = parsed
    }
  },
)

watch(activeSettingsTab, (tab) => {
  if (tab === 'general' && consistencyRuntime.value === null && !loadingConsistencySettings.value) {
    void loadConsistencySettings()
  }
})

onMounted(() => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    narrowViewportMedia = window.matchMedia('(max-width: 767.98px)')
    syncNarrowViewport()
    narrowViewportMedia.addEventListener('change', syncNarrowViewport)
  }
  void loadConfigs()
  if (activeSettingsTab.value === 'general') {
    void loadConsistencySettings()
  }
})

onBeforeUnmount(() => {
  narrowViewportMedia?.removeEventListener('change', syncNarrowViewport)
})
</script>

<template>
  <section v-loading="loading" class="settings-page">
    <ReturnToWorkspaceBar />

    <div class="settings-shell">
      <nav class="sheet settings-nav" :aria-label="t('settings.title')">
        <button
          v-for="item in settingsNavItems"
          :key="item.key"
          type="button"
          class="settings-nav__item"
          :class="{ 'settings-nav__item--active': activeSettingsTab === item.key }"
          :aria-current="activeSettingsTab === item.key ? 'page' : undefined"
          @click="selectSettingsTab(item.key)"
        >
          {{ item.label }}
        </button>
      </nav>

      <div class="settings-content">
        <template v-if="activeSettingsTab === 'review-rules'">
          <JevSettingsCard
            ref="jevSupervisionRef"
            mode="supervision"
            @dirty-change="jevSupervisionDirty = $event"
          />
          <ScriptReviewRuleManager
            ref="reviewRuleManagerRef"
            @dirty-change="reviewRulesDirty = $event"
          />
        </template>

        <SystemPromptManager
          v-if="activeSettingsTab === 'prompts'"
          ref="systemPromptManagerRef"
          @dirty-change="onSystemPromptsDirtyChange"
        />

        <ImageToolManager
          v-if="activeSettingsTab === 'image-tools'"
          ref="imageToolManagerRef"
          @dirty-change="imageToolDirty = $event"
        />

        <template v-if="activeSettingsTab === 'general'">
          <section class="sheet settings-card">
            <header class="panel-header">
              <div class="panel-header__copy">
                <h2>{{ t('settings.generation.title') }}</h2>
                <p class="panel-subtitle">{{ t('settings.generation.description') }}</p>
              </div>
            </header>
            <div class="settings-form settings-form--compact">
              <el-form label-position="top" class="settings-form-grid">
                <el-form-item :label="t('settings.generation.scriptSectionMaxConcurrency')">
                  <el-input-number
                    v-model="appSettings.script_section_max_concurrency"
                    class="tabular"
                    :min="1"
                    :max="20"
                    :aria-label="t('settings.generation.scriptSectionMaxConcurrency')"
                  />
                  <p class="field-hint">
                    {{ t('settings.generation.scriptSectionMaxConcurrencyHint') }}
                  </p>
                </el-form-item>
              </el-form>
            </div>
            <footer class="settings-footer">
              <span class="settings-footer__note">{{ t('settings.generation.appliesToNewTasks') }}</span>
              <div class="settings-actions">
                <el-button
                  type="primary"
                  :icon="Select"
                  :loading="savingAppSettings"
                  @click="saveAppSettings"
                >
                  {{ t('settings.actions.saveGeneration') }}
                </el-button>
              </div>
            </footer>
          </section>

          <section v-loading="loadingConsistencySettings" class="sheet settings-card">
            <header class="panel-header">
              <div class="panel-header__copy">
                <h2>{{ t('settings.consistency.title') }}</h2>
                <p class="panel-subtitle">{{ t('settings.consistency.description') }}</p>
              </div>
              <el-tag
                :type="consistencyRuntime?.ready ? 'success' : 'danger'"
                effect="plain"
              >
                {{
                  consistencyRuntime?.ready
                    ? t('settings.consistency.runtimeReady')
                    : t('settings.consistency.runtimeNotReady')
                }}
              </el-tag>
            </header>
            <div class="settings-form consistency-settings-form">
              <el-collapse v-model="consistencyAdvancedSections" class="settings-advanced-collapse">
                <el-collapse-item name="thresholds">
                  <template #title>
                    <div class="collapse-title">
                      <strong>{{ t('settings.consistency.thresholdSection') }}</strong>
                      <span>{{ t('settings.consistency.thresholdSectionHint') }}</span>
                    </div>
                  </template>
                  <div class="advanced-section-body">
                    <div class="advanced-section-header">
                      <p class="section-hint">{{ t('settings.consistency.thresholdHint') }}</p>
                      <el-button :icon="RefreshRight" @click="applyRecommendedConsistencySettings">
                        {{ t('settings.consistency.restoreDefaults') }}
                      </el-button>
                    </div>
                    <el-form label-position="top" class="consistency-threshold-grid">
                      <el-form-item :label="t('settings.consistency.cidsCrossMin')">
                        <el-input-number
                          v-model="consistencySettings.cids_cross_min"
                          class="tabular"
                          :min="0"
                          :max="1"
                          :step="0.01"
                          :precision="2"
                        />
                        <p class="field-hint">{{ t('settings.consistency.metricHints.cidsCross') }}</p>
                      </el-form-item>
                      <el-form-item :label="t('settings.consistency.cidsSelfMin')">
                        <el-input-number
                          v-model="consistencySettings.cids_self_min"
                          class="tabular"
                          :min="0"
                          :max="1"
                          :step="0.01"
                          :precision="2"
                        />
                        <p class="field-hint">{{ t('settings.consistency.metricHints.cidsSelf') }}</p>
                      </el-form-item>
                      <el-form-item :label="t('settings.consistency.csdCrossMin')">
                        <el-input-number
                          v-model="consistencySettings.csd_cross_min"
                          class="tabular"
                          :min="0"
                          :max="1"
                          :step="0.01"
                          :precision="2"
                        />
                        <p class="field-hint">{{ t('settings.consistency.metricHints.csdCross') }}</p>
                      </el-form-item>
                      <el-form-item :label="t('settings.consistency.csdSelfMin')">
                        <el-input-number
                          v-model="consistencySettings.csd_self_min"
                          class="tabular"
                          :min="0"
                          :max="1"
                          :step="0.01"
                          :precision="2"
                        />
                        <p class="field-hint">{{ t('settings.consistency.metricHints.csdSelf') }}</p>
                      </el-form-item>
                      <el-form-item :label="t('settings.consistency.occmMin')">
                        <el-input-number
                          v-model="consistencySettings.occm_min"
                          class="tabular"
                          :min="0"
                          :max="100"
                          :step="1"
                          :precision="1"
                        />
                        <p class="field-hint">{{ t('settings.consistency.metricHints.occm') }}</p>
                      </el-form-item>
                      <el-form-item :label="t('settings.consistency.copyPasteMax')">
                        <el-input-number
                          v-model="consistencySettings.copy_paste_max"
                          class="tabular"
                          :min="0"
                          :max="1"
                          :step="0.01"
                          :precision="2"
                        />
                        <p class="field-hint">{{ t('settings.consistency.metricHints.copyPaste') }}</p>
                      </el-form-item>
                    </el-form>
                  </div>
                </el-collapse-item>

                <el-collapse-item name="runtime">
                  <template #title>
                    <div class="collapse-title">
                      <strong>{{ t('settings.consistency.runtimeSection') }}</strong>
                      <span>{{ t('settings.consistency.runtimeSectionHint') }}</span>
                    </div>
                  </template>
                  <div class="advanced-section-body">
                    <div v-if="consistencyRuntime" class="runtime-descriptions">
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
                </el-collapse-item>
              </el-collapse>
            </div>
            <footer class="settings-footer">
              <span class="settings-footer__note">{{ t('settings.consistency.snapshotHint') }}</span>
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
        </template>

        <template v-else-if="activeSettingsTab === 'api'">
          <div class="settings-api-toolbar">
            <el-button :icon="Plus" @click="createNewConfig">
              {{ t('settings.actions.addConfig') }}
            </el-button>
          </div>
          <div class="settings-layout" :class="{ 'settings-layout--single': configs.length === 0 }">
            <section v-if="configs.length" class="sheet config-list">
              <header class="panel-header">
                <div class="panel-header__copy">
                  <div class="panel-header__title-row">
                    <h2>{{ t('settings.llm.configs') }}</h2>
                    <span class="count-pill tabular">{{ configs.length }}</span>
                  </div>
                  <p class="panel-subtitle">{{ t('settings.llm.configsDescription') }}</p>
                </div>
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
                    <el-tag v-if="config.is_active" type="success" size="small" effect="plain">
                      {{ t('settings.llm.active') }}
                    </el-tag>
                  </span>
                  <span v-if="config.base_url" class="config-item__url">{{ config.base_url }}</span>
                  <small class="tabular">
                    {{ t('settings.llm.provider') }}{{ t('reviewRules.labelSeparator') }}{{ providerLabel(config.provider) }}
                    ·
                    {{ t('settings.llm.modelCount', { count: config.model_names.length }, config.model_names.length) }}
                    · {{ t('settings.llm.defaultModel') }}{{ t('reviewRules.labelSeparator') }}{{ config.default_model }}
                  </small>
                  <span class="config-item__tags">
                    <el-tag
                      :type="config.api_key_set ? 'success' : 'warning'"
                      size="small"
                      effect="plain"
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
            </section>

            <section class="sheet settings-card">
              <header class="panel-header">
                <div class="panel-header__copy">
                  <h2>{{ isCreating ? t('settings.llm.createTitle') : t('settings.llm.editTitle') }}</h2>
                  <p class="panel-subtitle">{{ t('settings.llm.description') }}</p>
                </div>
                <el-tag
                  v-if="!isCreating && selectedConfig"
                  :type="selectedConfig.api_key_set ? 'success' : 'warning'"
                  effect="plain"
                >
                  {{
                    selectedConfig.api_key_set
                      ? t('settings.llm.keyConfigured')
                      : t('settings.llm.keyMissing')
                  }}
                </el-tag>
              </header>

              <el-form label-position="top" class="settings-form">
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
                <el-form-item
                  v-if="selectedProviderRequiresBaseUrl"
                  :label="t('settings.llm.baseUrl')"
                >
                  <el-input
                    v-model="form.base_url"
                    :spellcheck="false"
                    :aria-label="t('settings.llm.baseUrl')"
                    placeholder="https://api.openai.com/v1"
                  />
                  <p class="field-hint">{{ t('settings.llm.baseUrlRequiredHint') }}</p>
                </el-form-item>
                <el-form-item :label="t('settings.llm.apiKey')">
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
                  <p class="field-hint">{{ t('settings.llm.apiKeyVisibleHint') }}</p>
                </el-form-item>
                <el-form-item>
                  <el-checkbox v-model="form.clear_api_key">
                    {{ t('settings.llm.clearKey') }}
                  </el-checkbox>
                </el-form-item>
                <el-form-item :label="t('settings.llm.modelNames')">
                  <div class="model-editor">
                    <div class="model-tags">
                      <el-tag
                        v-for="modelName in form.model_names"
                        :key="modelName"
                        closable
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
                        @keyup.enter="addModelName"
                      />
                      <el-button :icon="Plus" @click="addModelName">
                        {{ t('settings.actions.addModel') }}
                      </el-button>
                    </div>
                  </div>
                </el-form-item>
                <el-form-item :label="t('settings.llm.defaultModel')">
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
                  <el-dropdown v-if="!isCreating" trigger="click">
                    <el-button :icon="MoreFilled" :disabled="deleting">
                      {{ t('settings.actions.more') }}
                    </el-button>
                    <template #dropdown>
                      <el-dropdown-menu>
                        <el-dropdown-item :icon="Delete" divided @click="deleteSelectedConfig">
                          {{ t('settings.actions.delete') }}
                        </el-dropdown-item>
                      </el-dropdown-menu>
                    </template>
                  </el-dropdown>
                  <el-button type="primary" :icon="Select" :loading="saving" @click="saveConfig">
                    {{ t('settings.actions.save') }}
                  </el-button>
                </div>
              </footer>
            </section>
          </div>
          <JevSettingsCard
            ref="jevConnectionRef"
            mode="connection"
            @dirty-change="jevConnectionDirty = $event"
          />
        </template>
      </div>
    </div>

    <aside
      v-if="hasUnsavedChanges"
      class="settings-unsaved-bar sheet"
      role="status"
      aria-live="polite"
    >
      <div class="settings-unsaved-bar__copy">
        <el-icon class="settings-unsaved-bar__icon" aria-hidden="true"><Warning /></el-icon>
        <span class="tabular">
          {{
            unsavedChangeCount > 1
              ? t('settings.unsavedBar.count', { count: unsavedChangeCount }, unsavedChangeCount)
              : t('settings.unsavedBar.message')
          }}
        </span>
      </div>
      <div class="settings-unsaved-bar__actions">
        <el-button :disabled="savingAll" @click="discardActiveTabChanges">
          {{ t('settings.unsavedBar.discard') }}
        </el-button>
        <el-button type="primary" :loading="savingAll" @click="saveActiveTabChanges">
          {{ t('settings.unsavedBar.save') }}
        </el-button>
      </div>
    </aside>
  </section>
</template>

<style scoped>
.settings-page {
  display: grid;
  gap: 16px;
}

.settings-shell {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}

.settings-content {
  container-type: inline-size;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  min-width: 0;
}

.settings-card {
  min-width: 0;
}

.settings-nav {
  display: grid;
  gap: 4px;
  padding: 8px;
  min-width: 0;
  max-width: 100%;
}

.settings-nav__item {
  width: 100%;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  padding: 10px 12px;
  background: transparent;
  color: var(--c-ink-secondary);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.settings-nav__item:not(.settings-nav__item--active):hover {
  color: var(--c-ink-primary);
  background: var(--c-surface-subtle);
}

/* 设置页二级导航采用平面浅蓝激活态，全页严格零渐变。 */
.settings-nav__item--active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.settings-api-toolbar {
  display: flex;
  justify-content: flex-end;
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

.settings-actions,
.model-input {
  align-items: center;
  gap: 8px;
}

.settings-layout {
  display: grid;
  grid-template-columns: minmax(280px, 340px) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.settings-layout--single {
  grid-template-columns: minmax(0, 1fr);
}

/* 设置面板宽度受侧栏影响，按可用空间切换列数。 */
@container (max-width: 900px) {
  .settings-content .settings-layout {
    grid-template-columns: minmax(0, 1fr);
  }

  .settings-content .consistency-threshold-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@container (max-width: 580px) {
  .settings-content .consistency-threshold-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.panel-header {
  flex-wrap: wrap;
  padding: 18px 24px;
  border-bottom: 1px solid var(--c-border);
}

.panel-header__copy {
  min-width: 0;
}

.panel-header__title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.panel-header h2 {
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

.settings-actions {
  flex-wrap: wrap;
}

.settings-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.config-items {
  display: grid;
  gap: 8px;
  padding: 14px;
}

.config-item {
  display: grid;
  gap: 6px;
  width: 100%;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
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
  background: var(--c-surface-subtle);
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

.config-item__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.settings-form {
  padding: 20px 24px 8px;
}

.settings-form--compact {
  padding-bottom: 4px;
}

.settings-form-grid {
  display: grid;
  max-width: 100%;
  grid-template-columns: minmax(0, 420px);
}

.field-hint {
  width: 100%;
  margin: 6px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.consistency-settings-form {
  display: grid;
  gap: 16px;
}

.settings-advanced-collapse {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
}

.settings-advanced-collapse :deep(.el-collapse-item__header) {
  min-height: 52px;
  height: auto;
  padding: 10px 16px;
  border-radius: var(--radius-md);
}

.settings-advanced-collapse :deep(.el-collapse-item__content) {
  padding-bottom: 0;
}

.collapse-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.collapse-title strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.collapse-title span {
  overflow: hidden;
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 400;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.advanced-section-body {
  padding: 4px 16px 18px;
  min-width: 0;
}

.runtime-descriptions {
  max-width: 100%;
  overflow-x: auto;
}

.technical-detail {
  overflow-wrap: anywhere;
  word-break: break-word;
  font-family: var(--font-mono);
  font-size: 12px;
}

.advanced-section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  margin-bottom: 14px;
}

.section-hint {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.consistency-threshold-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(180px, 1fr));
  gap: 4px 16px;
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
  min-height: 32px;
}

.settings-footer {
  align-items: center;
  flex-wrap: wrap;
  padding: 12px 24px 20px;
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

.settings-unsaved-bar {
  position: sticky;
  bottom: 16px;
  z-index: 15;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 10px 16px;
  border-color: var(--c-job-suspended-border);
  background: var(--c-surface);
  box-shadow: var(--shadow-overlay);
}

.settings-unsaved-bar__copy {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 500;
}

.settings-unsaved-bar__icon {
  color: var(--c-job-suspended-fg);
  font-size: 16px;
  flex-shrink: 0;
}

.settings-unsaved-bar__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.settings-unsaved-bar__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 1023.98px) {
  .settings-shell {
    grid-template-columns: minmax(0, 1fr);
  }

  .settings-nav {
    display: flex;
    overflow-x: auto;
  }

  .settings-nav__item {
    flex: 0 0 auto;
    width: auto;
    min-width: 120px;
    text-align: center;
    white-space: nowrap;
  }

  .settings-layout {
    grid-template-columns: minmax(0, 1fr);
  }

  .consistency-threshold-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 767.98px) {
  .panel-header,
  .settings-form,
  .settings-footer {
    padding-right: 16px;
    padding-left: 16px;
  }

  .panel-header,
  .settings-footer {
    flex-direction: column;
    align-items: stretch;
  }

  .settings-footer > .settings-actions {
    margin-left: 0;
    justify-content: flex-end;
  }

  .collapse-title {
    align-items: flex-start;
    flex-direction: column;
    gap: 2px;
  }

  .collapse-title span {
    max-width: 240px;
  }
}
</style>
