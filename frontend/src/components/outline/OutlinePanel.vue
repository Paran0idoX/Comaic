<script setup lang="ts">
import { Check, Clock } from '@element-plus/icons-vue'
import MarkdownIt from 'markdown-it'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { parseOutlineTab, type OutlinePanelTab } from '@/components/outline/outlineUi'
import { formatLocalDateTime } from '@/utils/datetime'

export type OutlineCharacterItem = {
  id: number
  outline_version_id: number
  character_key: string
  name: string
  role: string
  background: string
  appearance: string
  negative_constraints: string
  default_hairstyle: string
  default_clothing: string
  default_accessories: string
  default_color_palette: string
  created_at: string
  updated_at: string
}

export type OutlineVersionItem = {
  version_id: number
  version_no: number
  outline: string
  status: string
  created_at: string
  confirmed_at: string | null
  characters: OutlineCharacterItem[]
}

const props = withDefaults(
  defineProps<{
    outline: string
    versions: OutlineVersionItem[]
    loading: boolean
    confirming: boolean
    activeTab?: OutlinePanelTab
  }>(),
  {
    activeTab: 'outline',
  },
)

const emit = defineEmits<{
  confirm: []
  'update:activeTab': [tab: OutlinePanelTab]
}>()

const { locale, t } = useI18n()

const currentTab = computed<OutlinePanelTab>({
  get: () => parseOutlineTab(props.activeTab),
  set: (value) => emit('update:activeTab', parseOutlineTab(value)),
})

// 大纲由 LLM 生成，可能包含 Markdown；关闭 html 解析，避免把模型文本当成真实 HTML 执行。
// 同步将 Markdown 标题整体降一级（h1→h2 … h5→h6），保证 TopBar 的页面主标题为文档唯一 h1。
const markdown = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
})
markdown.core.ruler.push('demote_headings', (state) => {
  for (const token of state.tokens) {
    if (token.type === 'heading_open' || token.type === 'heading_close') {
      const level = Number(token.tag.slice(1))
      if (Number.isInteger(level) && level >= 1 && level < 6) {
        token.tag = `h${level + 1}`
      }
    }
  }
})

const renderedOutline = computed(() => markdown.render(props.outline))
const currentVersion = computed(() => props.versions[0] ?? null)
const currentCharacters = computed(() => currentVersion.value?.characters ?? [])
const isConfirmed = computed(() => Boolean(currentVersion.value?.confirmed_at))

const formatDate = (value: string) => {
  return formatLocalDateTime(value, locale.value)
}
</script>

<template>
  <section v-loading="loading" class="outline-panel sheet" :aria-busy="loading">
    <header class="outline-panel__header">
      <div class="outline-panel__heading">
        <h2>{{ t('outline.panel.title') }}</h2>
        <p class="outline-panel__subtitle">{{ t('outline.panel.description') }}</p>
      </div>
      <el-button
        type="success"
        :icon="Check"
        :loading="confirming"
        :disabled="!outline || isConfirmed"
        @click="emit('confirm')"
      >
        {{ isConfirmed ? t('outline.panel.confirmed') : t('outline.panel.confirm') }}
      </el-button>
    </header>

    <div class="outline-panel__content">
      <el-tabs v-model="currentTab" class="outline-panel__tabs">
        <el-tab-pane :label="t('outline.panel.title')" name="outline">
          <div class="outline-panel__tab-scroll">
            <el-empty v-if="!outline" :description="t('outline.panel.empty')" />
            <article
              v-else
              class="outline-panel__outline markdown-body prose-measure"
              v-html="renderedOutline"
            />
          </div>
        </el-tab-pane>

        <el-tab-pane name="characters">
          <template #label>
            <span class="outline-panel__tab-label">
              <span>{{ t('outline.characters.title') }}</span>
              <span v-if="currentCharacters.length > 0" class="count-pill tabular">
                {{ currentCharacters.length }}
              </span>
            </span>
          </template>
          <div class="outline-panel__tab-scroll">
            <p class="outline-panel__pane-hint">{{ t('outline.characters.description') }}</p>
            <el-empty
              v-if="currentCharacters.length === 0"
              :description="t('outline.characters.empty')"
            />
            <div v-else class="outline-panel__character-grid">
              <article
                v-for="character in currentCharacters"
                :key="character.id"
                class="outline-panel__character"
              >
                <header>
                  <strong>{{ character.name }}</strong>
                </header>
                <p><span>{{ t('outline.characters.role') }}</span>{{ character.role || '-' }}</p>
                <p><span>{{ t('outline.characters.background') }}</span>{{ character.background || '-' }}</p>
                <p><span>{{ t('outline.characters.appearance') }}</span>{{ character.appearance || '-' }}</p>
                <p>
                  <span>{{ t('outline.characters.defaults') }}</span>
                  {{
                    [
                      character.default_hairstyle,
                      character.default_clothing,
                      character.default_accessories,
                      character.default_color_palette,
                    ]
                      .filter(Boolean)
                      .join(' / ') || '-'
                  }}
                </p>
                <p>
                  <span>{{ t('visualSettings.details.negativeConstraints') }}</span>
                  {{ character.negative_constraints || '-' }}
                </p>
              </article>
            </div>
          </div>
        </el-tab-pane>

        <el-tab-pane name="versions">
          <template #label>
            <span class="outline-panel__tab-label">
              <span>{{ t('outline.panel.recentVersions') }}</span>
              <span v-if="versions.length > 0" class="count-pill tabular">
                {{ versions.length }}
              </span>
            </span>
          </template>
          <div class="outline-panel__tab-scroll">
            <el-empty
              v-if="versions.length === 0"
              :description="t('outline.panel.emptyVersions')"
            />
            <div v-else class="outline-panel__versions">
              <div v-for="item in versions" :key="item.version_id" class="outline-panel__version">
                <span class="outline-panel__version-no tabular">v{{ item.version_no }}</span>
                <el-tag :type="item.status === 'active' ? 'success' : 'info'" effect="plain" size="small">
                  {{ t(`outline.versionStatus.${item.status}`) }}
                </el-tag>
                <small class="tabular">
                  <el-icon class="outline-panel__version-icon" aria-hidden="true"><Clock /></el-icon>
                  <span>{{ formatDate(item.created_at) }}</span>
                </small>
              </div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>
  </section>
