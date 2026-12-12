<script setup lang="ts">
import { ElMessage, type InputNumberInstance } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import { getJevConfig, testJevConfig, updateJevConfig, type JevConfig } from '@/api/settings'

const { t } = useI18n()
const props = withDefaults(defineProps<{ mode?: 'connection' | 'supervision' }>(), {
  mode: 'connection',
})
const emit = defineEmits<{
  'dirty-change': [dirty: boolean]
}>()

const isConnection = computed(() => props.mode === 'connection')
const loading = ref(true)
const loaded = ref(false)
const saving = ref(false)
const testing = ref(false)
const clearKey = ref(false)
const thresholdInputRef = ref<InputNumberInstance | null>(null)
const formDisabled = computed(() => saving.value || testing.value || !loaded.value)

const form = reactive({
  base_url: 'https://api.typesafe.ai',
  model: 'jev-1.13.0',
  api_key: '',
  script_supervisor_enabled: false,
  pass_threshold: 0.98,
})

const savedState = reactive({
  base_url: 'https://api.typesafe.ai',
  model: 'jev-1.13.0',
  api_key: '',
  clear_api_key: false,
  script_supervisor_enabled: false,
  pass_threshold: 0.98,
})

const serializeModeFields = () =>
  isConnection.value
    ? JSON.stringify({
        base_url: form.base_url,
        model: form.model,
        api_key: form.api_key,
        clear_api_key: clearKey.value,
      })
    : JSON.stringify({
        script_supervisor_enabled: form.script_supervisor_enabled,
        pass_threshold: form.pass_threshold,
      })

const serializeSavedFields = () =>
  isConnection.value
    ? JSON.stringify({
        base_url: savedState.base_url,
        model: savedState.model,
        api_key: savedState.api_key,
        clear_api_key: savedState.clear_api_key,
      })
    : JSON.stringify({
        script_supervisor_enabled: savedState.script_supervisor_enabled,
        pass_threshold: savedState.pass_threshold,
      })

const isDirty = computed(() => loaded.value && serializeModeFields() !== serializeSavedFields())

const syncThresholdAriaDisabled = async () => {
  await nextTick()
  const root = thresholdInputRef.value?.$el as HTMLElement | undefined
  const input = root?.querySelector('input')
  if (!input) return
  if (formDisabled.value) {
    input.setAttribute('aria-disabled', 'true')
  } else {
    input.removeAttribute('aria-disabled')
  }
}

const applyConfig = (config: JevConfig) => {
  Object.assign(form, {
    base_url: config.base_url,
    model: config.model,
    api_key: config.api_key ?? '',
    script_supervisor_enabled: config.script_supervisor_enabled,
    pass_threshold: config.pass_threshold,
  })
  clearKey.value = false
  Object.assign(savedState, {
    base_url: form.base_url,
    model: form.model,
    api_key: form.api_key,
    clear_api_key: false,
    script_supervisor_enabled: form.script_supervisor_enabled,
    pass_threshold: form.pass_threshold,
  })
  loaded.value = true
}

const discard = () => {
  if (!loaded.value) return
  if (isConnection.value) {
    form.base_url = savedState.base_url
    form.model = savedState.model
    form.api_key = savedState.api_key
    clearKey.value = savedState.clear_api_key
  } else {
    form.script_supervisor_enabled = savedState.script_supervisor_enabled
    form.pass_threshold = savedState.pass_threshold
  }
}

const load = async () => {
  loading.value = true
  try {
    applyConfig(await getJevConfig())
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.jev.loadFailed')))
  } finally {
    loading.value = false
  }
}

const save = async (): Promise<boolean> => {
  if (!loaded.value || saving.value || testing.value) return false
  saving.value = true
  try {
    // 两个设置页只提交本区字段，旧表单不能覆盖另一区的新配置。
    const payload = isConnection.value
      ? {
          base_url: form.base_url,
          model: form.model,
          api_key: form.api_key,
          clear_api_key: clearKey.value,
        }
      : {
          script_supervisor_enabled: form.script_supervisor_enabled,
          pass_threshold: form.pass_threshold,
        }
    applyConfig(await updateJevConfig(payload))
    ElMessage.success(t('settings.jev.saved'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.jev.saveFailed')))
    return false
  } finally {
    saving.value = false
  }
}

const test = async () => {
  testing.value = true
  try {
    const result = await testJevConfig({
      base_url: form.base_url,
      model: form.model,
      api_key: form.api_key,
      clear_api_key: clearKey.value,
    })
    ElMessage.success(t('settings.jev.testSucceeded', { model: result.model }))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('settings.jev.testFailed')))
  } finally {
    testing.value = false
  }
}

