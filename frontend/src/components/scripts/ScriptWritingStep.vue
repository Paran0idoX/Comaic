<script setup lang="ts">
import { Check, Delete, EditPen, List, MagicStick, Refresh, View } from '@element-plus/icons-vue'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ComicScript, ScriptPage, ScriptSection } from '@/api/scripts'
import type { AIOutputLanguageOverride } from '@/api/settings'
import type { ScriptPageStatusFilter } from '@/components/scripts/scriptUi'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'

const props = defineProps<{
  script: ComicScript
  sections: ScriptSection[]
  pages: ScriptPage[]
  writingActive: boolean
  llmConfigMissing: boolean
  outputLanguage: AIOutputLanguageOverride
  timelineCount: number
}>()

const emit = defineEmits<{
  'update:outputLanguage': [value: AIOutputLanguageOverride]
  'go-plan': []
  'write-all': [overwritePassed: boolean]
  'write-sections': [sectionIds: number[], overwritePassed: boolean]
  'write-page': [pageNo: number]
  'review-pages': [pageNos?: number[]]
  'open-progress': []
  'view-page': [page: ScriptPage]
  'edit-page': [page: ScriptPage]
  'clear-page': [page: ScriptPage]
}>()

const { t } = useI18n()

const localOutputLanguage = computed<AIOutputLanguageOverride>({
  get: () => props.outputLanguage,
  set: (value) => emit('update:outputLanguage', value),
})

const isPlanConfirmed = computed(() => props.script.plan_status === 'confirmed')
const statusFilter = ref<ScriptPageStatusFilter>('all')
const sectionFilter = ref<number | null>(null)
const searchQuery = ref('')
const selectedSectionIds = ref<number[]>([])

const filteredPages = computed(() => {
  const kw = searchQuery.value.trim().toLowerCase()
  return props.pages.filter((page) => {
    if (sectionFilter.value !== null && page.section_id !== sectionFilter.value) return false
    if (statusFilter.value === 'passed' && page.script_review_status !== 'passed') return false
    if (statusFilter.value === 'failed' && page.script_review_status !== 'failed') return false
    if (
      statusFilter.value === 'pending' &&
      page.script_review_status !== 'pending' &&
      page.script_review_status !== 'reviewing'
    ) {
      return false
    }
    if (statusFilter.value === 'manual' && page.script_source !== 'manual') return false
    if (statusFilter.value === 'outdated' && !page.plan_outdated) return false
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
          <OutputLanguageSelect
            v-model="localOutputLanguage"
            variant="compact"
            :disabled="writingActive || llmConfigMissing"
          />
          <el-button
            size="small"
            class="ai-gradient-button"
            type="primary"
            :icon="MagicStick"
            :loading="writingActive"
            :disabled="writingActive || llmConfigMissing"
            @click="emit('write-all', false)"
          >
            {{ t('scripts.write.writeUnpassed') }}
          </el-button>
          <el-select
            v-model="selectedSectionIds"
            multiple
            collapse-tags
            size="small"
            :disabled="writingActive"
            :placeholder="t('scripts.write.selectSectionsPlaceholder')"
            style="width: 210px"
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
        <div class="write-step__filter-pills">
          <el-button
            v-for="filterKey in ['all', 'passed', 'pending', 'failed', 'manual', 'outdated'] as const"
            :key="filterKey"
            size="small"
            :type="statusFilter === filterKey ? 'primary' : undefined"
            :plain="statusFilter !== filterKey"
            @click="statusFilter = filterKey"
          >
            {{ t(`scripts.filters.${filterKey}`) }}
            <span v-if="filterKey === 'outdated' && outdatedCount > 0" class="tabular">
              ({{ outdatedCount }})
            </span>
          </el-button>
        </div>
        <div class="write-step__filter-controls">
          <el-select
            v-model="sectionFilter"
            clearable
            size="small"
            :placeholder="t('scripts.filters.allSections')"
            style="width: 170px"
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
            :placeholder="t('scripts.filters.searchPlaceholder')"
            style="width: 200px"
          />
        </div>
      </div>

      <!-- 页面脚本列表 -->
      <div class="write-step__list sheet">
        <el-empty v-if="filteredPages.length === 0" :description="t('scripts.pages.empty')" />
        <div v-else class="page-cards">
          <article v-for="page in filteredPages" :key="page.id" class="page-row">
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
              <el-tag v-if="page.script_source === 'manual' && page.visual_description" size="small" type="info" effect="plain">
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
                <strong>{{ t('scripts.plan.pageBeatShort') }}:</strong>
                {{ page.plan_beat }}
              </p>
              <p v-if="page.visual_description" class="page-row__summary">
                {{ page.visual_description }}
              </p>
              <p v-else class="page-row__empty-script">
                {{ t('scripts.pages.noScript') }}
              </p>
            </div>

            <div class="page-row__actions">
              <el-button
                v-if="page.visual_description"
                size="small"
                text
                :icon="View"
                @click="emit('view-page', page)"
              >
                {{ t('scripts.actions.view') }}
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
                :icon="Refresh"
                :disabled="writingActive || llmConfigMissing"
                @click="emit('write-page', page.page_no)"
              >
                {{ page.visual_description ? t('scripts.write.rewritePage') : t('scripts.write.writePage') }}
              </el-button>
              <el-button
                v-if="page.visual_description"
                size="small"
                text
                :icon="Check"
                :disabled="writingActive || llmConfigMissing"
                @click="emit('review-pages', [page.page_no])"
              >
                {{ t('scripts.actions.reviewPage') }}
              </el-button>
              <el-button
                v-if="page.visual_description"
                size="small"
                text
                type="danger"
                :icon="Delete"
                :disabled="writingActive"
                @click="emit('clear-page', page)"
              />
            </div>
          </article>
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
}

.write-step__toolbar-left,
.write-step__toolbar-right,
.write-step__filter-pills,
.write-step__filter-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.write-step__toolbar-left :deep(.el-button + .el-button),
.write-step__toolbar-right :deep(.el-button + .el-button),
.write-step__filter-pills :deep(.el-button + .el-button) {
  margin-left: 0;
}

.write-step__list {
  padding: 14px 16px;
}

.page-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.page-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.page-row__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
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
}

.page-row__body {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.page-row__beat {
  margin: 0;
  font-size: 12px;
  color: var(--c-ink-secondary);
}

.page-row__summary {
  margin: 0;
  font-size: 13px;
  color: var(--c-ink-primary);
  line-height: 1.55;
  white-space: pre-wrap;
}

.page-row__empty-script {
  margin: 0;
  font-size: 12px;
  color: var(--c-ink-muted);
  font-style: italic;
}

.page-row__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  justify-content: flex-end;
}
</style>
