import type {
  OutlineAskAnswerItem,
  OutlineAskAnswersPayload,
  OutlineAskCard,
  OutlineAskQuestion,
} from '@/api/outline'

export type AskQuestionDraft = {
  selectedOptions: string[]
  customText: string
  customOpen: boolean
  skipped: boolean
}

export type AskCardSubmission = {
  payload: OutlineAskAnswersPayload
  displayMessage: string
}

export const createEmptyAskDraft = (): AskQuestionDraft => ({
  selectedOptions: [],
  customText: '',
  customOpen: false,
  skipped: false,
})

export const createAskDrafts = (ask: OutlineAskCard | null | undefined): AskQuestionDraft[] => {
  if (!ask || !Array.isArray(ask.questions)) {
    return []
  }
  return ask.questions.map(() => createEmptyAskDraft())
}

export const isAskDraftAnswered = (draft: AskQuestionDraft | undefined): boolean => {
  if (!draft || draft.skipped) return false
  return draft.selectedOptions.length > 0 || draft.customText.trim().length > 0
}

export const toggleAskOption = (
  draft: AskQuestionDraft,
  option: string,
  multiSelect: boolean,
): AskQuestionDraft => {
  if (multiSelect) {
    const exists = draft.selectedOptions.includes(option)
    const nextSelected = exists
      ? draft.selectedOptions.filter((item) => item !== option)
      : [...draft.selectedOptions, option]
    return {
      ...draft,
      selectedOptions: nextSelected,
      skipped: false,
    }
  }
  const alreadyOnly = draft.selectedOptions.length === 1 && draft.selectedOptions[0] === option
  return {
    ...draft,
    selectedOptions: alreadyOnly ? [] : [option],
    customText: alreadyOnly ? draft.customText : '',
    customOpen: alreadyOnly ? draft.customOpen : false,
    skipped: false,
  }
}

export const applyAskCustomText = (
  draft: AskQuestionDraft,
  text: string,
  multiSelect: boolean,
): AskQuestionDraft => {
  const trimmed = text.trim()
  return {
    ...draft,
    selectedOptions: !multiSelect && trimmed.length > 0 ? [] : draft.selectedOptions,
    customText: text,
    customOpen: true,
    skipped: false,
  }
}

export const markAskDraftSkipped = (): AskQuestionDraft => ({
  selectedOptions: [],
  customText: '',
  customOpen: false,
  skipped: true,
})

export const findNextUnansweredIndex = (
  questions: OutlineAskQuestion[],
  drafts: AskQuestionDraft[],
  currentIndex: number,
): number | null => {
  for (let i = currentIndex + 1; i < questions.length; i += 1) {
    const d = drafts[i]
    if (!d || (!isAskDraftAnswered(d) && !d.skipped)) {
      return i
    }
  }
  return null
}

const formatItemAnswer = (item: OutlineAskAnswerItem): string => {
  const parts: string[] = []
  for (const opt of item.selected_options) {
    const cleaned = opt.trim()
    if (cleaned && !parts.includes(cleaned)) {
      parts.push(cleaned)
    }
  }
  const custom = item.custom_text.trim()
  if (custom && !parts.includes(custom)) {
    parts.push(custom)
  }
  return parts.join(' / ')
}

/** 组装提交载荷与对话气泡展示文本，前后端格式保持一致。 */
export const buildAskCardSubmission = (
  ask: OutlineAskCard,
  drafts: AskQuestionDraft[],
  options: { skippedAll?: boolean; locale?: string } = {},
): AskCardSubmission => {
  const isEnglish = (options.locale ?? 'zh').toLowerCase().startsWith('en')
  const skippedAll = Boolean(options.skippedAll)

  const answers: OutlineAskAnswerItem[] = ask.questions.map((question, index) => {
    const draft = drafts[index] ?? createEmptyAskDraft()
    const customText = draft.customText.trim()
    const selectedOptions = draft.selectedOptions.map((item) => item.trim()).filter(Boolean)
    const isSkipped = skippedAll || draft.skipped || (selectedOptions.length === 0 && !customText)
    return {
      question_id: question.id,
      question: question.question,
      selected_options: isSkipped ? [] : selectedOptions,
      custom_text: isSkipped ? '' : customText,
      skipped: isSkipped,
    }
  })

  const anyAnswered = !skippedAll && answers.some((item) => !item.skipped)
  const payload: OutlineAskAnswersPayload = {
    ask_id: ask.ask_id,
    answers,
    skipped_all: !anyAnswered,
  }

  if (!anyAnswered) {
    return {
      payload,
      displayMessage: isEnglish
        ? 'Skipped these questions. Please continue with your recommended direction or propose the next step.'
        : '跳过这些问题，请按你的建议继续推进或换个角度继续讨论。',
    }
  }

  const lines = answers.map((item, index) => {
    const text = item.skipped ? '' : formatItemAnswer(item)
    const label = text || (isEnglish ? 'Skipped' : '已跳过')
    return `${index + 1}. ${item.question} -> ${label}`
  })
  const header = isEnglish
    ? 'Here are my answers to the questions:'
    : '针对上述问题，我的选择如下：'
  return {
    payload,
    displayMessage: `${header}\n${lines.join('\n')}`,
  }
}
