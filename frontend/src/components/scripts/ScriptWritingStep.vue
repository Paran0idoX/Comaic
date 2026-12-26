<script setup lang="ts">
import {
  Check,
  CircleCheck,
  EditPen,
  MagicStick,
  Refresh,
  WarningFilled,
} from '@element-plus/icons-vue'
import { ElMessageBox } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ComicScript, ScriptPage, ScriptSection } from '@/api/scripts'
import type { AIOutputLanguageOverride } from '@/api/settings'
import {
  countScriptPagesByFilter,
  matchesScriptPageStatusFilter,
  type ScriptPageStatusFilter,
} from '@/components/scripts/scriptUi'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'

const props = withDefaults(
  defineProps<{
    script: ComicScript
    sections: ScriptSection[]
    pages: ScriptPage[]
    writingActive: boolean
    llmConfigMissing: boolean
    outputLanguage: AIOutputLanguageOverride
    inheritedLanguage?: 'zh' | 'en' | null
    approvingPageId?: number | null
    statusFilter?: ScriptPageStatusFilter
    sectionFilter?: number | null
    searchQuery?: string
  }>(),
  {
    inheritedLanguage: null,
    approvingPageId: null,
    statusFilter: undefined,
    sectionFilter: undefined,
    searchQuery: undefined,
  },
)

const emit = defineEmits<{
  'update:outputLanguage': [value: AIOutputLanguageOverride]
  'update:statusFilter': [value: ScriptPageStatusFilter]
  'update:sectionFilter': [value: number | null]
  'update:searchQuery': [value: string]
  'go-plan': []
  'write-all': [overwritePassed: boolean]
  'write-outdated': []
  'write-sections': [sectionIds: number[], overwritePassed: boolean]
  'write-page': [pageNo: number]
  'review-pages': [pageNos?: number[]]
  'approve-manual': [page: ScriptPage]
  'edit-page': [page: ScriptPage]
}>()

const i18n = useI18n()
const { t } = i18n
const currentLocale = computed(() => i18n.locale?.value ?? 'zh')

const localOutputLanguage = computed<AIOutputLanguageOverride>({
  get: () => props.outputLanguage,
  set: (value) => emit('update:outputLanguage', value),
})

const internalStatusFilter = ref<ScriptPageStatusFilter>('all')
const internalSectionFilter = ref<number | null>(null)
const internalSearchQuery = ref('')

const statusFilter = computed<ScriptPageStatusFilter>({
  get: () => props.statusFilter ?? internalStatusFilter.value,
  set: (value) => {
    internalStatusFilter.value = value
    emit('update:statusFilter', value)
  },
})

const sectionFilter = computed<number | null>({
  get: () =>
    props.sectionFilter !== undefined ? props.sectionFilter : internalSectionFilter.value,
  set: (value) => {
    const normalized = typeof value === 'number' ? value : null
    internalSectionFilter.value = normalized
    emit('update:sectionFilter', normalized)
  },
})

const searchQuery = computed<string>({
  get: () => (props.searchQuery !== undefined ? props.searchQuery : internalSearchQuery.value),
  set: (value) => {
    internalSearchQuery.value = value
    emit('update:searchQuery', value)
  },
})

const isPlanConfirmed = computed(() => props.script.plan_status === 'confirmed')
const selectedSectionIds = ref<number[]>([])
const writeScopeDialogVisible = ref(false)
const writeScopeMode = ref<'unwritten' | 'sections' | 'outdated'>('unwritten')

const listSeparator = computed(() =>
  String(currentLocale.value).toLowerCase().startsWith('zh') ? '、' : ', ',
)

const sectionById = computed(() => new Map(props.sections.map((sec) => [sec.id, sec])))
const sectionByNo = computed(() => new Map(props.sections.map((sec) => [sec.section_no, sec])))

const formatSectionLabel = (sec: ScriptSection, includeRange = false): string => {
  const head = t('workbench.section', { n: sec.section_no })
  const title = sec.title?.trim()
  const base = title ? `${head} · ${title}` : head
  return includeRange ? `${base} (P${sec.page_start}–P${sec.page_end})` : base
}

const pageSectionLabel = (page: ScriptPage): string => {
  const sec =
    (page.section_id ? sectionById.value.get(page.section_id) : undefined) ??
    (page.section_no ? sectionByNo.value.get(page.section_no) : undefined)
  if (sec) return formatSectionLabel(sec, false)
  return page.section_no ? t('workbench.section', { n: page.section_no }) : ''
}

