<script setup lang="ts">
import { Check, Document, RefreshLeft } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import { updateModelSystemPrompt, updateSystemPrompt, type SystemPrompt } from '@/api/settings'
import InfoTip from '@/components/workspace/InfoTip.vue'

const props = defineProps<{
  nodeId: string
  item: SystemPrompt
  title: string
  path: string[]
  configId?: number
  draft: string
  saving: boolean
}>()

const emit = defineEmits<{
  change: [value: { nodeId: string; value: string }]
  saved: [value: { nodeId: string; item: SystemPrompt }]
  busy: [value: { nodeId: string; busy: boolean }]
}>()

const { t } = useI18n()
const mode = ref<'edit' | 'default' | 'diff'>('edit')
const dirty = computed(() => props.draft !== props.item.content)
const differsFromDefault = computed(
  () => props.draft.replace(/\r\n/g, '\n') !== props.item.default_content.replace(/\r\n/g, '\n'),
)
type DiffLine = { kind: 'same' | 'add' | 'del'; text: string }
const diffLines = computed<DiffLine[]>(() => {
  const base = props.item.default_content.replace(/\r\n/g, '\n').split('\n')
  const cur = props.draft.replace(/\r\n/g, '\n').split('\n')
  const n = base.length
  const m = cur.length
  // 轻量 LCS 行级差异：保护超长文本（>400 行回退首尾切片对比），无第三方依赖。
  if (n * m > 160000) {
    const out: DiffLine[] = []
    const max = Math.max(n, m)
    for (let i = 0; i < max; i += 1) {
      if (base[i] === cur[i]) {
        if (base[i] !== undefined) out.push({ kind: 'same', text: base[i]! })
      } else {
        if (base[i] !== undefined) out.push({ kind: 'del', text: base[i]! })
        if (cur[i] !== undefined) out.push({ kind: 'add', text: cur[i]! })
      }
    }
    return out
  }
  const dp: number[][] = Array.from({ length: n + 1 }, () => Array<number>(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i]![j] =
        base[i] === cur[j]
          ? dp[i + 1]![j + 1]! + 1
          : Math.max(dp[i + 1]![j]!, dp[i]![j + 1]!)
    }
  }
  const result: DiffLine[] = []
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (base[i] === cur[j]) {
      result.push({ kind: 'same', text: base[i]! })
      i += 1
      j += 1
    } else if (dp[i + 1]![j]! >= dp[i]![j + 1]!) {
      result.push({ kind: 'del', text: base[i]! })
      i += 1
    } else {
      result.push({ kind: 'add', text: cur[j]! })
      j += 1
    }
  }
  while (i < n) {
    result.push({ kind: 'del', text: base[i]! })
    i += 1
  }
  while (j < m) {
    result.push({ kind: 'add', text: cur[j]! })
    j += 1
  }
  return result
})
const text = computed({
  get: () => props.draft,
  set: (value) => emit('change', { nodeId: props.nodeId, value }),
})
const currentCharCount = computed(() =>
  mode.value === 'edit' ? props.draft.length : props.item.default_content.length,
)

const editorHint = computed(() => {
  if (props.configId !== undefined) {
    return t('systemPrompts.emptyHint')
  }
  if (props.item.key === 'script_supervisor') {
    return t('reviewRules.promptHint')
  }
  return ''
})

