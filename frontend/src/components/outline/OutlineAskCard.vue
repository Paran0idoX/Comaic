<script setup lang="ts">
import { Check, EditPen } from '@element-plus/icons-vue'
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { OutlineAskCard } from '@/api/outline'
import {
  applyAskCustomText,
  buildAskCardSubmission,
  createAskDrafts,
  findNextUnansweredIndex,
  isAskDraftAnswered,
  markAskDraftSkipped,
  toggleAskOption,
  type AskCardSubmission,
  type AskQuestionDraft,
} from '@/components/outline/askCard'

const props = defineProps<{
  ask: OutlineAskCard
  disabled?: boolean
}>()

const emit = defineEmits<{
  submit: [submission: AskCardSubmission]
}>()

const { t, locale } = useI18n()
const currentIndex = ref(0)
const drafts = ref<AskQuestionDraft[]>(createAskDrafts(props.ask))
const customInputRef = ref<HTMLInputElement | null>(null)

watch(
  () => props.ask.ask_id,
  () => {
    currentIndex.value = 0
    drafts.value = createAskDrafts(props.ask)
  },
)

const totalQuestions = computed(() => props.ask.questions.length)
const currentQuestion = computed(() => props.ask.questions[currentIndex.value] ?? props.ask.questions[0])
const currentDraft = computed(
  () => drafts.value[currentIndex.value] ?? { selectedOptions: [], customText: '', customOpen: false, skipped: false },
)

const answeredCount = computed(() => drafts.value.filter((item) => isAskDraftAnswered(item)).length)
const canSubmit = computed(() => !props.disabled && answeredCount.value > 0)
const isLastQuestion = computed(() => currentIndex.value >= totalQuestions.value - 1)

const updateCurrentDraft = (next: AskQuestionDraft) => {
  const copied = [...drafts.value]
  copied[currentIndex.value] = next
  drafts.value = copied
}

const selectStep = (index: number) => {
  if (index < 0 || index >= totalQuestions.value) return
  currentIndex.value = index
}

const handleOptionClick = (option: string) => {
  if (props.disabled || !currentQuestion.value) return
  const multi = Boolean(currentQuestion.value.multi_select)
  const nextDraft = toggleAskOption(currentDraft.value, option, multi)
  updateCurrentDraft(nextDraft)
  // 单选选中后若后面仍有未答题目，自动平滑前进到下一题。
  if (!multi && nextDraft.selectedOptions.length > 0 && !isLastQuestion.value) {
    const nextIdx = findNextUnansweredIndex(props.ask.questions, drafts.value, currentIndex.value)
    if (nextIdx !== null) {
      currentIndex.value = nextIdx
    }
  }
}

const openCustomInput = async () => {
  if (props.disabled) return
  updateCurrentDraft({
    ...currentDraft.value,
    customOpen: true,
    skipped: false,
  })
  await nextTick()
  customInputRef.value?.focus()
}

const handleCustomInput = (event: Event) => {
  const target = event.target as HTMLInputElement | null
  if (!target || !currentQuestion.value) return
  updateCurrentDraft(
    applyAskCustomText(currentDraft.value, target.value, Boolean(currentQuestion.value.multi_select)),
  )
}

const handleCustomKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape') {
    event.preventDefault()
    updateCurrentDraft({
      ...currentDraft.value,
      customText: '',
      customOpen: false,
    })
    return
  }
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    if (!currentDraft.value.customText.trim()) return
    if (!isLastQuestion.value) {
      currentIndex.value += 1
    } else if (canSubmit.value) {
      submitAnswers(false)
    }
  }
}

const skipCurrentQuestion = () => {
  if (props.disabled) return
  updateCurrentDraft(markAskDraftSkipped())
  if (!isLastQuestion.value) {
    currentIndex.value += 1
  }
}

const submitAnswers = (skippedAll: boolean) => {
  if (props.disabled) return
  const submission = buildAskCardSubmission(props.ask, drafts.value, {
    skippedAll,
    locale: locale.value,
  })
  emit('submit', submission)
}
</script>

