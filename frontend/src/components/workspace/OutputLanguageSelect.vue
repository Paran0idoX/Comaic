<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'

import type { AIOutputLanguage, AIOutputLanguageOverride, ResolvedOutputLanguage } from '@/api/settings'
import { useAppSettingsStore } from '@/stores/appSettings'

/** 统一的运行前 AI 文本输出语言选择器：null 表示跟随全局默认（或当前剧本上次语言）。 */
const props = withDefaults(
  defineProps<{
    modelValue: AIOutputLanguageOverride
    disabled?: boolean
    variant?: 'compact' | 'form'
    /** 外部已有可见 <label> 时隐藏 compact 内置“输出”前缀，避免标签重复。 */
    hidePrefix?: boolean
    ariaLabel?: string
    testId?: string
    /** 当前剧本最近一次运行冻结的输出语言；若与全局默认不同，默认项显式提示沿用本剧本语言。 */
    inheritedLanguage?: ResolvedOutputLanguage | null
  }>(),
  {
    disabled: false,
    variant: 'form',
    hidePrefix: false,
    ariaLabel: undefined,
    testId: undefined,
    inheritedLanguage: null,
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

const usesInheritedLanguage = computed(
  () =>
    (props.inheritedLanguage === 'zh' || props.inheritedLanguage === 'en') &&
    props.inheritedLanguage !== resolvedGlobalEffectiveLanguage.value,
)

const languageName = (lang: ResolvedOutputLanguage) => t(`aiOutputLanguage.names.${lang}`)

const globalDefaultOptionLabel = computed(() => {
  if (usesInheritedLanguage.value && props.inheritedLanguage) {
    return t('aiOutputLanguage.useInheritedLanguage', {
      current: languageName(props.inheritedLanguage),
    })
  }
  return t('aiOutputLanguage.useGlobalDefault', {
    current: languageName(resolvedGlobalEffectiveLanguage.value),
  })
})

const followUiOptionLabel = computed(() =>
  t('aiOutputLanguage.followUiWithCurrent', {
    current: languageName(resolvedUiLocale.value),
  }),
)

/** 全局默认已是“跟随界面语言”且未覆盖继承语言时，隐藏重复的 follow_ui 选项，避免并排出现两个相同的中文/英文项。 */
const showFollowUiOption = computed(
  () =>
    globalDefaultLanguage.value !== 'follow_ui' ||
    usesInheritedLanguage.value ||
    props.modelValue === 'follow_ui',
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
    <template v-if="variant === 'compact' && !hidePrefix" #prefix>
      <span class="output-language-select__prefix" aria-hidden="true">
        {{ t('aiOutputLanguage.compactPrefix') }}
      </span>
    </template>
    <el-option value="" :label="globalDefaultOptionLabel" />
    <el-option v-if="showFollowUiOption" value="follow_ui" :label="followUiOptionLabel" />
    <el-option value="zh" :label="t('aiOutputLanguage.options.zh')" />
    <el-option value="en" :label="t('aiOutputLanguage.options.en')" />
  </el-select>
</template>

<style scoped>
.output-language-select {
  min-width: 0;
  max-width: 100%;
}

.output-language-select--form {
  width: 100%;
}

/* 仅通过 width 控制宽度、不设固定像素 flex-basis，避免在纵向 flex 容器内把宽度作用到高度轴。 */
.output-language-select--compact {
  width: 216px;
  flex-shrink: 1;
}

.output-language-select__prefix {
  display: inline-flex;
  align-items: center;
  padding-right: 6px;
  margin-right: 2px;
  border-right: 1px solid var(--c-border);
  color: var(--c-ink-muted);
  font-size: 11px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
}

@media (max-width: 767.98px) {
  .output-language-select--compact {
    width: 180px;
  }
}
</style>
