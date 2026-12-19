<script setup lang="ts">
import {
  ArrowDown,
  ArrowUp,
  Check,
  Clock,
  Delete,
  EditPen,
  MagicStick,
  Plus,
  RefreshRight,
} from '@element-plus/icons-vue'
import MarkdownIt from 'markdown-it'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { CharacterExtractionProposal, OutlineVersion, ProjectCharacter } from '@/api/outline'
import {
  formatReferencedScriptTitles,
  getNextOutlineVersionNo,
  parseOutlineTab,
  shouldForceNewOutlineVersion,
  type OutlinePanelTab,
} from '@/components/outline/outlineUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { formatLocalDateTime } from '@/utils/datetime'

export type SaveOutlineRequestPayload = {
  content: string
  saveAsNew: boolean
  onResult?: (saved: boolean) => void
}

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
  'save-outline': [payload: SaveOutlineRequestPayload]
  'outline-dirty-change': [dirty: boolean]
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
const initialOutlineDraft = ref('')
const editingSourceVersionId = ref<number | null>(null)
const incomingVersionNotice = ref<OutlineVersion | null>(null)
const showArchivedCharacters = ref(false)
const expandedVersionIds = ref<number[]>([])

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

const renderMarkdown = (content: string) => markdown.render(content)
const renderedOutline = computed(() => renderMarkdown(props.outline))
const currentVersion = computed(
  () => props.versions.find((v) => v.status === 'active') ?? props.versions[0] ?? null,
)
const isConfirmed = computed(() => Boolean(currentVersion.value?.confirmed_at))
const referencedScripts = computed(() => currentVersion.value?.referenced_scripts ?? [])
const nextVersionNo = computed(() => getNextOutlineVersionNo(props.versions))
const hasIncomingVersionSwitch = computed(
  () =>
    editingOutline.value &&
    editingSourceVersionId.value !== null &&
    currentVersion.value !== null &&
    currentVersion.value.version_id !== editingSourceVersionId.value,
)
const forceSaveAsNew = computed(
  () => shouldForceNewOutlineVersion(currentVersion.value) || hasIncomingVersionSwitch.value,
)

const isOutlineDirty = computed(
  () => editingOutline.value && outlineDraft.value !== initialOutlineDraft.value,
)

const unsavedGuard = useUnsavedGuard({
  isDirty: isOutlineDirty,
  title: () => t('outline.panel.unsavedTitle'),
  message: () => t('outline.panel.unsavedMessage'),
  confirmLabel: () => t('outline.panel.unsavedConfirm'),
  cancelLabel: () => t('outline.panel.unsavedCancel'),
})

watch(
  isOutlineDirty,
  (dirty) => {
    emit('outline-dirty-change', dirty)
  },
  { immediate: true },
)

const activeCharacters = computed(() => props.characters.filter((c) => c.status !== 'archived'))
const visibleCharacters = computed(() =>
  showArchivedCharacters.value ? props.characters : activeCharacters.value,
)
const archivedCharacterCount = computed(
  () => props.characters.filter((c) => c.status === 'archived').length,
)

const closeOutlineEditor = () => {
  editingOutline.value = false
  outlineDraft.value = ''
  initialOutlineDraft.value = ''
  editingSourceVersionId.value = null
  incomingVersionNotice.value = null
}

// 切版本或 AI 对话产出新大纲时：若本地编辑已有未保存改动，绝不静默清空草稿，改为保留草稿并提示。
watch(
  () => currentVersion.value?.version_id,
  (nextVersionId, prevVersionId) => {
    if (nextVersionId === prevVersionId) return
    if (!editingOutline.value) {
      incomingVersionNotice.value = null
      return
    }
    if (!isOutlineDirty.value) {
      closeOutlineEditor()
      return
    }
    if (currentVersion.value) {
      incomingVersionNotice.value = currentVersion.value
    }
  },
)

const startEditingOutline = () => {
  outlineDraft.value = props.outline
  initialOutlineDraft.value = props.outline
  editingSourceVersionId.value = currentVersion.value?.version_id ?? null
  incomingVersionNotice.value = null
  editingOutline.value = true
}

