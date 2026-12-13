<script setup lang="ts">
import { Check, Clock, Delete, EditPen, MagicStick, Plus, RefreshRight } from '@element-plus/icons-vue'
import MarkdownIt from 'markdown-it'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  CharacterExtractionProposal,
  OutlineVersion,
  ProjectCharacter,
} from '@/api/outline'
import { parseOutlineTab, type OutlinePanelTab } from '@/components/outline/outlineUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import { formatLocalDateTime } from '@/utils/datetime'

const props = withDefaults(
  defineProps<{
    outline: string
    versions: OutlineVersion[]
    characters: ProjectCharacter[]
    pendingExtraction: CharacterExtractionProposal | null
    loading: boolean
    confirming: boolean
    savingOutline: boolean
    extracting: boolean
    activatingVersionId: number | null
    activeTab?: OutlinePanelTab
    llmConfigMissing?: boolean
  }>(),
  {
    activeTab: 'outline',
    llmConfigMissing: false,
  },
)

const emit = defineEmits<{
  confirm: []
  'update:activeTab': [tab: OutlinePanelTab]
  'save-outline': [payload: { content: string; saveAsNew: boolean }]
  'activate-version': [versionId: number]
  'extract-characters': []
  'open-extraction-diff': []
  'create-character': []
  'edit-character': [character: ProjectCharacter]
  'toggle-character-status': [character: ProjectCharacter]
  'delete-character': [character: ProjectCharacter]
}>()

const { locale, t } = useI18n()

const currentTab = computed<OutlinePanelTab>({
  get: () => parseOutlineTab(props.activeTab),
  set: (value) => emit('update:activeTab', parseOutlineTab(value)),
})

const editingOutline = ref(false)
const outlineDraft = ref('')
const showArchivedCharacters = ref(false)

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
const currentVersion = computed(
  () => props.versions.find((v) => v.status === 'active') ?? props.versions[0] ?? null,
)
const isConfirmed = computed(() => Boolean(currentVersion.value?.confirmed_at))

const activeCharacters = computed(() => props.characters.filter((c) => c.status !== 'archived'))
const visibleCharacters = computed(() =>
  showArchivedCharacters.value ? props.characters : activeCharacters.value,
)
const archivedCharacterCount = computed(
  () => props.characters.filter((c) => c.status === 'archived').length,
)

watch(
  () => currentVersion.value?.version_id,
  () => {
    editingOutline.value = false
  },
)

const startEditingOutline = () => {
  outlineDraft.value = props.outline
  editingOutline.value = true
}

const cancelEditingOutline = () => {
  editingOutline.value = false
  outlineDraft.value = ''
}

const submitOutline = (saveAsNew: boolean) => {
  const trimmed = outlineDraft.value.trim()
  if (!trimmed || props.savingOutline) return
  emit('save-outline', { content: trimmed, saveAsNew })
  editingOutline.value = false
}

const formatDate = (value: string) => formatLocalDateTime(value, locale.value)
</script>