const clearChanged = (value: boolean | string | number) => {
  if (value) form.script_supervisor_enabled = false
}

watch(
  isDirty,
  (dirty) => {
    emit('dirty-change', dirty)
  },
  { immediate: true },
)

watch(formDisabled, () => {
  void syncThresholdAriaDisabled()
})

onMounted(() => {
  void load()
  void syncThresholdAriaDisabled()
})

watch(() => props.mode, load)

onBeforeUnmount(() => {
  emit('dirty-change', false)
})

defineExpose({
  isDirty,
  save,
  discard,
})
</script>

<template>
  <section
    v-loading="loading"
    class="jev-card sheet"
    :data-testid="isConnection ? 'jev-settings' : 'jev-supervision-settings'"
  >
    <header class="jev-card__header">
      <h2>{{ t(isConnection ? 'settings.jev.title' : 'settings.jev.supervisionTitle') }}</h2>
      <p>{{ t(isConnection ? 'settings.jev.description' : 'settings.jev.supervisionDescription') }}</p>
    </header>
    <el-form label-position="top" :disabled="formDisabled">
      <div v-if="isConnection" class="jev-fields">
        <el-form-item :label="t('settings.llm.baseUrl')">
          <el-input
            v-model="form.base_url"
            :spellcheck="false"
            data-testid="jev-base-url"
          />
        </el-form-item>
        <el-form-item :label="t('settings.jev.model')">
          <el-input
            v-model="form.model"
            :spellcheck="false"
            data-testid="jev-model"
          />
        </el-form-item>
      </div>
      <el-form-item v-if="isConnection" :label="t('settings.llm.apiKey')">
        <el-input
          v-model="form.api_key"
          type="password"
          show-password
          autocomplete="off"
          :spellcheck="false"
          :disabled="clearKey"
          :placeholder="t('settings.jev.keyPlaceholder')"
          data-testid="jev-api-key"
        />
        <span class="jev-hint">{{ t('settings.jev.keyHint') }}</span>
        <el-checkbox
          v-model="clearKey"
          data-testid="jev-clear-key"
          @change="clearChanged"
        >
          {{ t('settings.llm.clearKey') }}
        </el-checkbox>
      </el-form-item>
      <div v-if="!isConnection" class="jev-fields">
        <el-form-item :label="t('settings.jev.enable')">
          <el-switch
            v-model="form.script_supervisor_enabled"
            :disabled="clearKey"
            data-testid="jev-enabled"
          />
        </el-form-item>
        <el-form-item :label="t('settings.jev.threshold')">
          <!-- 原地更新 disabled 与 aria-disabled，避免动态 :key 重建导致键盘焦点丢失。 -->
          <el-input-number
            ref="thresholdInputRef"
            v-model="form.pass_threshold"
            class="tabular"
            :disabled="formDisabled"
            :min="0"
            :max="1"
            :step="0.001"
            :precision="3"
            data-testid="jev-threshold"
          />
        </el-form-item>
      </div>
      <p v-if="!isConnection" class="jev-hint">{{ t('settings.jev.thresholdHint') }}</p>
    </el-form>
    <footer class="jev-card__footer">
      <el-button :disabled="loading || saving || testing" @click="load">
        {{ t('settings.jev.reload') }}
      </el-button>
      <el-button
        v-if="isConnection"
        :loading="testing"
        :disabled="!loaded || saving"
        @click="test"
      >
        {{ t('settings.actions.test') }}
      </el-button>
      <el-button
        type="primary"
        :loading="saving"
        :disabled="!loaded || testing"
        @click="save"
      >
        {{ t('settings.actions.save') }}
      </el-button>
    </footer>
  </section>
</template>

<style scoped>
.jev-card {
  padding: 20px 24px;
}

.jev-card__header {
  margin-bottom: 18px;
}

.jev-card__header h2 {
  margin: 0 0 6px;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.jev-card__header p,
.jev-hint {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.jev-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.jev-hint {
  display: block;
  width: 100%;
  margin-top: 6px;
}

.jev-card__footer {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 18px;
}

.jev-card__footer :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 767.98px) {
  .jev-card {
    padding: 16px;
  }

  .jev-fields {
    grid-template-columns: 1fr;
    gap: 0;
  }
}
</style>