const confirmDiscardOutlineEdit = async (): Promise<boolean> => {
  if (!isOutlineDirty.value) return true
  return unsavedGuard.confirmDiscard()
}

const cancelEditingOutline = async () => {
  if (props.savingOutline) return
  const confirmed = await confirmDiscardOutlineEdit()
  if (!confirmed) return
  closeOutlineEditor()
}

const dismissIncomingVersionNotice = () => {
  incomingVersionNotice.value = null
}

const discardDraftAndViewIncoming = async () => {
  const confirmed = await confirmDiscardOutlineEdit()
  if (!confirmed) return
  closeOutlineEditor()
}

const submitOutline = (saveAsNew: boolean) => {
  const trimmed = outlineDraft.value.trim()
  if (!trimmed || props.savingOutline) return
  const effectiveSaveAsNew = forceSaveAsNew.value ? true : saveAsNew
  emit('save-outline', {
    content: trimmed,
    saveAsNew: effectiveSaveAsNew,
    onResult: (saved: boolean) => {
      if (saved) {
        closeOutlineEditor()
      }
    },
  })
}

const handleActivateVersion = async (versionId: number) => {
  if (isOutlineDirty.value) {
    const confirmed = await confirmDiscardOutlineEdit()
    if (!confirmed) return
    closeOutlineEditor()
  }
  emit('activate-version', versionId)
}

const isVersionExpanded = (versionId: number): boolean =>
  expandedVersionIds.value.includes(versionId)

const toggleVersionPreview = (versionId: number) => {
  if (isVersionExpanded(versionId)) {
    expandedVersionIds.value = expandedVersionIds.value.filter((id) => id !== versionId)
  } else {
    expandedVersionIds.value = [...expandedVersionIds.value, versionId]
  }
}

const formatDate = (value: string) => formatLocalDateTime(value, locale.value)

defineExpose({
  isOutlineDirty,
  confirmDiscardOutlineEdit,
  closeOutlineEditor,
})

const appearanceFields = [
  'default_hairstyle',
  'default_clothing',
  'default_accessories',
  'default_color_palette',
] as const
const diffOpen = ref(false),
  diffId = ref<number | null>(null),
  onlyChanges = ref(false)
const others = computed(() =>
  props.versions.filter((x) => x.version_id !== currentVersion.value?.version_id),
)
const diffBase = computed(
  () => others.value.find((x) => x.version_id === diffId.value) || others.value[0],
)
const parts = computed(() => {
  const a = (diffBase.value?.outline || '').split(/\n\s*\n/),
    b = props.outline.split(/\n\s*\n/)
  const rows = [],
    n = a.length,
    m = b.length
  if (n * m > 500000) return [{ a: a.join('\n\n'), b: b.join('\n\n'), changed: true }]
  const lcs = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1))
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      lcs[i]![j] =
        a[i] === b[j] ? lcs[i + 1]![j + 1]! + 1 : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!)
  let i = 0,
    j = 0
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) {
      rows.push({ a: a[i++], b: b[j++], changed: false })
      continue
    }
    const left: string[] = [],
      right: string[] = []
    while ((i < n || j < m) && !(i < n && j < m && a[i] === b[j])) {
      if (j === m || (i < n && lcs[i + 1]![j]! >= lcs[i]![j + 1]!)) left.push(a[i++]!)
      else right.push(b[j++]!)
    }
    rows.push({ a: left.join('\n\n'), b: right.join('\n\n'), changed: true })
  }
  return rows
})
function compareWith(x: OutlineVersion | null) {
  diffId.value = x?.version_id ?? others.value[0]?.version_id ?? null
  onlyChanges.value = true
  diffOpen.value = true
}

const filledAppearanceFields = (character: ProjectCharacter) =>
  appearanceFields.filter((field) => Boolean(character[field]?.trim()))
</script>