const openWriteScopeDialog = () => {
  writeScopeMode.value =
    unpassedTotalCount.value > 0
      ? 'unwritten'
      : outdatedCount.value > 0
        ? 'outdated'
        : 'sections'
  writeScopeDialogVisible.value = true
}

const canConfirmWriteScope = computed(() => {
  if (props.writingActive || props.llmConfigMissing) return false
  if (writeScopeMode.value === 'sections') return selectedSectionIds.value.length > 0
  if (writeScopeMode.value === 'outdated') return outdatedCount.value > 0
  return true
})

const submitWriteScope = () => {
  if (!canConfirmWriteScope.value) return
  writeScopeDialogVisible.value = false
  if (writeScopeMode.value === 'sections') {
    emit('write-sections', [...selectedSectionIds.value], false)
    return
  }
  if (writeScopeMode.value === 'outdated') {
    emit('write-outdated')
    return
  }
  emit('write-all', false)
}

const folioToneForPage = (
  page: ScriptPage,
): 'default' | 'success' | 'warning' | 'danger' => {
  if (page.script_review_status === 'passed') return 'success'
  if (page.script_review_status === 'failed') return 'danger'
  if (page.plan_outdated || page.script_review_status === 'reviewing') return 'warning'
  return 'default'
}

const STATUS_FILTER_KEYS: readonly ScriptPageStatusFilter[] = [
  'all',
  'unwritten',
  'pending',
  'passed',
  'failed',
  'manual',
  'outdated',
]

// 零计数的次要状态筛选胶囊自动隐藏（激活态除外），避免全排空按钮造成视觉噪声。
const visibleStatusFilterKeys = computed(() =>
  STATUS_FILTER_KEYS.filter(
    (key) => key === 'all' || statusFilter.value === key || filterCounts.value[key] > 0,
  ),
)

const writtenPageCount = computed(
  () => props.pages.filter((page) => Boolean(page.visual_description?.trim())).length,
)

const unpassedTotalCount = computed(
  () => props.pages.filter((page) => page.script_review_status !== 'passed').length,
)

const writePrimaryLabel = computed(() => {
  if (writtenPageCount.value === 0) {
    return t('scripts.write.writeStart')
  }
  if (unpassedTotalCount.value > 0) {
    return t('scripts.write.writeRemaining', { count: unpassedTotalCount.value })
  }
  return t('scripts.write.writeUnpassed')
})

const pagesInSelectedSection = computed(() => {
  if (sectionFilter.value === null) return props.pages
  return props.pages.filter((page) => page.section_id === sectionFilter.value)
})

const filterCounts = computed(() => countScriptPagesByFilter(pagesInSelectedSection.value))