const save = async (content: string | null) => {
  // 保存目标在请求前固定；切换节点后，旧响应也只更新原节点与草稿。
  const target = { nodeId: props.nodeId, key: props.item.key, configId: props.configId }
  emit('busy', { nodeId: target.nodeId, busy: true })
  try {
    const item =
      target.configId === undefined
        ? await updateSystemPrompt(target.key, content)
        : await updateModelSystemPrompt(target.configId, target.key, content)
    emit('saved', { nodeId: target.nodeId, item })
    ElMessage.success(t('systemPrompts.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('systemPrompts.saveFailed')))
  } finally {
    emit('busy', { nodeId: target.nodeId, busy: false })
  }
}
</script>

<template>
  <div class="prompt-editor">
    <header class="prompt-editor__heading">
      <div class="prompt-editor__breadcrumb">{{ path.join(' / ') }}</div>
      <div class="prompt-editor__title-row">
        <div class="title-with-info">
          <h3>{{ title }}</h3>
          <InfoTip v-if="editorHint" :content="editorHint" :label="title" />
        </div>
        <span
          class="prompt-editor__status"
          :class="{ 'prompt-editor__status--custom': item.is_overridden }"
        >
          {{ t(item.is_overridden ? 'systemPrompts.custom' : 'systemPrompts.default') }}
        </span>
        <span v-if="dirty" class="prompt-editor__unsaved">{{ t('systemPrompts.unsaved') }}</span>
      </div>
    </header>
    <div class="prompt-editor__workspace">
      <div class="prompt-editor__toolbar">
        <div class="prompt-editor__tabs" role="tablist">
          <button
            type="button"
            role="tab"
            :aria-selected="mode === 'edit'"
            :class="{ active: mode === 'edit' }"
            @click="mode = 'edit'"
          >
            {{ t('systemPrompts.edit') }}
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="mode === 'default'"
            :class="{ active: mode === 'default' }"
            @click="mode = 'default'"
          >
            {{ t('systemPrompts.viewDefault') }}
          </button>
          <button
            v-if="item.is_overridden || differsFromDefault"
            type="button"
            role="tab"
            :aria-selected="mode === 'diff'"
            :class="{ active: mode === 'diff' }"
            @click="mode = 'diff'"
          >
            {{ t('systemPrompts.diffDefault') }}
          </button>
        </div>
        <span class="prompt-editor__length tabular">
          {{ t('systemPrompts.characters', { count: currentCharCount }, currentCharCount) }}
        </span>
      </div>
      <el-input
        v-if="mode === 'edit'"
        v-model="text"
        type="textarea"
        :disabled="saving"
        :maxlength="200000"
        :aria-label="title"
        class="prompt-editor__text"
        :spellcheck="false"
      />
      <pre v-else-if="mode === 'default'" class="prompt-editor__default">{{ item.default_content || t('systemPrompts.emptyDefault') }}</pre>
      <div v-else class="prompt-editor__diff" role="region" :aria-label="t('systemPrompts.diffDefault')">
        <p v-if="!differsFromDefault" class="prompt-editor__diff-empty">
          {{ t('systemPrompts.diffUnchanged') }}
        </p>
        <div
          v-for="(line, idx) in diffLines"
          v-else
          :key="idx"
          class="prompt-editor__diff-line"
          :class="`prompt-editor__diff-line--${line.kind}`"
        >
          <span class="prompt-editor__diff-sign" aria-hidden="true">
            {{ line.kind === 'add' ? '+' : line.kind === 'del' ? '-' : ' ' }}
          </span>
          <span class="prompt-editor__diff-text">{{ line.text || ' ' }}</span>
        </div>
      </div>
    </div>
    <div class="prompt-editor__metadata">
      <el-icon aria-hidden="true"><Document /></el-icon>
      <span v-if="item.default_files.length" :title="item.default_files.join(', ')">
        {{ item.default_files.join(' · ') }}
      </span>
      <span v-else>{{ t('systemPrompts.emptyDefault') }}</span>
    </div>
    <footer class="prompt-editor__footer">
      <div class="prompt-editor__actions">
        <el-button
          text
          :icon="RefreshLeft"
          :disabled="saving || !item.is_overridden"
          @click="save(null)"
        >
          {{ t('systemPrompts.restore') }}
        </el-button>
        <el-button v-if="dirty" text :disabled="saving" @click="text = item.content">
          {{ t('systemPrompts.discard') }}
        </el-button>
        <el-button
          type="primary"
          :icon="Check"
          :loading="saving"
          :disabled="mode !== 'edit' || !dirty || (configId === undefined && !draft.trim())"
          @click="save(draft)"
        >
          {{ t('systemPrompts.save') }}
        </el-button>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.prompt-editor {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  padding: 20px 24px;
  background: var(--c-surface);
}

.prompt-editor__heading {
  margin-bottom: 16px;
}

.prompt-editor__breadcrumb {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
  margin-bottom: 6px;
}

.prompt-editor__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.prompt-editor__title-row h3 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  line-height: 1.4;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.prompt-editor__supervisor-hint {
  margin: 8px 0 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.prompt-editor__status {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
}

.prompt-editor__status--custom {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.prompt-editor__unsaved {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  font-weight: 500;
}

.prompt-editor__workspace {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--c-surface);
}

.prompt-editor__workspace:focus-within {
  border-color: var(--c-accent);
  box-shadow: 0 0 0 3px rgba(23, 109, 255, 0.14);
}

.prompt-editor__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 14px;
  min-height: 40px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.prompt-editor__tabs {
  display: flex;
  align-self: stretch;
  gap: 16px;
}

.prompt-editor__tabs button {
  position: relative;
  border: 0;
  padding: 0 2px;
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}

.prompt-editor__tabs button:hover {
  color: var(--c-ink-primary);
}

.prompt-editor__tabs button.active {
  color: var(--c-accent-text);
  font-weight: 600;
}

.prompt-editor__tabs button.active::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  background: var(--c-accent);
  border-radius: 2px;
}

.prompt-editor__length {
  color: var(--c-ink-muted);
  font-size: 12px;
  white-space: nowrap;
}

.prompt-editor__text {
  flex: 1;
  min-height: 0;
}

.prompt-editor__text :deep(textarea) {
  height: 100%;
  resize: none;
  border: none;
  box-shadow: none !important;
  padding: 16px 18px;
  background: var(--c-surface);
  color: var(--c-ink-primary);
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.7;
  border-radius: 0;
}

.prompt-editor__text :deep(textarea:focus) {
  outline: none;
}

.prompt-editor__default {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 16px 18px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  overflow: auto;
  color: var(--c-ink-secondary);
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.7;
}

.prompt-editor__diff {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 10px 0;
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.65;
}

.prompt-editor__diff-empty {
  margin: 0;
  padding: 16px 18px;
  color: var(--c-ink-muted);
}

.prompt-editor__diff-line {
  display: flex;
  gap: 10px;
  padding: 1px 16px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.prompt-editor__diff-line--same {
  color: var(--c-ink-muted);
}

.prompt-editor__diff-line--add {
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
}

.prompt-editor__diff-line--del {
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
}

.prompt-editor__diff-sign {
  flex: 0 0 12px;
  user-select: none;
  font-weight: 700;
}

.prompt-editor__diff-text {
  flex: 1;
  min-width: 0;
}

.prompt-editor__metadata {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 10px;
  min-width: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.prompt-editor__metadata span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.prompt-editor__metadata .el-icon {
  flex-shrink: 0;
  font-size: 14px;
}

.prompt-editor__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-top: 16px;
  margin-top: 14px;
  border-top: 1px solid var(--c-border);
}

.prompt-editor__footer p {
  font-size: 12px;
  line-height: 1.5;
  color: var(--c-ink-muted);
  margin: 0;
}

.prompt-editor__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
}

.prompt-editor__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 767.98px) {
  .prompt-editor {
    padding: 16px;
    min-height: 520px;
  }

  .prompt-editor__toolbar {
    padding: 0 10px;
    gap: 8px;
  }

  .prompt-editor__tabs {
    gap: 12px;
  }

  .prompt-editor__text :deep(textarea),
  .prompt-editor__default {
    padding: 14px;
  }

  .prompt-editor__actions {
    margin-left: 0;
  }
}
</style>