<template>
  <section
    v-if="currentQuestion"
    class="outline-ask-card"
    data-testid="outline-ask-card"
    :aria-label="t('outline.conversation.askCard.ariaLabel')"
  >
    <header class="outline-ask-card__header">
      <div class="outline-ask-card__title-group">
        <span class="outline-ask-card__eyebrow">{{ t('outline.conversation.askCard.title') }}</span>
        <span class="outline-ask-card__counter tabular">
          {{ currentIndex + 1 }} / {{ totalQuestions }}
        </span>
      </div>
      <div
        v-if="totalQuestions > 1"
        class="outline-ask-card__steps"
        role="tablist"
        :aria-label="t('outline.conversation.askCard.stepsAriaLabel')"
      >
        <button
          v-for="(question, idx) in ask.questions"
          :key="question.id"
          type="button"
          role="tab"
          class="outline-ask-card__step"
          :class="{
            'is-active': idx === currentIndex,
            'is-answered': isAskDraftAnswered(drafts[idx]),
            'is-skipped': drafts[idx]?.skipped,
          }"
          :aria-selected="idx === currentIndex"
          :aria-label="t('outline.conversation.askCard.stepLabel', { index: idx + 1 })"
          :disabled="disabled"
          @click="selectStep(idx)"
        >
          {{ idx + 1 }}
        </button>
      </div>
    </header>

    <div class="outline-ask-card__body">
      <p class="outline-ask-card__question">
        <span>{{ currentQuestion.question }}</span>
        <span v-if="currentQuestion.multi_select" class="outline-ask-card__mode-tag">
          {{ t('outline.conversation.askCard.multiSelect') }}
        </span>
      </p>

      <div class="outline-ask-card__options">
        <button
          v-for="option in currentQuestion.options"
          :key="option"
          type="button"
          class="outline-ask-card__option"
          :class="{ 'is-selected': currentDraft.selectedOptions.includes(option) }"
          :aria-pressed="currentDraft.selectedOptions.includes(option)"
          :disabled="disabled"
          data-testid="outline-ask-option"
          @click="handleOptionClick(option)"
        >
          <span class="outline-ask-card__option-text">{{ option }}</span>
          <span class="outline-ask-card__option-meta">
            <el-tag
              v-if="currentQuestion.recommended === option"
              size="small"
              effect="plain"
              type="primary"
            >
              {{ t('outline.conversation.askCard.recommended') }}
            </el-tag>
            <el-icon
              v-if="currentDraft.selectedOptions.includes(option)"
              class="outline-ask-card__check"
              aria-hidden="true"
            >
              <Check />
            </el-icon>
          </span>
        </button>

        <div v-if="currentDraft.customOpen" class="outline-ask-card__custom-row">
          <input
            ref="customInputRef"
            type="text"
            class="outline-ask-card__custom-input"
            :value="currentDraft.customText"
            :disabled="disabled"
            :placeholder="t('outline.conversation.askCard.customPlaceholder')"
            :aria-label="t('outline.conversation.askCard.customPlaceholder')"
            data-testid="outline-ask-custom-input"
            @input="handleCustomInput"
            @keydown="handleCustomKeydown"
          />
        </div>
        <button
          v-else
          type="button"
          class="outline-ask-card__option outline-ask-card__option--custom"
          :disabled="disabled"
          data-testid="outline-ask-custom-trigger"
          @click="openCustomInput"
        >
          <el-icon aria-hidden="true"><EditPen /></el-icon>
          <span>{{ t('outline.conversation.askCard.customTrigger') }}</span>
        </button>
      </div>
    </div>

    <footer class="outline-ask-card__footer">
      <div class="outline-ask-card__footer-left">
        <el-button
          v-if="totalQuestions > 1"
          size="small"
          text
          :disabled="disabled"
          data-testid="outline-ask-skip-one"
          @click="skipCurrentQuestion"
        >
          {{ t('outline.conversation.askCard.skipQuestion') }}
        </el-button>
        <el-button
          size="small"
          text
          :disabled="disabled"
          data-testid="outline-ask-skip-all"
          @click="submitAnswers(true)"
        >
          {{ t('outline.conversation.askCard.skipAll') }}
        </el-button>
      </div>

      <div class="outline-ask-card__footer-right">
        <el-button
          v-if="currentIndex > 0"
          size="small"
          plain
          :disabled="disabled"
          @click="selectStep(currentIndex - 1)"
        >
          {{ t('outline.conversation.askCard.prev') }}
        </el-button>
        <el-button
          v-if="!isLastQuestion"
          size="small"
          plain
          :disabled="disabled"
          @click="selectStep(currentIndex + 1)"
        >
          {{ t('outline.conversation.askCard.next') }}
        </el-button>
        <el-button
          size="small"
          type="primary"
          :disabled="!canSubmit"
          data-testid="outline-ask-submit"
          @click="submitAnswers(false)"
        >
          {{
            totalQuestions > 1
              ? t('outline.conversation.askCard.submitWithCount', {
                  answered: answeredCount,
                  total: totalQuestions,
                })
              : t('outline.conversation.askCard.submit')
          }}
        </el-button>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.outline-ask-card {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  max-height: 48%;
  margin: 0 18px 12px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  box-shadow: var(--shadow-sheet);
  overflow: hidden;
}

.outline-ask-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.outline-ask-card__title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.outline-ask-card__eyebrow {
  color: var(--c-accent-text);
  font-size: 12px;
  font-weight: 600;
}

.outline-ask-card__counter {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.outline-ask-card__steps {
  display: flex;
  align-items: center;
  gap: 6px;
}

.outline-ask-card__step {
  width: 22px;
  height: 22px;
  padding: 0;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--radius-pill);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}

.outline-ask-card__step.is-answered {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.outline-ask-card__step.is-active {
  border-color: var(--c-accent);
  background: var(--c-accent);
  color: var(--c-ink-inverse);
}

.outline-ask-card__step.is-skipped {
  opacity: 0.6;
}

.outline-ask-card__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px;
}

.outline-ask-card__question {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin: 0 0 10px;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
}

.outline-ask-card__mode-tag {
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 400;
}

.outline-ask-card__options {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 210px;
  overflow-y: auto;
}

.outline-ask-card__option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 8px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease;
}

.outline-ask-card__option:hover:not(:disabled) {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.outline-ask-card__option.is-selected {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 500;
}

.outline-ask-card__option--custom {
  justify-content: flex-start;
  border-style: dashed;
  background: var(--c-surface);
  color: var(--c-ink-secondary);
}

.outline-ask-card__option-text {
  flex: 1;
  min-width: 0;
  word-break: break-word;
}

.outline-ask-card__option-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.outline-ask-card__check {
  color: var(--c-accent-text);
  font-size: 14px;
}

.outline-ask-card__custom-row {
  display: flex;
  align-items: center;
}

.outline-ask-card__custom-input {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--c-accent);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.4;
  outline: none;
}

.outline-ask-card__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 14px 10px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.outline-ask-card__footer-left,
.outline-ask-card__footer-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.outline-ask-card__footer :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 767.98px) {
  .outline-ask-card {
    max-height: 44%;
    margin: 0 14px 10px;
  }

  .outline-ask-card__options {
    max-height: none;
  }
}
</style>
