<script setup lang="ts">
import {
  Check,
  CircleCheck,
  Delete,
  EditPen,
  List,
  MagicStick,
  MoreFilled,
  Refresh,
  Setting,
  View,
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
    timelineCount: number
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
  'open-progress': []
  'view-page': [page: ScriptPage]
  'edit-page': [page: ScriptPage]
  'clear-page': [page: ScriptPage]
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
  get: () => (props.sectionFilter !== undefined ? props.sectionFilter : internalSectionFilter.value),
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

const writtenPageCount = computed(() =>
  props.pages.filter((page) => Boolean(page.visual_description?.trim())).length,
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

const PAGE_SIZE_OPTIONS = [30, 50, 100] as const
const pageSize = ref<number>(30)
const currentPage = ref<number>(1)

const totalFilteredPages = computed(() => filteredPages.value.length)
const totalPageCount = computed(() =>
  Math.max(1, Math.ceil(totalFilteredPages.value / pageSize.value)),
)

watch(
  [() => props.script.id, statusFilter, sectionFilter, searchQuery, pageSize],
  () => {
    currentPage.value = 1
  },
)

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

type CardMenuCommand = 'view' | 'rewrite' | 'review' | 'clear'

const handleCardMenuCommand = (command: CardMenuCommand, page: ScriptPage) => {
  if (command === 'view') {
    emit('view-page', page)
  } else if (command === 'rewrite') {
    void handleWriteSinglePage(page)
  } else if (command === 'review') {
    if (!props.writingActive && !props.llmConfigMissing) {
      emit('review-pages', [page.page_no])
    }
  } else if (command === 'clear') {
    if (!props.writingActive) {
      emit('clear-page', page)
    }
  }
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
      <!-- Step 2 顶部动作栏 -->
      <div class="write-step__toolbar sheet">
        <div class="write-step__toolbar-left">
          <el-tooltip
            :content="t('scripts.write.writeUnpassedTooltip')"
            placement="top"
            :show-after="400"
          >
            <el-button
              size="small"
              class="ai-gradient-button"
              type="primary"
              :icon="MagicStick"
              :loading="writingActive"
              :disabled="writingActive || llmConfigMissing"
              @click="emit('write-all', false)"
            >
              {{ writePrimaryLabel }}
            </el-button>
          </el-tooltip>
          <el-button
            v-if="outdatedCount > 0"
            size="small"
            type="warning"
            plain
            :icon="Refresh"
            :disabled="writingActive || llmConfigMissing"
            @click="emit('write-outdated')"
          >
            {{ t('scripts.write.rewriteOutdated', { count: outdatedCount }) }}
          </el-button>
          <el-select
            v-model="selectedSectionIds"
            multiple
            collapse-tags
            size="small"
            class="write-step__sections-select"
            :disabled="writingActive"
            :aria-label="t('scripts.write.selectSectionsPlaceholder')"
            :placeholder="t('scripts.write.selectSectionsPlaceholder')"
          >
            <el-option
              v-for="sec in sections"
              :key="sec.id"
              :value="sec.id"
              :label="`S${sec.section_no} ${sec.title || ''} (P${sec.page_start}-${sec.page_end})`"
            />
          </el-select>
          <el-button
            v-if="selectedSectionIds.length > 0"
            size="small"
            plain
            :disabled="writingActive || llmConfigMissing"
            @click="emit('write-sections', selectedSectionIds, false)"
          >
            {{ t('scripts.write.writeSelectedSections', { count: selectedSectionIds.length }) }}
          </el-button>
        </div>

        <div class="write-step__toolbar-right">
          <el-popover placement="bottom-end" :width="260" trigger="click">
            <template #reference>
              <el-button
                size="small"
                :plain="localOutputLanguage !== null"
                :text="localOutputLanguage === null"
                :type="localOutputLanguage !== null ? 'primary' : undefined"
                :icon="Setting"
                :disabled="writingActive || llmConfigMissing"
                :aria-label="t('aiOutputLanguage.label')"
              >
                <span v-if="localOutputLanguage !== null">
                  {{
                    t('aiOutputLanguage.overrideBadge', {
                      lang: t(`aiOutputLanguage.names.${localOutputLanguage}`),
                    })
                  }}
                </span>
              </el-button>
            </template>
            <div class="write-step__lang-popover">
              <strong class="write-step__lang-title">{{ t('aiOutputLanguage.label') }}</strong>
              <OutputLanguageSelect
                v-model="localOutputLanguage"
                :inherited-language="inheritedLanguage"
                variant="form"
                :disabled="writingActive || llmConfigMissing"
              />
            </div>
          </el-popover>
          <el-button
            size="small"
            plain
            :icon="Check"
            :disabled="writingActive || llmConfigMissing || unpassedWrittenPages.length === 0"
            @click="emit('review-pages')"
          >
            {{ t('scripts.actions.reviewPending', { count: unpassedWrittenPages.length }) }}
          </el-button>
          <el-button size="small" plain :icon="List" @click="emit('open-progress')">
            {{ t('scripts.progress.title') }}
            <span v-if="timelineCount > 0" class="tabular">({{ timelineCount }})</span>
          </el-button>
        </div>
      </div>

      <!-- 筛选栏 -->
      <div class="write-step__filters sheet">
        <div class="write-step__filter-pills" role="group" :aria-label="t('scripts.filters.status')">
          <el-button
            v-for="filterKey in visibleStatusFilterKeys"
            :key="filterKey"
            size="small"
            :type="statusFilter === filterKey ? 'primary' : undefined"
            :plain="statusFilter !== filterKey"
            :aria-pressed="statusFilter === filterKey"
            @click="statusFilter = filterKey"
          >
            {{ t(`scripts.filters.${filterKey}`) }}
            <span class="write-step__pill-count tabular">({{ filterCounts[filterKey] }})</span>
          </el-button>
        </div>
        <div class="write-step__filter-controls">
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
              :label="`S${sec.section_no} ${sec.title}`"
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

      <!-- 页面脚本列表 -->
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
            ]"
            class="page-row"
          >
            <div class="page-row__meta">
              <PageFolioBadge :page-no="page.page_no" />
              <span v-if="page.section_no" class="page-row__sec tabular">S{{ page.section_no }}</span>
              <el-tag
                size="small"
                :type="reviewTagType(page.script_review_status)"
                effect="light"
              >
                {{ t(`scripts.reviewStatus.${page.script_review_status}`) }}
              </el-tag>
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
              <span class="page-row__scene">
                {{ page.scene_name || page.planned_scene_name || '-' }}
              </span>
            </div>

            <div class="page-row__body">
              <p v-if="page.plan_beat" class="page-row__beat">
                <strong>{{ t('scripts.plan.pageBeatShort') }}{{ t('reviewRules.labelSeparator') }}</strong>
                {{ page.plan_beat }}
              </p>
              <p v-if="page.visual_description" class="page-row__summary">
                {{ page.visual_description }}
              </p>
              <p v-else class="page-row__empty-script">
                {{ t('scripts.pages.noScript') }}
              </p>
              <div
                v-if="failedInlineSummary(page)"
                class="page-row__failed-summary"
                role="alert"
              >
                <el-icon aria-hidden="true"><WarningFilled /></el-icon>
                <span>{{ failedInlineSummary(page) }}</span>
              </div>
            </div>

            <!-- 每张卡片至多 3 个可见按钮，次要操作收纳至“更多操作”菜单，零无标签图标按钮 -->
            <div class="page-row__actions">
              <el-button
                v-if="canApproveManual(page)"
                size="small"
                type="success"
                plain
                :icon="CircleCheck"
                :loading="approvingPageId === page.id"
                :disabled="writingActive || (approvingPageId !== null && approvingPageId !== page.id)"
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

              <template v-if="!canApproveManual(page)">
                <el-tooltip
                  v-if="isManualProtected(page)"
                  :content="t('scripts.write.manualRewriteProtectedTooltip')"
                  placement="top"
                >
                  <span class="page-row__tooltip-wrap">
                    <el-button
                      size="small"
                      text
                      :icon="Refresh"
                      disabled
                    >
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
                  {{
                    page.visual_description
                      ? t('scripts.write.rewritePage')
                      : t('scripts.write.writePage')
                  }}
                </el-button>
              </template>

              <el-dropdown
                v-if="page.visual_description"
                trigger="click"
                @command="(cmd: CardMenuCommand) => handleCardMenuCommand(cmd, page)"
              >
                <el-button size="small" text :icon="MoreFilled">
                  {{ t('scripts.actions.more') }}
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="view" :icon="View">
                      {{ t('scripts.actions.view') }}
                    </el-dropdown-item>
                    <el-dropdown-item
                      v-if="canApproveManual(page)"
                      command="rewrite"
                      :icon="Refresh"
                      disabled
                      :title="t('scripts.write.manualRewriteProtectedTooltip')"
                    >
                      {{ t('scripts.write.rewritePage') }}
                    </el-dropdown-item>
                    <el-dropdown-item
                      command="review"
                      :icon="Check"
                      :disabled="writingActive || llmConfigMissing"
                    >
                      {{ t('scripts.actions.reviewPage') }}
                    </el-dropdown-item>
                    <el-dropdown-item
                      command="clear"
                      :icon="Delete"
                      divided
                      :disabled="writingActive"
                    >
                      {{ t('scripts.actions.clearScript') }}
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </article>
        </div>

        <div v-if="totalFilteredPages > pageSize" class="write-step__pagination">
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

.write-step__toolbar-left :deep(.el-button + .el-button),
.write-step__toolbar-right :deep(.el-button + .el-button),
.write-step__filter-pills :deep(.el-button + .el-button) {
  margin-left: 0;
}

.write-step__pill-count {
  margin-left: 2px;
  opacity: 0.85;
}

.write-step__sections-select {
  width: 176px;
  max-width: 100%;
  flex-shrink: 0;
}

.write-step__section-filter {
  width: 156px;
  max-width: 100%;
  flex-shrink: 0;
}

.write-step__search {
  width: 240px;
  max-width: 100%;
  flex-shrink: 0;
}

.write-step__lang-popover {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.write-step__lang-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--c-ink-secondary);
}

.write-step__list {
  padding: 14px 16px;
  min-width: 0;
}

.page-cards {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
  min-width: 0;
}

@media (min-width: 1280px) {
  .page-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
  }
}

@media (min-width: 2000px) {
  .page-cards {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

.write-step__pagination {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
  margin-top: 12px;
  border-top: 1px solid var(--c-border);
}

.page-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  min-width: 0;
  content-visibility: auto;
  contain-intrinsic-size: auto 136px;
}

.page-row__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.page-row__sec {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  color: var(--c-ink-muted);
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

.page-row__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: flex-end;
}

.page-row__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.page-row__tooltip-wrap {
  display: inline-flex;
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

  .write-step__sections-select,
  .write-step__section-filter,
  .write-step__search {
    width: 100%;
  }

  .page-row {
    padding: 10px 12px;
  }

  .page-row__actions {
    justify-content: flex-start;
  }
}
</style>