<template>
  <section v-loading="loading" class="outline-panel sheet" :aria-busy="loading">
    <header class="outline-panel__header">
      <div class="outline-panel__header-tabs">
        <div class="outline-panel__tablist" role="tablist" :aria-label="t('outline.panel.title')">
          <button
            id="outline-tab-outline"
            type="button"
            role="tab"
            class="outline-panel__tab-btn"
            :class="{ 'is-active': currentTab === 'outline' }"
            :aria-selected="currentTab === 'outline'"
            aria-controls="outline-tabpanel-outline"
            @click="currentTab = 'outline'"
          >
            <span>{{ t('workbench.fullText') }}</span>
          </button>
          <button
            id="outline-tab-characters"
            type="button"
            role="tab"
            class="outline-panel__tab-btn"
            :class="{ 'is-active': currentTab === 'characters' }"
            :aria-selected="currentTab === 'characters'"
            aria-controls="outline-tabpanel-characters"
            @click="currentTab = 'characters'"
          >
            <span>{{ t('workbench.characters') }}</span>
            <span v-if="activeCharacters.length > 0" class="count-pill tabular">
              {{ activeCharacters.length }}
            </span>
          </button>
          <button
            id="outline-tab-versions"
            type="button"
            role="tab"
            class="outline-panel__tab-btn"
            :class="{ 'is-active': currentTab === 'versions' }"
            :aria-selected="currentTab === 'versions'"
            aria-controls="outline-tabpanel-versions"
            @click="currentTab = 'versions'"
          >
            <span>{{ t('outline.panel.recentVersions') }}</span>
            <span v-if="versions.length > 0" class="count-pill tabular">
              {{ versions.length }}
            </span>
          </button>
        </div>
        <InfoTip :content="t('outline.panel.description')" :label="t('outline.panel.title')" />
        <el-tag v-if="isOutlineDirty" type="warning" effect="plain" size="small">
          {{ t('outline.panel.unsavedBadge') }}
        </el-tag>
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
          v-if="currentTab === 'characters'"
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
          v-if="!isConfirmed && currentTab === 'outline'"
          :loading="confirming"
          :disabled="!outline || isConfirmed || editingOutline"
          @click="emit('confirm')"
        >
          {{ isConfirmed ? t('outline.panel.confirmed') : t('outline.panel.confirm') }}
        </el-button>
      </div>
    </header>

    <div
      v-if="pendingExtraction"
      class="outline-panel__extraction-callout"
      role="status"
      aria-live="polite"
    >
      <span class="outline-panel__extraction-text tabular">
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

    <el-dialog
      v-model="diffOpen"
      :title="t('workbench.versionComparison')"
      width="min(980px,94vw)"
      top="7vh"
      append-to-body
    >
      <div class="editor-row editor-difftools">
        <el-select
          v-model="diffId"
          size="small"
          class="outline-panel__diff-select"
          :aria-label="t('workbench.baseline')"
        >
          <el-option
            v-for="i in others"
            :key="i.version_id"
            :value="i.version_id"
            :label="`v${i.version_no} · ${i.source === 'ai' ? 'AI' : t('workbench.manual')}`"
          />
        </el-select>
        <span>{{ t('workbench.compareCurrent') }}{{ currentVersion?.version_no }}</span>
        <el-checkbox v-model="onlyChanges">{{ t('workbench.changesOnly') }}</el-checkbox
        ><span class="editor-count">{{
          t('workbench.changes', { n: parts.filter((x) => x.changed).length })
        }}</span>
      </div>
      <div class="editor-diff">
        <b>{{ t('workbench.baselineText') }}{{ diffBase?.version_no }}</b
        ><b>{{ t('workbench.currentText') }}{{ currentVersion?.version_no }}</b>
        <template v-for="(line, i) in parts" :key="i"
          ><template v-if="!onlyChanges || line.changed"
            ><div :class="{ 'diff-removed': line.changed }">{{ line.a }}</div>
            <div :class="{ 'diff-added': line.changed }">{{ line.b }}</div></template
          ></template
        >
      </div>
      <p v-if="onlyChanges && !parts.some((x) => x.changed)">{{ t('workbench.same') }}</p>
    </el-dialog>
    <div class="outline-panel__content">
      <div
        v-show="currentTab === 'outline'"
        id="outline-tabpanel-outline"
        role="tabpanel"
        aria-labelledby="outline-tab-outline"
        class="outline-panel__pane"
      >
        <div v-if="editingOutline" class="outline-panel__editor">
          <div
            v-if="incomingVersionNotice"
            class="outline-panel__editor-notice outline-panel__editor-notice--warning"
            role="status"
            aria-live="polite"
          >
            <span>
              {{
                t('outline.panel.incomingVersionNotice', {
                  version: incomingVersionNotice.version_no,
                })
              }}
            </span>
            <div class="outline-panel__editor-notice-actions">
              <el-button size="small" text @click="dismissIncomingVersionNotice">
                {{ t('outline.panel.keepEditingDraft') }}
              </el-button>
              <el-button size="small" plain type="warning" @click="discardDraftAndViewIncoming">
                {{
                  t('outline.panel.switchToIncomingVersion', {
                    version: incomingVersionNotice.version_no,
                  })
                }}
              </el-button>
            </div>
          </div>

          <div
            v-if="shouldForceNewOutlineVersion(currentVersion)"
            class="outline-panel__editor-notice outline-panel__editor-notice--info"
            role="status"
          >
            <span>
              {{
                referencedScripts.length > 0
                  ? t('outline.panel.referencedVersionNotice', {
                      scripts: formatReferencedScriptTitles(referencedScripts, t),
                      nextVersion: nextVersionNo,
                    })
                  : t('outline.panel.confirmedVersionNotice', {
                      nextVersion: nextVersionNo,
                    })
              }}
            </span>
          </div>

          <el-input
            v-model="outlineDraft"
            type="textarea"
            class="outline-panel__editor-input"
            :rows="16"
            :placeholder="t('outline.panel.editorPlaceholder')"
            :aria-label="t('outline.panel.editorAriaLabel')"
          />
          <div class="outline-panel__editor-actions">
            <el-button size="small" :disabled="savingOutline" @click="cancelEditingOutline">
              {{ t('projects.cancel') }}
            </el-button>
            <template v-if="forceSaveAsNew">
              <el-button
                size="small"
                type="primary"
                :loading="savingOutline"
                :disabled="!outlineDraft.trim()"
                @click="submitOutline(true)"
              >
                {{ t('outline.panel.saveAsNewVersionWithNo', { version: nextVersionNo }) }}
              </el-button>
            </template>
            <template v-else>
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
            </template>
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
      </div>

      <div
        v-if="currentTab === 'characters'"
        id="outline-tabpanel-characters"
        role="tabpanel"
        aria-labelledby="outline-tab-characters"
        class="outline-panel__pane"
      >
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
            :description="
              archivedCharacterCount > 0 && !showArchivedCharacters
                ? t('outline.characters.onlyArchivedEmpty')
                : t('outline.characters.empty')
            "
          >
            <div class="outline-panel__empty-actions">
              <el-button
                v-if="archivedCharacterCount > 0 && !showArchivedCharacters"
                size="small"
                plain
                @click="showArchivedCharacters = true"
              >
                {{ t('outline.characters.showArchived', { count: archivedCharacterCount }) }}
              </el-button>
              <el-button
                v-if="outline"
                size="small"
                type="primary"
                plain
                :icon="MagicStick"
                :loading="extracting"
                :disabled="extracting || llmConfigMissing"
                @click="emit('extract-characters')"
              >
                {{ t('outline.extraction.triggerButton') }}
              </el-button>
              <el-button
                size="small"
                :type="outline ? undefined : 'primary'"
                plain
                :icon="Plus"
                @click="emit('create-character')"
              >
                {{ t('outline.characters.addButton') }}
              </el-button>
            </div>
          </el-empty>
          <div v-else class="outline-panel__character-grid">
            <article
              v-for="character in visibleCharacters"
              :key="character.id"
              class="outline-panel__character"
              :data-character="character.id"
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
                  <el-button size="small" text @click="emit('toggle-character-status', character)">
                    {{
                      character.status === 'archived'
                        ? t('outline.characters.restoreButton')
                        : t('outline.characters.archiveButton')
                    }}
                  </el-button>
                  <el-tooltip :content="t('outline.characters.deleteButton')" placement="top">
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      :aria-label="
                        t('outline.characters.deleteCharacterAria', { name: character.name })
                      "
                      @click="emit('delete-character', character)"
                    />
                  </el-tooltip>
                </div>
              </header>
              <p>
                <span>{{ t('outline.characters.role') }}</span
                >{{ character.role || '—' }}
              </p>
              <p>
                <span>{{ t('outline.characters.background') }}</span
                >{{ character.background || '—' }}
              </p>
              <p>
                <span>{{ t('outline.characters.appearance') }}</span
                >{{ character.appearance || '—' }}
              </p>
              <div v-if="filledAppearanceFields(character).length > 0" class="editor-fields">
                <p v-for="f in filledAppearanceFields(character)" :key="f">
                  <span>{{ t('workbench.' + f) }}</span
                  >{{ character[f] }}
                </p>
              </div>
            </article>
          </div>
        </div>
      </div>

      <div
        v-else-if="currentTab === 'versions'"
        id="outline-tabpanel-versions"
        role="tabpanel"
        aria-labelledby="outline-tab-versions"
        class="outline-panel__pane"
      >
        <div class="outline-panel__tab-scroll">
          <el-empty v-if="versions.length === 0" :description="t('outline.panel.emptyVersions')" />
          <div v-else class="outline-panel__versions">
            <div
              v-for="item in versions"
              :key="item.version_id"
              class="outline-panel__version-card"
            >
              <div class="outline-panel__version">
                <span class="outline-panel__version-no tabular">v{{ item.version_no }}</span>
                <div class="outline-panel__version-tags">
                  <el-tag
                    :type="item.status === 'active' ? 'success' : 'info'"
                    effect="plain"
                    size="small"
                  >
                    {{ t(`outline.versionStatus.${item.status}`) }}
                  </el-tag>
                  <el-tag v-if="item.confirmed_at" type="success" effect="plain" size="small">
                    {{ t('outline.panel.confirmed') }}
                  </el-tag>
                  <el-tag effect="plain" size="small" type="info">
                    {{ t(`outline.sources.${item.source === 'manual' ? 'manual' : 'ai'}`) }}
                  </el-tag>
                  <el-tag
                    v-if="(item.referenced_scripts?.length ?? 0) > 0"
                    effect="plain"
                    size="small"
                    type="warning"
                    class="tabular"
                  >
                    {{
                      t('outline.panel.referencedCount', {
                        count: item.referenced_scripts?.length ?? 0,
                      })
                    }}
                  </el-tag>
                </div>
                <small class="tabular">
                  <el-icon class="outline-panel__version-icon" aria-hidden="true">
                    <Clock />
                  </el-icon>
                  <span>{{ formatDate(item.created_at) }}</span>
                </small>
                <div class="outline-panel__version-actions">
                  <el-button
                    size="small"
                    v-if="item.version_id !== currentVersion?.version_id"
                    @click="compareWith(item)"
                    >{{ t('workbench.compareDraft') }}</el-button
                  >
                  <el-button
                    size="small"
                    text
                    :aria-expanded="isVersionExpanded(item.version_id)"
                    :aria-controls="`outline-version-preview-${item.version_id}`"
                    @click="toggleVersionPreview(item.version_id)"
                  >
                    <span>
                      {{
                        isVersionExpanded(item.version_id)
                          ? t('outline.panel.collapsePreview')
                          : t('outline.panel.previewVersion')
                      }}
                    </span>
                    <el-icon class="outline-panel__version-toggle-icon" aria-hidden="true">
                      <ArrowUp v-if="isVersionExpanded(item.version_id)" />
                      <ArrowDown v-else />
                    </el-icon>
                  </el-button>
                  <el-button
                    v-if="item.status !== 'active'"
                    size="small"
                    plain
                    :icon="RefreshRight"
                    :loading="activatingVersionId === item.version_id"
                    @click="handleActivateVersion(item.version_id)"
                  >
                    {{ t('outline.panel.restoreVersion') }}
                  </el-button>
                </div>
              </div>
              <div
                v-if="isVersionExpanded(item.version_id)"
                :id="`outline-version-preview-${item.version_id}`"
                class="outline-panel__version-preview"
              >
                <article
                  class="outline-panel__outline markdown-body prose-measure"
                  v-html="renderMarkdown(item.outline)"
                />
              </div>
            </div>
          </div>
        </div>
      </div>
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
  gap: 8px 12px;
  flex-shrink: 0;
  padding: 8px 16px;
  border-bottom: 1px solid var(--c-border);
}