const filteredPages = computed(() => {
  const kw = searchQuery.value.trim().toLowerCase()
  return pagesInSelectedSection.value.filter((page) => {
    if (!matchesScriptPageStatusFilter(page, statusFilter.value)) return false
    if (kw) {
      if (/^p?\d+$/.test(kw)) return page.page_no === Number(kw.replace(/^p/, ''))
      const hay = [
        `p${page.page_no}`,
        page.plan_beat,
        page.visual_description,
        page.composition,
        page.temporary_state,
        page.scene_name,
        page.planned_scene_name,
        page.dialogue,
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
})

const PAGE_SIZE_OPTIONS = [5, 10, 20, 50, 100] as const
const pageSize = ref<number>(5)
const currentPage = ref<number>(1)

const totalFilteredPages = computed(() => filteredPages.value.length)
const totalPageCount = computed(() =>
  Math.max(1, Math.ceil(totalFilteredPages.value / pageSize.value)),
)

watch([() => props.script.id, statusFilter, sectionFilter, searchQuery, pageSize], () => {
  currentPage.value = 1
})

watch(totalPageCount, (maxPage) => {
  if (currentPage.value > maxPage) {
    currentPage.value = maxPage
  }
})

// 长篇剧本（如 150 页）按页切片渲染，避免同时挂载上百个卡片与 Dropdown Popper 导致流式更新卡顿。
const paginatedPages = computed(() => {
  const list = filteredPages.value
  if (list.length <= pageSize.value) return list
  const safePage = Math.min(currentPage.value, totalPageCount.value)
  const start = (safePage - 1) * pageSize.value
  return list.slice(start, start + pageSize.value)
})

const reviewTagType = (status: string): 'success' | 'danger' | 'warning' | 'info' => {
  if (status === 'passed') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'reviewing') return 'warning'
  return 'info'
}

const unpassedWrittenPages = computed(() =>
  props.pages.filter((p) => Boolean(p.visual_description) && p.script_review_status !== 'passed'),
)

const outdatedCount = computed(() => props.pages.filter((p) => p.plan_outdated).length)

const isManualProtected = (page: ScriptPage): boolean =>
  page.script_source === 'manual' && Boolean(page.visual_description)

const canApproveManual = (page: ScriptPage): boolean =>
  page.script_source === 'manual' &&
  Boolean(page.visual_description) &&
  page.script_review_status === 'unreviewed'

const failedInlineSummary = (page: ScriptPage): string | null => {
  if (page.script_review_status !== 'failed') return null
  const annotations = page.script_review_annotations ?? []
  if (annotations.length > 0) {
    const first = annotations[0]!
    const ruleLabel = first.rule_name || first.rule_id
    const head = t(
      'scripts.annotations.cardSummary',
      { count: annotations.length, rule: ruleLabel },
      annotations.length,
    )
    return first.reason ? `${head}${t('reviewRules.labelSeparator')}${first.reason}` : head
  }
  return page.script_review_error?.trim() || null
}

const handleWriteSinglePage = async (page: ScriptPage) => {
  if (props.writingActive || props.llmConfigMissing || isManualProtected(page)) return
  if (page.script_review_status === 'passed') {
    try {
      await ElMessageBox.confirm(
        t('scripts.write.overwritePassedConfirm', { pageNo: page.page_no }),
        t('scripts.write.overwritePassedTitle'),
        {
          type: 'warning',
          confirmButtonText: t('scripts.write.rewritePage'),
          cancelButtonText: t('projects.cancel'),
        },
      )
    } catch {
      return
    }
  }
  emit('write-page', page.page_no)
}

const pageMetaSummary = (page: ScriptPage): string[] => {
  const items: string[] = []
  const cast = page.character_bindings.map((c) => c.name).filter(Boolean)
  if (cast.length > 0) {
    items.push(`${t('workbench.cast')} ${cast.join(listSeparator.value)}`)
  }
  const conditions = Object.values(page.scene_conditions || {})
    .map((v) => v?.trim())
    .filter(Boolean)
  if (conditions.length > 0) {
    items.push(conditions.join(' · '))
  }
  return items
}

defineExpose({
  statusFilter,
  sectionFilter,
  searchQuery,
  filterCounts,
  filteredPages,
  paginatedPages,
  currentPage,
  pageSize,
  outdatedCount,
  isManualProtected,
  canApproveManual,
  failedInlineSummary,
  handleWriteSinglePage,
  writeScopeDialogVisible,
  writeScopeMode,
  selectedSectionIds,
  openWriteScopeDialog,
  submitWriteScope,
})
</script>

<template>
  <div class="write-step">
    <!-- 未确认规划时门禁引导 -->
    <div v-if="!isPlanConfirmed" class="write-step__locked sheet">
      <el-empty :description="t('scripts.write.lockedDescription')">
        <el-button type="primary" @click="emit('go-plan')">
          {{ t('scripts.write.backToPlan') }}
        </el-button>
      </el-empty>
    </div>

    <template v-else>
      <!-- Step 2 顶部动作栏：全部高频操作直接外置，点击继续写作后选择写作范围 -->
      <div class="write-step__toolbar sheet">
        <div class="write-step__toolbar-left">
          <el-button
            size="small"
            class="ai-gradient-button"
            type="primary"
            :icon="MagicStick"
            :loading="writingActive"
            :disabled="writingActive || llmConfigMissing"
            @click="openWriteScopeDialog"
          >
            {{ writePrimaryLabel }}
          </el-button>
          <OutputLanguageSelect
            v-model="localOutputLanguage"
            :inherited-language="inheritedLanguage"
            variant="compact"
            :disabled="writingActive || llmConfigMissing"
          />
          <el-button
            size="small"
            plain
            :icon="Check"
            :disabled="writingActive || llmConfigMissing || unpassedWrittenPages.length === 0"
            @click="emit('review-pages')"
          >
            {{ t('scripts.actions.reviewPending', { count: unpassedWrittenPages.length }) }}
          </el-button>
        </div>

        <div class="write-step__filter-controls">
          <el-select
            v-model="statusFilter"
            size="small"
            class="write-step__status-filter"
            :aria-label="t('workbench.reviewFilter')"
          >
            <el-option
              v-for="k in visibleStatusFilterKeys"
              :key="k"
              :value="k"
              :label="`${t('scripts.filters.' + k)} (${filterCounts[k]})`"
            />
          </el-select>
          <el-select
            v-model="sectionFilter"
            clearable
            size="small"
            class="write-step__section-filter"
            :aria-label="t('scripts.filters.allSections')"
            :placeholder="t('scripts.filters.allSections')"
          >
            <el-option
              v-for="sec in sections"
              :key="sec.id"
              :value="sec.id"
              :label="formatSectionLabel(sec, true)"
            />
          </el-select>
          <el-input
            v-model="searchQuery"
            clearable
            size="small"
            class="write-step__search"
            :aria-label="t('scripts.filters.search')"
            :placeholder="t('scripts.filters.searchPlaceholder')"
          />
        </div>
      </div>

      <el-dialog
        v-model="writeScopeDialogVisible"
        append-to-body
        :title="t('scripts.write.scopeDialogTitle')"
        width="min(520px, 94vw)"
      >
        <div class="write-scope-dialog">
          <label
            class="write-scope-option"
            :class="{ 'is-selected': writeScopeMode === 'unwritten' }"
          >
            <input
              v-model="writeScopeMode"
              type="radio"
              name="script-write-scope"
              value="unwritten"
            />
            <div class="write-scope-option__copy">
              <strong>{{ t('scripts.write.scopeAllUnwritten', { count: unpassedTotalCount }) }}</strong>
              <span>{{ t('scripts.write.writeUnpassedTooltip') }}</span>
            </div>
          </label>

          <label
            class="write-scope-option"
            :class="{ 'is-selected': writeScopeMode === 'sections' }"
          >
            <input
              v-model="writeScopeMode"
              type="radio"
              name="script-write-scope"
              value="sections"
            />
            <div class="write-scope-option__copy">
              <strong>{{ t('scripts.write.scopeBySections') }}</strong>
              <span>{{ t('scripts.write.scopeBySectionsHint') }}</span>
            </div>
          </label>

          <div v-if="writeScopeMode === 'sections'" class="write-scope-sections">
            <el-select
              v-model="selectedSectionIds"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              class="write-scope-sections__select"
              :aria-label="t('scripts.write.selectSectionsPlaceholder')"
              :placeholder="t('scripts.write.selectSectionsPlaceholder')"
            >
              <el-option
                v-for="sec in sections"
                :key="sec.id"
                :value="sec.id"
                :label="formatSectionLabel(sec, true)"
              />
            </el-select>
          </div>

          <label
            v-if="outdatedCount > 0"
            class="write-scope-option"
            :class="{ 'is-selected': writeScopeMode === 'outdated' }"
          >
            <input
              v-model="writeScopeMode"
              type="radio"
              name="script-write-scope"
              value="outdated"
            />
            <div class="write-scope-option__copy">
              <strong>{{ t('scripts.write.rewriteOutdated', { count: outdatedCount }) }}</strong>
              <span>{{ t('scripts.write.scopeOutdatedHint') }}</span>
            </div>
          </label>
        </div>

        <template #footer>
          <el-button @click="writeScopeDialogVisible = false">{{ t('projects.cancel') }}</el-button>
          <el-button
            type="primary"
            class="ai-gradient-button"
            :icon="MagicStick"
            :disabled="!canConfirmWriteScope"
            @click="submitWriteScope"
          >
            {{ t('scripts.write.startScopeAction') }}
          </el-button>
        </template>
      </el-dialog>

      <div class="write-step__list sheet">
        <el-empty v-if="filteredPages.length === 0" :description="t('scripts.pages.empty')" />
        <div v-else class="page-cards">
          <article
            v-for="page in paginatedPages"
            :key="page.id"
            v-memo="[
              page,
              writingActive,
              llmConfigMissing,
              approvingPageId === page.id,
              approvingPageId !== null,
              currentLocale,
              sections.length,
            ]"
            class="page-row"
          >
            <div class="page-row__meta">
              <div class="page-row__meta-top">
                <PageFolioBadge :page-no="page.page_no" :tone="folioToneForPage(page)" />
                <el-tag size="small" :type="reviewTagType(page.script_review_status)" effect="light">
                  {{ t(`scripts.reviewStatus.${page.script_review_status}`) }}
                </el-tag>
              </div>
              <span v-if="pageSectionLabel(page)" class="page-row__sec" :title="pageSectionLabel(page)">
                {{ pageSectionLabel(page) }}
              </span>
              <span class="page-row__scene">
                {{ page.scene_name || page.planned_scene_name || '-' }}
              </span>
              <div
                v-if="(page.script_source === 'manual' && page.visual_description) || page.plan_outdated"
                class="page-row__meta-tags"
              >
                <el-tag
                  v-if="page.script_source === 'manual' && page.visual_description"
                  size="small"
                  type="info"
                  effect="plain"
                >
                  {{ t('scripts.scriptSource.manual') }}
                </el-tag>
                <el-tag v-if="page.plan_outdated" size="small" type="warning" effect="plain">
                  {{ t('scripts.write.planOutdatedBadge') }}
                </el-tag>
              </div>
            </div>

            <div class="page-row__body">
              <p v-if="page.plan_beat && !page.visual_description" class="page-row__beat">
                {{ page.plan_beat }}
              </p>
              <p v-if="page.visual_description" class="page-row__summary">
                {{ page.visual_description }}
              </p>
              <p v-else class="page-row__empty-script">
                {{ t('scripts.pages.noScript') }}
              </p>
              <div v-if="page.dialogue" class="editor-line">{{ page.dialogue }}</div>
              <div v-if="pageMetaSummary(page).length > 0" class="page-row__inline-meta">
                <span v-for="(meta, idx) in pageMetaSummary(page)" :key="idx" class="page-row__meta-chip">
                  {{ meta }}
                </span>
              </div>
              <div v-if="failedInlineSummary(page)" class="page-row__failed-summary" role="alert">
                <el-icon aria-hidden="true"><WarningFilled /></el-icon>
                <span>{{ failedInlineSummary(page) }}</span>
              </div>
            </div>

            <!-- 按页面状态只保留 2–3 个高频竖排动作；完整详情与清空脚本统一归入编辑抽屉 -->
            <div class="page-row__actions">
              <template v-if="!page.visual_description">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :icon="MagicStick"
                  :disabled="writingActive || llmConfigMissing"
                  @click="handleWriteSinglePage(page)"
                >
                  {{ t('scripts.write.writePage') }}
                </el-button>
                <el-button
                  size="small"
                  text
                  :icon="EditPen"
                  :disabled="writingActive"
                  @click="emit('edit-page', page)"
                >
                  {{ t('scripts.actions.manualWrite') }}
                </el-button>
              </template>

              <template v-else-if="canApproveManual(page)">
                <el-button
                  size="small"
                  text
                  type="success"
                  :icon="CircleCheck"
                  :loading="approvingPageId === page.id"
                  :disabled="
                    writingActive || (approvingPageId !== null && approvingPageId !== page.id)
                  "
                  @click="emit('approve-manual', page)"
                >
                  {{ t('scripts.actions.approveManual') }}
                </el-button>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :icon="EditPen"
                  :disabled="writingActive"
                  @click="emit('edit-page', page)"
                >
                  {{ t('scripts.actions.editPage') }}
                </el-button>
                <el-button
                  size="small"
                  text
                  :icon="Check"
                  :disabled="writingActive || llmConfigMissing"
                  @click="emit('review-pages', [page.page_no])"
                >
                  {{ t('scripts.actions.reviewPage') }}
                </el-button>
              </template>

              <template v-else>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :icon="EditPen"
                  :disabled="writingActive"
                  @click="emit('edit-page', page)"
                >
                  {{ t('scripts.actions.editPage') }}
                </el-button>
                <el-tooltip
                  v-if="isManualProtected(page)"
                  :content="t('scripts.write.manualRewriteProtectedTooltip')"
                  placement="top"
                >
                  <span class="page-row__tooltip-wrap">
                    <el-button size="small" text :icon="Refresh" disabled>
                      {{ t('scripts.write.rewritePage') }}
                    </el-button>
                  </span>
                </el-tooltip>
                <el-button
                  v-else
                  size="small"
                  text
                  :icon="Refresh"
                  :disabled="writingActive || llmConfigMissing"
                  @click="handleWriteSinglePage(page)"
                >
                  {{ t('scripts.write.rewritePage') }}
                </el-button>
                <el-button
                  v-if="page.script_review_status !== 'passed'"
                  size="small"
                  text
                  type="warning"
                  :icon="Check"
                  :disabled="writingActive || llmConfigMissing"
                  @click="emit('review-pages', [page.page_no])"
                >
                  {{ t('scripts.actions.reviewPage') }}
                </el-button>
              </template>
            </div>
          </article>
        </div>

        <div v-if="totalFilteredPages > PAGE_SIZE_OPTIONS[0]" class="write-step__pagination">
          <el-pagination
            v-model:current-page="currentPage"
            v-model:page-size="pageSize"
            :total="totalFilteredPages"
            :page-sizes="[...PAGE_SIZE_OPTIONS]"
            layout="total, sizes, prev, pager, next"
            size="small"
            background
          />
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.write-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.write-step__locked {
  padding: 36px 16px;
}

.write-step__toolbar,
.write-step__filters {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
  min-width: 0;
}

.write-step__toolbar-left,
.write-step__toolbar-right,
.write-step__filter-pills,
.write-step__filter-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.write-step__toolbar-left :deep(.el-button + .el-button) {
  margin-left: 0;
}

.write-step__status-filter {
  width: 148px;
  max-width: 100%;
  flex-shrink: 0;
}

.write-step__section-filter {
  width: 210px;
  max-width: 100%;
  flex-shrink: 0;
}

.write-step__search {
  width: 200px;
  max-width: 100%;
  flex-shrink: 0;
}

.write-scope-dialog {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.write-scope-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  cursor: pointer;
  transition:
    border-color 140ms ease,
    background-color 140ms ease;
}

.write-scope-option.is-selected {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.write-scope-option input {
  margin-top: 3px;
  accent-color: var(--c-accent);
}

.write-scope-option__copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.write-scope-option__copy strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.write-scope-option__copy span {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.write-scope-sections {
  padding: 4px 0 2px;
}

.write-scope-sections__select {
  width: 100%;
}

.write-step__list {
  padding: 6px 18px 14px;
  min-width: 0;
}

.page-cards {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.write-step__pagination {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
  margin-top: 8px;
  border-top: 1px solid var(--c-border);
}

/* 单层白卡片内用 1px 细分隔线排布宽行，右列定宽竖向排列 2–3 个高频按钮。 */
.page-row {
  display: grid;
  grid-template-columns: 184px minmax(0, 1fr) 108px;
  align-items: start;
  gap: 8px 18px;
  padding: 14px 4px;
  border: 0;
  border-bottom: 1px solid var(--c-border);
  border-radius: 0;
  background: transparent;
  min-width: 0;
  content-visibility: auto;
  contain-intrinsic-size: auto 136px;
  transition: background-color 140ms ease;
}

.page-row:last-child {
  border-bottom: 0;
}

.page-row:hover {
  background: var(--c-surface-subtle);
}

.page-row__meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  min-width: 0;
}

.page-row__meta-top,
.page-row__meta-tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.page-row__sec {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 600;
  color: var(--c-ink-secondary);
}

.page-row__scene {
  font-size: 12px;
  color: var(--c-ink-secondary);
  overflow-wrap: anywhere;
}

.page-row__body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.page-row__beat {
  margin: 0;
  font-size: 12px;
  color: var(--c-ink-secondary);
  overflow-wrap: anywhere;
}

.page-row__summary {
  margin: 0;
  font-size: 13px;
  color: var(--c-ink-primary);
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.page-row__empty-script {
  margin: 0;
  font-size: 12px;
  color: var(--c-ink-muted);
  font-style: italic;
}

.page-row__failed-summary {
  display: inline-flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 10px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.page-row__failed-summary .el-icon {
  flex: 0 0 auto;
  margin-top: 2px;
  font-size: 14px;
}

.page-row__inline-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}

.page-row__meta-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 11.5px;
  line-height: 1.4;
}

.page-row__actions {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  padding-left: 10px;
  border-left: 1px solid var(--c-border-subtle);
}

.page-row__actions :deep(.el-button) {
  min-height: 26px;
  padding: 2px 6px;
}

.page-row__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.page-row__tooltip-wrap {
  display: inline-flex;
}

@media (max-width: 960px) {
  .page-row {
    grid-template-columns: 164px minmax(0, 1fr);
  }

  .page-row__actions {
    grid-column: 1 / -1;
    flex-direction: row;
    flex-wrap: wrap;
    justify-content: flex-start;
    padding-left: 0;
    border-left: 0;
  }
}

@media (max-width: 767.98px) {
  .write-step__toolbar,
  .write-step__filters,
  .write-step__list {
    padding: 10px 12px;
  }

  .write-step__filter-controls {
    width: 100%;
  }

  .write-step__status-filter,
  .write-step__sections-select,
  .write-step__section-filter,
  .write-step__search {
    width: 100%;
  }

  .page-row {
    grid-template-columns: 1fr;
    padding: 12px 2px;
  }

  .page-row__actions {
    justify-content: flex-start;
  }
}
</style>
