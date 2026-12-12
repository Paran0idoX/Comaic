<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { apiErrorMessage } from '@/api/errors'
import { getJevConfig, updateJevConfig, testJevConfig, type JevConfig } from '@/api/settings'

const { t } = useI18n()
const props = withDefaults(defineProps<{ mode?: 'connection' | 'supervision' }>(), { mode: 'connection' })
const isConnection = computed(() => props.mode === 'connection')
const loading = ref(true)
const loaded = ref(false)
const saving = ref(false)
const testing = ref(false)
const clearKey = ref(false)
const form = reactive({
  base_url: 'https://api.typesafe.ai', model: 'jev-1.13.0', api_key: '',
  script_supervisor_enabled: false, pass_threshold: 0.98,
})

const applyConfig = (config: JevConfig) => {
  Object.assign(form, { base_url: config.base_url, model: config.model, api_key: config.api_key ?? '',
    script_supervisor_enabled: config.script_supervisor_enabled, pass_threshold: config.pass_threshold })
  clearKey.value = false
  loaded.value = true
}

const load = async () => {
  loading.value = true
  try { applyConfig(await getJevConfig()) }
  catch (error) { ElMessage.error(apiErrorMessage(error, t, t('settings.jev.loadFailed'))) }
  finally { loading.value = false }
}

const save = async () => {
  saving.value = true
  try {
    // 两个设置页只提交本区字段，旧表单不能覆盖另一区的新配置。
    const payload = isConnection.value
      ? { base_url: form.base_url, model: form.model, api_key: form.api_key, clear_api_key: clearKey.value }
      : { script_supervisor_enabled: form.script_supervisor_enabled, pass_threshold: form.pass_threshold }
    applyConfig(await updateJevConfig(payload))
    ElMessage.success(t('settings.jev.saved'))
  } catch (error) { ElMessage.error(apiErrorMessage(error, t, t('settings.jev.saveFailed'))) }
  finally { saving.value = false }
}

const test = async () => {
  testing.value = true
  try {
    const result = await testJevConfig({ base_url: form.base_url, model: form.model,
      api_key: form.api_key, clear_api_key: clearKey.value })
    ElMessage.success(t('settings.jev.testSucceeded', { model: result.model }))
  } catch (error) { ElMessage.error(apiErrorMessage(error, t, t('settings.jev.testFailed'))) }
  finally { testing.value = false }
}

const clearChanged = (value: boolean | string | number) => {
  if (value) form.script_supervisor_enabled = false
}

onMounted(load)
watch(() => props.mode, load)
</script>

<template>
  <section v-loading="loading" class="jev-card panel" :data-testid="isConnection ? 'jev-settings' : 'jev-supervision-settings'">
    <header>
      <h2>{{ t(isConnection ? 'settings.jev.title' : 'settings.jev.supervisionTitle') }}</h2>
      <p>{{ t(isConnection ? 'settings.jev.description' : 'settings.jev.supervisionDescription') }}</p>
    </header>
    <el-form label-position="top" :disabled="saving || testing || !loaded">
      <div v-if="isConnection" class="jev-fields">
        <el-form-item :label="t('settings.llm.baseUrl')">
          <el-input v-model="form.base_url" data-testid="jev-base-url" />
        </el-form-item>
        <el-form-item :label="t('settings.jev.model')">
          <el-input v-model="form.model" data-testid="jev-model" />
        </el-form-item>
      </div>
      <el-form-item v-if="isConnection" :label="t('settings.llm.apiKey')">
        <el-input v-model="form.api_key" type="password" show-password autocomplete="off"
          :disabled="clearKey" :placeholder="t('settings.jev.keyPlaceholder')" data-testid="jev-api-key" />
        <span class="jev-hint">{{ t('settings.jev.keyHint') }}</span>
        <el-checkbox v-model="clearKey" @change="clearChanged" data-testid="jev-clear-key">
          {{ t('settings.llm.clearKey') }}
        </el-checkbox>
      </el-form-item>
      <div v-if="!isConnection" class="jev-fields">
        <el-form-item :label="t('settings.jev.enable')">
          <el-switch v-model="form.script_supervisor_enabled" :disabled="clearKey" data-testid="jev-enabled" />
        </el-form-item>
        <el-form-item :label="t('settings.jev.threshold')">
          <!-- 此控件只在挂载时设置 aria-disabled；重建以同步加载和请求后的可访问状态。 -->
          <el-input-number :key="`${loaded}-${saving}-${testing}`" v-model="form.pass_threshold" :min="0" :max="1" :step="0.001"
            :precision="3" data-testid="jev-threshold" />
        </el-form-item>
      </div>
      <p v-if="!isConnection" class="jev-hint">{{ t('settings.jev.thresholdHint') }}</p>
    </el-form>
    <footer>
      <el-button @click="load" :disabled="loading || saving || testing">{{ t('settings.jev.reload') }}</el-button>
      <el-button v-if="isConnection" @click="test" :loading="testing" :disabled="!loaded || saving">{{ t('settings.actions.test') }}</el-button>
      <el-button type="primary" @click="save" :loading="saving" :disabled="!loaded || testing">{{ t('settings.actions.save') }}</el-button>
    </footer>
  </section>
</template>

<style scoped>
.jev-card { padding: 24px; }
h2 { margin: 0 0 8px; font-size: 18px; }
header p, .jev-hint { color: var(--el-text-color-secondary); font-size: 13px; line-height: 1.6; }
header { margin-bottom: 20px; }
.jev-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; }
.jev-hint { display: block; width: 100%; }
footer { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; margin-top: 20px; }
@media (max-width: 640px) { .jev-fields { grid-template-columns: 1fr; gap: 0; } }
</style>
