<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'

import type { AIOutputLanguage, AIOutputLanguageOverride, ResolvedOutputLanguage } from '@/api/settings'
import { useAppSettingsStore } from '@/stores/appSettings'

/** 统一的运行前 AI 文本输出语言选择器：null 表示跟随全局默认设置。 */
const props = withDefaults(
  defineProps<{
    modelValue: AIOutputLanguageOverride
    disabled?: boolean
    variant?: 'compact' | 'form'
    ariaLabel?: string
    testId?: string
  }>(),
  {
    disabled: false,
    variant: 'form',
    ariaLabel: undefined,
    testId: undefined,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: AIOutputLanguageOverride]
  change: [value: AIOutputLanguageOverride]
}>()

const { locale, t } = useI18n()
const appSettingsStore = useAppSettingsStore()
const { aiOutputLanguage: globalDefaultLanguage } = storeToRefs(appSettingsStore)

onMounted(() => {
  void appSettingsStore.ensureLoaded().catch(() => undefined)
})

const resolvedUiLocale = computed<ResolvedOutputLanguage>(() =>
  locale.value === 'en' ? 'en' : 'zh',
)

const resolvedGlobalEffectiveLanguage = computed<ResolvedOutputLanguage>(() => {
  const mode = globalDefaultLanguage.value
  if (mode === 'zh' || mode === 'en') return mode
  return resolvedUiLocale.value
})

const languageName = (lang: ResolvedOutputLanguage) => t(`aiOutputLanguage.names.${lang}`)

const globalDefaultOptionLabel = computed(() =>
  t('aiOutputLanguage.useGlobalDefault', {
    current: languageName(resolvedGlobalEffectiveLanguage.value),
  }),
)

const followUiOptionLabel = computed(() =>
  t('aiOutputLanguage.followUiWithCurrent', {
    current: languageName(resolvedUiLocale.value),
  }),
)

type SelectInternalValue = '' | AIOutputLanguage

const internalValue = computed<SelectInternalValue>({
  get: () => props.modelValue ?? '',
  set: (value) => {
    const next: AIOutputLanguageOverride = value === '' ? null : value
    emit('update:modelValue', next)
    emit('change', next)
  },
})

const computedAriaLabel = computed(() => props.ariaLabel || t('aiOutputLanguage.label'))
</script>

<template>
  <el-select
    v-model="internalValue"
    class="output-language-select"
    :class="`output-language-select--${variant}`"
    :size="variant === 'compact' ? 'small' : 'default'"
    :disabled="disabled"
    :empty-values="[undefined, null]"
    :placeholder="globalDefaultOptionLabel"
    :aria-label="computedAriaLabel"
    :data-testid="testId"
  >
    <el-option value="" :label="globalDefaultOptionLabel" />
    <el-option value="follow_ui" :label="followUiOptionLabel" />
    <el-option value="zh" :label="t('aiOutputLanguage.options.zh')" />
    <el-option value="en" :label="t('aiOutputLanguage.options.en')" />
  </el-select>
</template>

<style scoped>
.output-language-select--form {
  width: 100%;
}

.output-language-select--compact {
  width: 190px;
  flex: 0 1 190px;
}

@media (max-width: 767.98px) {
  .output-language-select--compact {
    width: 152px;
    flex: 0 1 152px;
  }
}
</style>