.outline-panel__header-tabs {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.outline-panel__tablist {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.outline-panel__tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 28px;
  padding: 4px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    color 140ms ease;
}

.outline-panel__tab-btn:hover {
  color: var(--c-ink-primary);
}

.outline-panel__tab-btn.is-active {
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.outline-panel__pane {
  display: flex;
  width: 100%;
  height: 100%;
  min-height: 0;
  flex: 1;
  flex-direction: column;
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
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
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

.outline-panel__editor-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  line-height: 1.5;
  color: var(--c-ink-primary);
}

.outline-panel__editor-notice--info {
  border: 1px solid var(--c-accent-border);
  background: var(--c-accent-soft);
}

.outline-panel__editor-notice--warning {
  border: 1px solid var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
}

.outline-panel__editor-notice-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-left: auto;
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
  flex-wrap: wrap;
  gap: 8px;
}

.outline-panel__editor-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.outline-panel__char-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
  flex-shrink: 0;
}

.outline-panel__empty-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
}

.outline-panel__empty-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.outline-panel__diff-select {
  width: 176px;
}

.outline-panel__outline {
  margin: 0 auto;
  max-width: 68ch;
  color: var(--c-ink-primary);
  font-family: var(--font-sans);
  font-size: 15px;
  line-height: 1.85;
  overflow-wrap: anywhere;
}

