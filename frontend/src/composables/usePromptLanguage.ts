import { computed, reactive, type Ref } from 'vue'

import type { AIOutputLanguageOverride } from '@/api/settings'

export type PromptLanguage = AIOutputLanguageOverride
const languages = reactive<Record<number, AIOutputLanguageOverride>>({})

const parseStoredLanguage = (value: string | null): AIOutputLanguageOverride => {
  if (value === 'follow_ui' || value === 'zh' || value === 'en') {
    return value
  }
  return null
}

/** 生图准备按脚本任务记住运行前 AI 输出语言覆盖；null 表示跟随全局默认。 */
export const usePromptLanguage = (taskId: Ref<number | null>) =>
  computed<AIOutputLanguageOverride>({
    get: () => {
      if (taskId.value === null) return null
      if (taskId.value in languages) return languages[taskId.value] ?? null
      try {
        return parseStoredLanguage(localStorage.getItem(`comaic-prompt-language-${taskId.value}`))
      } catch {
        return null
      }
    },
    set: (language) => {
      if (taskId.value === null) return
      languages[taskId.value] = language
      try {
        const key = `comaic-prompt-language-${taskId.value}`
        if (language === null) {
          localStorage.removeItem(key)
        } else {
          localStorage.setItem(key, language)
        }
      } catch {
        /* 保留会话选择。 */
      }
    },
  })
