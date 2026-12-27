<script setup lang="ts">
import { ArrowDown, Promotion, VideoPause } from '@element-plus/icons-vue'
import MarkdownIt from 'markdown-it'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { OutlineAskCard } from '@/api/outline'
import OutlineAskCardView from '@/components/outline/OutlineAskCard.vue'
import type { AskCardSubmission } from '@/components/outline/askCard'
import {
  FOLLOW_BOTTOM_THRESHOLD_PX,
  isScrolledAwayFromBottom,
} from '@/components/outline/outlineUi'

// 对话回复仅做安全 Markdown 渲染（禁用原始 HTML），避免把 **加粗** / 列表原样露给用户。
const chatMarkdown = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
})
const renderChatMarkdown = (content: string): string => chatMarkdown.render(content)

export type ConversationMessage = {
  id: number
  role: 'user' | 'agent'
  content: string
  streaming?: boolean
  cancelled?: boolean
}

const props = defineProps<{
  messages: ConversationMessage[]
  threadId: string
  loading: boolean
  streaming: boolean
  disabled: boolean
  pendingAsk?: OutlineAskCard | null
}>()

const emit = defineEmits<{
  send: [message: string]
  submitAsk: [submission: AskCardSubmission]
  cancel: []
}>()

const { t } = useI18n()
const draft = ref('')
const scrollContainerRef = ref<HTMLElement | null>(null)
const autoFollow = ref(true)
const showScrollToBottom = ref(false)
// 点击「回到底部」执行平滑滚动期间保护跟底状态，避免中间帧触发 scroll 把按钮闪回并关闭跟底。
let isJumpingToBottom = false
let lastObservedScrollTop = 0
let jumpEndTimer: ReturnType<typeof setTimeout> | null = null

const clearJumpTimer = () => {
  if (jumpEndTimer !== null) {
    clearTimeout(jumpEndTimer)
    jumpEndTimer = null
  }
}

const prefersReducedMotion = (): boolean =>
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

const canSend = computed(() => draft.value.trim().length > 0 && !props.disabled && !props.streaming)

const messageScrollKey = computed(() =>
  [
    ...props.messages.map(
      (message) =>
        `${message.id}:${message.content.length}:${message.streaming ? '1' : '0'}:${message.cancelled ? '1' : '0'}`,
    ),
    `ask:${props.pendingAsk?.ask_id ?? ''}`,
  ].join('|'),
)

const finishJumpToBottom = () => {
  isJumpingToBottom = false
  clearJumpTimer()
  updateScrollState()
}

const updateScrollState = () => {
  const el = scrollContainerRef.value
  if (!el) return
  const away = isScrolledAwayFromBottom(
    {
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
    },
    FOLLOW_BOTTOM_THRESHOLD_PX,
  )
  lastObservedScrollTop = el.scrollTop
  autoFollow.value = !away
  showScrollToBottom.value = away
}

const scrollToBottom = async (behavior: ScrollBehavior = 'auto') => {
  // 历史消息加载和 token 流式更新都会触发 DOM 变化，等渲染完成后再滚动。
  await nextTick()
  const el = scrollContainerRef.value
  if (!el) return
  const resolvedBehavior: ScrollBehavior =
    behavior === 'smooth' && prefersReducedMotion() ? 'auto' : behavior
  if (typeof el.scrollTo === 'function') {
    el.scrollTo({ top: el.scrollHeight, behavior: resolvedBehavior })
  } else {
    el.scrollTop = el.scrollHeight
  }
  if (resolvedBehavior === 'auto') {
    lastObservedScrollTop = el.scrollTop
  }
}

const jumpToBottom = async () => {
  const el = scrollContainerRef.value
  autoFollow.value = true
  showScrollToBottom.value = false
  const useSmooth = !prefersReducedMotion()
  if (useSmooth && el) {
    isJumpingToBottom = true
    lastObservedScrollTop = el.scrollTop
    clearJumpTimer()
    jumpEndTimer = setTimeout(() => {
      finishJumpToBottom()
    }, 650)
  } else {
    isJumpingToBottom = false
    clearJumpTimer()
  }
  await scrollToBottom(useSmooth ? 'smooth' : 'auto')
  if (
    el &&
    !isScrolledAwayFromBottom(
      {
        scrollHeight: el.scrollHeight,
        scrollTop: el.scrollTop,
        clientHeight: el.clientHeight,
      },
      FOLLOW_BOTTOM_THRESHOLD_PX,
    )
  ) {
    isJumpingToBottom = false
    clearJumpTimer()
  }
}

