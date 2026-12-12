<script setup lang="ts">
import InfoTip from '@/components/workspace/InfoTip.vue'
import { Check, Clock } from '@element-plus/icons-vue'
import MarkdownIt from 'markdown-it'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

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

const props = defineProps<{
  outline: string
  versions: OutlineVersionItem[]
  loading: boolean
  confirming: boolean
}>()

const emit = defineEmits<{
  confirm: []
}>()

const { locale, t } = useI18n()
const activeTab = ref<'outline' | 'characters' | 'versions'>(
  (localStorage.getItem('comaic-outline-panel-tab') as 'outline' | 'characters' | 'versions') ||
    'outline',
)

watch(activeTab, (value) => localStorage.setItem('comaic-outline-panel-tab', value))

// 大纲由 LLM 生成，可能包含 Markdown；关闭 html 解析，避免把模型文本当成真实 HTML 执行。
const markdown = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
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
  <section v-loading="loading" class="outline-panel panel">
    <header class="outline-panel__header">
      <div>
        <div class="title-with-info"><h3>{{ t('outline.panel.title') }}</h3><InfoTip :content="t('outline.panel.description')" :label="t('outline.panel.title')" /></div>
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
      <el-tabs v-model="activeTab" class="outline-panel__tabs">
        <el-tab-pane :label="t('outline.panel.title')" name="outline">
          <el-empty v-if="!outline" :description="t('outline.panel.empty')" />
          <el-scrollbar v-else class="outline-panel__tab-scroll">
            <article class="outline-panel__outline markdown-body" v-html="renderedOutline" />
          </el-scrollbar>
        </el-tab-pane>

        <el-tab-pane name="characters">
          <template #label><span>{{ t('outline.characters.title') }} ({{ currentCharacters.length }})</span><InfoTip :content="t('outline.characters.description')" :label="t('outline.characters.title')" /></template>
          <el-scrollbar class="outline-panel__tab-scroll">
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
                <p><span>{{ t('outline.characters.defaults') }}</span>{{ [
                  character.default_hairstyle,
                  character.default_clothing,
                  character.default_accessories,
                  character.default_color_palette,
                ].filter(Boolean).join(' / ') || '-' }}</p>
                <p><span>{{ t('visualSettings.details.negativeConstraints') }}</span>{{ character.negative_constraints || '-' }}</p>
              </article>
            </div>
          </el-scrollbar>
        </el-tab-pane>

        <el-tab-pane :label="`${t('outline.panel.recentVersions')} (${versions.length})`" name="versions">
          <el-scrollbar class="outline-panel__tab-scroll">
            <el-empty
              v-if="versions.length === 0"
              :description="t('outline.panel.emptyVersions')"
            />
            <div v-else class="outline-panel__versions">
              <div v-for="item in versions" :key="item.version_id" class="outline-panel__version">
                <span>v{{ item.version_no }}</span>
                <el-tag :type="item.status === 'active' ? 'success' : 'info'" effect="plain">
                  {{ t(`outline.versionStatus.${item.status}`) }}
                </el-tag>
                <small><el-icon><Clock /></el-icon>{{ formatDate(item.created_at) }}</small>
              </div>
            </div>
          </el-scrollbar>
        </el-tab-pane>
      </el-tabs>
    </div>
  </section>
</template>

<style scoped>
.outline-panel {
  display: flex;
  min-width: 0;
  height: clamp(620px, calc(100vh - 272px), 1100px);
  min-height: 620px;
  flex-direction: column;
}

.outline-panel__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 22px 24px;
  border-bottom: 1px solid var(--c-border);
}

.outline-panel__header h3,
.outline-panel__header p,
.outline-panel__versions h4 {
  margin: 0;
}

.outline-panel__header h3 {
  font-size: 18px;
}

.outline-panel__header p {
  margin-top: 6px;
  color: var(--c-ink-muted);
}

.outline-panel__content {
  min-height: 0;
  flex: 1;
  padding: 24px;
}

.outline-panel__tabs {
  display: flex;
  height: 100%;
  flex-direction: column;
}

.outline-panel__tabs :deep(.el-tabs__header) {
  flex-shrink: 0;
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

.outline-panel__tab-scroll {
  height: 0;
  min-height: 0;
  flex: 1;
  padding-right: 8px;
}

.outline-panel__tab-intro {
  flex-shrink: 0;
}

.outline-panel__tab-intro p {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
}

.outline-panel__outline {
  margin: 0;
  color: var(--c-ink-secondary);
  overflow-wrap: anywhere;
}

.markdown-body {
  line-height: 1.8;
}

.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3) {
  margin: 0 0 12px;
  color: var(--c-ink-primary);
  line-height: 1.35;
}

.markdown-body :deep(h1) {
  font-size: 24px;
}

.markdown-body :deep(h2) {
  margin-top: 20px;
  font-size: 20px;
}

.markdown-body :deep(h3) {
  margin-top: 16px;
  font-size: 17px;
}

.markdown-body :deep(p),
.markdown-body :deep(ul),
.markdown-body :deep(ol),
.markdown-body :deep(blockquote) {
  margin: 0 0 12px;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 22px;
}

.markdown-body :deep(li + li) {
  margin-top: 6px;
}

.markdown-body :deep(strong) {
  color: var(--c-ink-primary);
}

.markdown-body :deep(code) {
  padding: 2px 5px;
  border-radius: 5px;
  background: #f1f5f9;
  color: #0f172a;
  font-size: 0.92em;
}

.markdown-body :deep(blockquote) {
  padding: 10px 14px;
  border-left: 3px solid #4f6bff;
  border-radius: 0 8px 8px 0;
  background: #f8fafc;
  color: var(--c-ink-muted);
}

.outline-panel__versions {
  display: grid;
  gap: 12px;
}

.outline-panel__characters {
  display: grid;
  gap: 12px;
}

.outline-panel__characters h4,
.outline-panel__characters p {
  margin: 0;
}

.outline-panel__characters > p {
  color: var(--c-ink-muted);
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
  border-radius: 8px;
  background: #f8fafc;
}

.outline-panel__character header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.outline-panel__character p {
  margin: 0;
  color: var(--c-ink-secondary);
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.outline-panel__character p > span {
  display: block;
  margin-bottom: 2px;
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.outline-panel__version {
  display: grid;
  grid-template-columns: 42px 82px 1fr;
  align-items: center;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: 8px;
}

.outline-panel__version small {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--c-ink-muted);
}

@media (max-width: 640px) {
  .outline-panel__header {
    align-items: stretch;
    flex-direction: column;
    padding: 18px;
  }

  .outline-panel__content {
    padding: 18px;
  }

  .outline-panel__character-grid {
    grid-template-columns: 1fr;
  }

  .outline-panel__version {
    grid-template-columns: 34px 72px minmax(0, 1fr);
    gap: 8px;
  }
}
</style>