</template>

<style scoped>
.outline-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.outline-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
  padding: 14px 18px;
  border-bottom: 1px solid var(--c-border);
}

.outline-panel__heading {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.outline-panel__header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.outline-panel__subtitle {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.outline-panel__content {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  padding: 12px 18px 16px;
}

.outline-panel__tabs {
  display: flex;
  height: 100%;
  min-height: 0;
  flex-direction: column;
}

.outline-panel__tabs :deep(.el-tabs__header) {
  flex-shrink: 0;
  margin-bottom: 12px;
}

/* 内容区必须传递剩余高度，才能让长大纲和角色列表在内部完整滚动。 */
.outline-panel__tabs :deep(.el-tabs__content) {
  display: flex;
  min-height: 0;
  flex: 1;
}

.outline-panel__tabs :deep(.el-tab-pane) {
  display: flex;
  width: 100%;
  height: 100%;
  min-height: 0;
  flex-direction: column;
}

.outline-panel__tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.outline-panel__tab-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 4px;
}

.outline-panel__pane-hint {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.outline-panel__outline {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  overflow-wrap: anywhere;
}

.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  margin: 0 0 10px;
  color: var(--c-ink-primary);
  font-weight: 600;
  line-height: 1.35;
}

.markdown-body :deep(h2) {
  font-size: 17px;
}

.markdown-body :deep(h3) {
  margin-top: 16px;
  font-size: 15px;
}

.markdown-body :deep(h4) {
  margin-top: 14px;
  font-size: 14px;
}

.markdown-body :deep(p),
.markdown-body :deep(ul),
.markdown-body :deep(ol),
.markdown-body :deep(blockquote) {
  margin: 0 0 12px;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 20px;
}

.markdown-body :deep(li + li) {
  margin-top: 5px;
}

.markdown-body :deep(strong) {
  color: var(--c-ink-primary);
}

.markdown-body :deep(code) {
  padding: 2px 5px;
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
  font-family: var(--font-mono);
  font-size: 0.9em;
}

.markdown-body :deep(blockquote) {
  padding: 10px 14px;
  border-left: 3px solid var(--c-accent);
  border-radius: 0 var(--radius-md) var(--radius-md) 0;
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
}

.outline-panel__versions {
  display: grid;
  gap: 10px;
}

.outline-panel__character-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr));
  align-items: start;
  gap: 12px;
}

.outline-panel__character {
  /* 长短不同的角色说明按内容排布，避免网格拉伸字段间距。 */
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.outline-panel__character header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--c-ink-primary);
}

.outline-panel__character p {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.outline-panel__character p > span {
  display: block;
  margin-bottom: 2px;
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 500;
}

.outline-panel__version {
  display: grid;
  grid-template-columns: 44px auto minmax(0, 1fr);
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.outline-panel__version-no {
  color: var(--c-ink-primary);
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 600;
}

.outline-panel__version small {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.outline-panel__version-icon {
  flex-shrink: 0;
  font-size: 14px;
}

@media (max-width: 767.98px) {
  .outline-panel__header {
    align-items: flex-start;
    flex-wrap: wrap;
    padding: 12px 14px;
  }

  .outline-panel__content {
    padding: 10px 14px 14px;
  }

  .outline-panel__character-grid {
    grid-template-columns: 1fr;
  }

  .outline-panel__version {
    grid-template-columns: 38px auto minmax(0, 1fr);
    gap: 8px;
  }
}
</style>