.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  margin: 0 0 12px;
  color: var(--c-ink-primary);
  font-weight: 600;
  line-height: 1.35;
}

.markdown-body :deep(h2) {
  margin-top: 4px;
  font-size: 20px;
}

.markdown-body :deep(h3) {
  margin-top: 22px;
  font-size: 16px;
}

.markdown-body :deep(h4) {
  margin-top: 16px;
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
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 8px;
  padding: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

@container (max-width: 390px) {
  .outline-panel__character :deep(.editor-fields) {
    grid-template-columns: 1fr;
  }
}

/* 归档卡片改用浅底+虚线边框区分，禁止降低 opacity 损害文字对比度。 */
.outline-panel__character.is-archived {
  border-style: dashed;
  border-color: var(--c-border-strong);
  background: var(--c-surface-subtle);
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
  min-width: 0;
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

.outline-panel__version-card {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  overflow: hidden;
}

.outline-panel__version {
  display: grid;
  grid-template-columns: 44px auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
}

.outline-panel__version-tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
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

.outline-panel__version-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.outline-panel__version-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.outline-panel__version-toggle-icon {
  margin-left: 4px;
  font-size: 13px;
}

.outline-panel__version-preview {
  padding: 12px 14px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
  max-height: 360px;
  overflow-y: auto;
  overscroll-behavior: contain;
}

@media (max-width: 767.98px) {
  .outline-panel__version {
    grid-template-columns: auto minmax(0, 1fr);
    gap: 8px;
  }

  .outline-panel__version small {
    grid-column: 1 / -1;
  }

  .outline-panel__version-actions {
    grid-column: 1 / -1;
    justify-content: flex-end;
  }
}
</style>