<template>
  <section v-loading="loading" class="outline-panel sheet" :aria-busy="loading">
    <header class="outline-panel__header">
      <div class="outline-panel__heading title-with-info">
        <h2>{{ t('outline.panel.title') }}</h2>
        <InfoTip :content="t('outline.panel.description')" :label="t('outline.panel.title')" />
      </div>
      <div class="outline-panel__header-actions">
        <el-button
          v-if="currentTab === 'outline' && !editingOutline"
          size="small"
          plain
          :icon="EditPen"
          @click="startEditingOutline"
        >
          {{ outline ? t('outline.panel.editOutline') : t('outline.panel.writeManually') }}
        </el-button>
        <el-button
          size="small"
          plain
          :icon="MagicStick"
          :loading="extracting"
          :disabled="!outline || extracting || llmConfigMissing"
          @click="emit('extract-characters')"
        >
          {{ t('outline.extraction.triggerButton') }}
        </el-button>
        <el-button
          size="small"
          type="success"
          :icon="Check"
          :loading="confirming"
          :disabled="!outline || isConfirmed || editingOutline"
          @click="emit('confirm')"
        >
          {{ isConfirmed ? t('outline.panel.confirmed') : t('outline.panel.confirm') }}
        </el-button>
      </div>
    </header>

    <div v-if="pendingExtraction" class="outline-panel__extraction-callout">
      <span class="outline-panel__extraction-text">
        {{
          t('outline.extraction.pendingBanner', {
            count: pendingExtraction.items.length,
          })
        }}
      </span>
      <el-button type="warning" size="small" @click="emit('open-extraction-diff')">
        {{ t('outline.extraction.reviewDiff') }}
      </el-button>
    </div>

    <div class="outline-panel__content">
      <el-tabs v-model="currentTab" class="outline-panel__tabs">
        <el-tab-pane :label="t('outline.panel.title')" name="outline">
          <div v-if="editingOutline" class="outline-panel__editor">
            <el-input
              v-model="outlineDraft"
              type="textarea"
              class="outline-panel__editor-input"
              :rows="16"
              :placeholder="t('outline.panel.editorPlaceholder')"
            />
            <div class="outline-panel__editor-actions">
              <el-button size="small" :disabled="savingOutline" @click="cancelEditingOutline">
                {{ t('projects.cancel') }}
              </el-button>
              <el-button
                v-if="currentVersion"
                size="small"
                plain
                :loading="savingOutline"
                :disabled="!outlineDraft.trim()"
                @click="submitOutline(true)"
              >
                {{ t('outline.panel.saveAsNewVersion') }}
              </el-button>
              <el-button
                size="small"
                type="primary"
                :loading="savingOutline"
                :disabled="!outlineDraft.trim()"
                @click="submitOutline(false)"
              >
                {{ t('outline.panel.saveChanges') }}
              </el-button>
            </div>
          </div>
          <div v-else class="outline-panel__tab-scroll">
            <div v-if="!outline" class="outline-panel__empty-wrap">
              <el-empty :description="t('outline.panel.empty')">
                <el-button type="primary" plain :icon="EditPen" @click="startEditingOutline">
                  {{ t('outline.panel.writeManually') }}
                </el-button>
              </el-empty>
            </div>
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
              <span v-if="activeCharacters.length > 0" class="count-pill tabular">
                {{ activeCharacters.length }}
              </span>
            </span>
          </template>

          <div class="outline-panel__char-toolbar">
            <el-button
              size="small"
              type="primary"
              plain
              :icon="Plus"
              @click="emit('create-character')"
            >
              {{ t('outline.characters.addButton') }}
            </el-button>
            <el-checkbox
              v-if="archivedCharacterCount > 0"
              v-model="showArchivedCharacters"
              size="small"
            >
              {{ t('outline.characters.showArchived', { count: archivedCharacterCount }) }}
            </el-checkbox>
          </div>

          <div class="outline-panel__tab-scroll">
            <el-empty
              v-if="visibleCharacters.length === 0"
              :description="t('outline.characters.empty')"
            />
            <div v-else class="outline-panel__character-grid">
              <article
                v-for="character in visibleCharacters"
                :key="character.id"
                class="outline-panel__character"
                :class="{ 'is-archived': character.status === 'archived' }"
              >
                <header>
                  <div class="outline-panel__character-title">
                    <strong>{{ character.name }}</strong>
                    <el-tag size="small" effect="plain" type="info">
                      {{ t(`visualSettings.visualType.${character.visual_type}`) }}
                    </el-tag>
                    <el-tag
                      v-if="character.status === 'archived'"
                      size="small"
                      effect="plain"
                      type="warning"
                    >
                      {{ t('outline.characters.archivedBadge') }}
                    </el-tag>
                  </div>
                  <div class="outline-panel__character-actions">
                    <el-button
                      size="small"
                      text
                      :icon="EditPen"
                      @click="emit('edit-character', character)"
                    >
                      {{ t('outline.characters.editButton') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      @click="emit('toggle-character-status', character)"
                    >
                      {{
                        character.status === 'archived'
                          ? t('outline.characters.restoreButton')
                          : t('outline.characters.archiveButton')
                      }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      @click="emit('delete-character', character)"
                    />
                  </div>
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
                <div class="outline-panel__version-tags">
                  <el-tag
                    :type="item.status === 'active' ? 'success' : 'info'"
                    effect="plain"
                    size="small"
                  >
                    {{ t(`outline.versionStatus.${item.status}`) }}
                  </el-tag>
                  <el-tag effect="plain" size="small" type="info">
                    {{ t(`outline.sources.${item.source === 'manual' ? 'manual' : 'ai'}`) }}
                  </el-tag>
                </div>
                <small class="tabular">
                  <el-icon class="outline-panel__version-icon" aria-hidden="true"><Clock /></el-icon>
                  <span>{{ formatDate(item.created_at) }}</span>
                </small>
                <el-button
                  v-if="item.status !== 'active'"
                  size="small"
                  plain
                  :icon="RefreshRight"
                  :loading="activatingVersionId === item.version_id"
                  @click="emit('activate-version', item.version_id)"
                >
                  {{ t('outline.panel.restoreVersion') }}
                </el-button>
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
  flex-wrap: wrap;
  gap: 10px;
  flex-shrink: 0;
  padding: 12px 16px;
  border-bottom: 1px solid var(--c-border);
}

.outline-panel__heading {
  min-width: 0;
}

.outline-panel__header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.outline-panel__header-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.outline-panel__header-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.outline-panel__extraction-callout {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--el-color-warning-light-5);
  background: var(--el-color-warning-light-9);
  font-size: 12px;
  color: var(--c-ink-primary);
}

.outline-panel__content {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  padding: 12px 16px 14px;
}

.outline-panel__tabs {
  display: flex;
  height: 100%;
  min-height: 0;
  flex-direction: column;
}

.outline-panel__tabs :deep(.el-tabs__header) {
  flex-shrink: 0;
  margin-bottom: 10px;
}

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

.outline-panel__editor {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  gap: 10px;
}

.outline-panel__editor-input {
  flex: 1;
  min-height: 0;
}

.outline-panel__editor-input :deep(textarea) {
  height: 100%;
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.6;
}

.outline-panel__editor-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.outline-panel__char-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
  flex-shrink: 0;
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
  grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr));
  align-items: start;
  gap: 12px;
}

.outline-panel__character {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.outline-panel__character.is-archived {
  opacity: 0.72;
}

.outline-panel__character header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--c-ink-primary);
}

.outline-panel__character-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.outline-panel__character-actions {
  display: flex;
  align-items: center;
  gap: 2px;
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
  grid-template-columns: 44px auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.outline-panel__version-tags {
  display: flex;
  align-items: center;
  gap: 6px;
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
</style>