const handleScroll = () => {
  const el = scrollContainerRef.value
  if (!el) return
  if (isJumpingToBottom) {
    const away = isScrolledAwayFromBottom(
      {
        scrollHeight: el.scrollHeight,
        scrollTop: el.scrollTop,
        clientHeight: el.clientHeight,
      },
      FOLLOW_BOTTOM_THRESHOLD_PX,
    )
    // 用户在平滑回底途中主动向上滚动，立刻交还控制权；否则保持跟底直至到达底部。
    if (el.scrollTop < lastObservedScrollTop - 2) {
      isJumpingToBottom = false
      clearJumpTimer()
      updateScrollState()
      return
    }
    lastObservedScrollTop = el.scrollTop
    if (!away) {
      isJumpingToBottom = false
      clearJumpTimer()
      autoFollow.value = true
      showScrollToBottom.value = false
    }
    return
  }
  updateScrollState()
}

const handleScrollEnd = () => {
  if (isJumpingToBottom) {
    finishJumpToBottom()
  }
}

const sendMessage = () => {
  const message = draft.value.trim()
  if (!message || !canSend.value) {
    return
  }
  draft.value = ''
  isJumpingToBottom = false
  clearJumpTimer()
  autoFollow.value = true
  showScrollToBottom.value = false
  emit('send', message)
}

const cancelStreaming = () => {
  if (!props.streaming) return
  emit('cancel')
}

const handleAskSubmit = (submission: AskCardSubmission) => {
  if (props.disabled || props.streaming) return
  isJumpingToBottom = false
  clearJumpTimer()
  autoFollow.value = true
  showScrollToBottom.value = false
  emit('submitAsk', submission)
}

watch(messageScrollKey, () => {
  if (autoFollow.value) {
    if (isJumpingToBottom) {
      isJumpingToBottom = false
      clearJumpTimer()
    }
    void scrollToBottom('auto')
  }
})

watch(
  () => props.threadId,
  () => {
    isJumpingToBottom = false
    clearJumpTimer()
    autoFollow.value = true
    showScrollToBottom.value = false
    void scrollToBottom('auto')
  },
)

onMounted(() => {
  void scrollToBottom('auto')
})

onBeforeUnmount(() => {
  isJumpingToBottom = false
  clearJumpTimer()
})
</script>

<template>
  <section v-loading="loading" class="conversation-panel sheet" :aria-busy="loading">
    <header class="conversation-panel__header">
      <div class="conversation-panel__heading">
        <h2>{{ t('outline.conversation.title') }}</h2>
        <span class="editor-count tabular">{{ t('workbench.messages', { n: messages.length }) }}</span>
      </div>
      <el-tag v-if="loading" type="info" effect="plain" size="small" aria-live="polite">
        {{ t('outline.conversation.loadingSession') }}
      </el-tag>
    </header>

    <div class="conversation-panel__body-wrap">
      <div
        ref="scrollContainerRef"
        class="conversation-panel__body"
        @scroll.passive="handleScroll"
        @scrollend="handleScrollEnd"
      >
        <div
          class="conversation-panel__messages"
          role="log"
          aria-live="polite"
          :aria-label="t('outline.conversation.messagesAriaLabel')"
        >
          <el-empty
            v-if="!loading && messages.length === 0"
            :description="t('outline.conversation.empty')"
          />
          <div
            v-for="message in messages"
            v-else-if="messages.length > 0"
            :key="message.id"
            class="conversation-panel__message"
            :class="`conversation-panel__message--${message.role}`"
          >
            <div class="conversation-panel__bubble">
              <b v-if="message.role === 'agent'" class="editor-author">{{
                t('workbench.assistant')
              }}</b>
              <div
                v-if="message.role === 'agent' && message.content"
                class="conversation-panel__markdown"
                v-html="renderChatMarkdown(message.content)"
              />
              <p v-else>
                {{
                  message.content ||
                  (message.cancelled
                    ? t('outline.conversation.cancelled')
                    : message.streaming
                      ? t('outline.conversation.streaming')
                      : t('outline.errors.stream'))
                }}
              </p>
              <span
                v-if="message.cancelled && message.content"
                class="conversation-panel__cancelled-note"
              >
                {{ t('outline.conversation.cancelled') }}
              </span>
              <el-icon
                v-if="message.streaming"
                class="conversation-panel__loading"
                aria-hidden="true"
              >
                <Promotion />
              </el-icon>
            </div>
          </div>
        </div>
      </div>

      <button
        v-if="showScrollToBottom"
        type="button"
        class="conversation-panel__jump-bottom"
        :aria-label="t('outline.conversation.scrollToBottom')"
        @click="jumpToBottom"
      >
        <el-icon class="conversation-panel__jump-icon" aria-hidden="true"><ArrowDown /></el-icon>
        <span>{{ t('outline.conversation.scrollToBottom') }}</span>
      </button>
    </div>

    <OutlineAskCardView
      v-if="pendingAsk && !streaming"
      :ask="pendingAsk"
      :disabled="disabled || streaming"
      @submit="handleAskSubmit"
    />

    <footer class="conversation-panel__composer">
      <el-input
        v-model="draft"
        type="textarea"
        :rows="3"
        resize="none"
        :disabled="disabled || streaming"
        :placeholder="t('outline.conversation.placeholder')"
        :aria-label="t('outline.conversation.placeholder')"
        @keydown.enter.exact.prevent="sendMessage"
      />
      <div class="conversation-panel__composer-actions">
        <span
          class="conversation-panel__hint"
          :role="streaming ? 'status' : undefined"
          :aria-live="streaming ? 'polite' : undefined"
        >
          {{
            streaming
              ? t('outline.conversation.streamingHint')
              : t('outline.conversation.readyHint')
          }}
        </span>
        <div class="conversation-panel__buttons">
          <el-button v-if="streaming" plain :icon="VideoPause" @click="cancelStreaming">
            {{ t('outline.conversation.stop') }}
          </el-button>
          <el-button
            class="ai-gradient-button"
            type="primary"
            :icon="Promotion"
            :loading="streaming"
            :disabled="!canSend"
            @click="sendMessage"
          >
            {{ t('outline.conversation.send') }}
          </el-button>
        </div>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.conversation-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.conversation-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
  padding: 14px 18px;
  border-bottom: 1px solid var(--c-border);
}

