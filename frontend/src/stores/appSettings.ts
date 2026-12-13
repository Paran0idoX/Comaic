import { defineStore } from 'pinia'
import { ref } from 'vue'

import {
  getAppSettings,
  type AIOutputLanguage,
  type AppSettings,
} from '@/api/settings'

/** 缓存应用全局运行设置，供各工作区的运行前 AI 输出语言选择器实时展示当前全局默认值。 */
export const useAppSettingsStore = defineStore('appSettings', () => {
  const aiOutputLanguage = ref<AIOutputLanguage>('follow_ui')
  const scriptSectionMaxConcurrency = ref<number>(10)
  const loaded = ref(false)
  const loading = ref(false)
  let pendingLoad: Promise<AppSettings> | null = null

  const syncFromServer = (settings: AppSettings) => {
    scriptSectionMaxConcurrency.value = settings.script_section_max_concurrency
    aiOutputLanguage.value = settings.ai_output_language ?? 'follow_ui'
    loaded.value = true
  }

  const refresh = async (): Promise<AppSettings> => {
    if (pendingLoad) return pendingLoad
    loading.value = true
    pendingLoad = getAppSettings()
      .then((result) => {
        syncFromServer(result)
        return result
      })
      .finally(() => {
        loading.value = false
        pendingLoad = null
      })
    return pendingLoad
  }

  const ensureLoaded = async (): Promise<void> => {
    if (loaded.value) return
    await refresh()
  }

  return {
    aiOutputLanguage,
    scriptSectionMaxConcurrency,
    loaded,
    loading,
    syncFromServer,
    refresh,
    ensureLoaded,
  }
})