.conversation-panel__heading {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.conversation-panel__header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.conversation-panel__header :deep(.el-tag) {
  max-width: 48%;
  flex: 0 1 auto;
}

.conversation-panel__header :deep(.el-tag__content) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-panel__body-wrap {
  position: relative;
  display: flex;
  flex: 1;
  min-height: 110px;
  flex-direction: column;
}

.conversation-panel__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.conversation-panel__messages {
  min-height: 100%;
  padding: 18px;
}

.conversation-panel__message {
  display: flex;
  margin-bottom: 14px;
}

.conversation-panel__message:last-child {
  margin-bottom: 0;
}

.conversation-panel__message--user {
  justify-content: flex-end;
}

.conversation-panel__bubble {
  max-width: min(62ch, 86%);
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
  font-size: 14px;
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.conversation-panel__bubble p {
  margin: 0;
}

.conversation-panel__markdown {
  white-space: normal;
  word-break: break-word;
}

.conversation-panel__markdown :deep(p),
.conversation-panel__markdown :deep(ul),
.conversation-panel__markdown :deep(ol) {
  margin: 0 0 6px;
}

.conversation-panel__markdown :deep(p:last-child),
.conversation-panel__markdown :deep(ul:last-child),
.conversation-panel__markdown :deep(ol:last-child) {
  margin-bottom: 0;
}

.conversation-panel__markdown :deep(ul),
.conversation-panel__markdown :deep(ol) {
  padding-left: 18px;
}

.conversation-panel__markdown :deep(strong) {
  font-weight: 600;
}

.conversation-panel__message--user .conversation-panel__bubble {
  border-color: var(--c-accent);
  background: var(--c-accent);
  color: var(--c-ink-inverse);
}

.conversation-panel__cancelled-note {
  display: block;
  margin-top: 6px;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.conversation-panel__loading {
  margin-top: 8px;
  color: var(--c-accent-text);
  font-size: 14px;
}

.conversation-panel__jump-bottom {
  position: absolute;
  right: 16px;
  bottom: 12px;
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 12px;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--radius-pill);
  background: var(--c-surface);
  color: var(--c-ink-primary);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  box-shadow: var(--shadow-sheet);
  cursor: pointer;
}

.conversation-panel__jump-bottom:hover {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.conversation-panel__jump-icon {
  font-size: 14px;
}

.conversation-panel__composer {
  flex-shrink: 0;
  padding: 14px 18px 16px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface);
}

.conversation-panel__composer-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  margin-top: 10px;
}

.conversation-panel__hint {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.4;
}

.conversation-panel__buttons {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.conversation-panel__buttons :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 767.98px) {
  .conversation-panel__header {
    padding: 12px 14px;
  }

  .conversation-panel__messages,
  .conversation-panel__composer {
    padding-right: 14px;
    padding-left: 14px;
  }

  .conversation-panel__bubble {
    max-width: 92%;
  }
}
</style>
