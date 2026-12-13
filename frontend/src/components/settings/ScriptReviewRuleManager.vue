<script setup lang="ts">
import { ArrowDown, ArrowRight, Delete, RefreshLeft, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import { listProjects, type Project } from '@/api/projects'
import {
  listProjectScripts,
  listScriptPages,
  type ComicScript,
  type ScriptPage,
} from '@/api/scripts'
import {
  getScriptReviewRules,
  testScriptReviewRules,
  updateScriptReviewRules,
  type AIOutputLanguageOverride,
  type ScriptReviewContextSource,
  type ScriptReviewRule,
  type ScriptReviewTrial,
} from '@/api/settings'
import InfoTip from '@/components/workspace/InfoTip.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'

const emit = defineEmits<{
  'dirty-change': [dirty: boolean]
}>()

const { t, te } = useI18n()
const rules = ref<ScriptReviewRule[]>([])
const defaults = ref<ScriptReviewRule[]>([])
const contextOptions = ref<ScriptReviewContextSource[]>([])
const contextGroups: { key: string; sources: ScriptReviewContextSource[] }[] = [
  { key: 'story', sources: ['outline', 'section_plan', 'page_plan'] },
  {
    key: 'bindings',
    sources: ['bound_scene', 'bound_character_baselines', 'bound_characters', 'page_conditions'],
  },
  { key: 'section', sources: ['section_scenes', 'section_characters', 'outline_characters'] },
]
const contextNames = (sources: ScriptReviewContextSource[]) =>
  sources.length
    ? sources
        .map((source) => t(`reviewRules.contextNames.${source}`))
        .join(t('reviewRules.contextSeparator'))
    : t('reviewRules.pageOnly')

const selectedId = ref('')
const savedJson = ref('')
const loaded = ref(false)
const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const contextExpanded = ref(false)
const trialDrawerVisible = ref(false)
const busy = computed(() => loading.value || saving.value || testing.value)
const dirty = computed(() => loaded.value && JSON.stringify(rules.value) !== savedJson.value)
const selected = computed(() => rules.value.find((rule) => rule.id === selectedId.value))
const defaultRule = computed(() => defaults.value.find((rule) => rule.id === selectedId.value))
const enabledCount = computed(() => rules.value.filter((rule) => rule.enabled).length)
const selectedContextSummary = computed(() => {
  const sources = selected.value?.jev_context_sources ?? []
  if (sources.length === 0) {
    return t('reviewRules.contextSummaryPageOnly')
  }
  return t('reviewRules.contextSummaryCount', { count: sources.length }, sources.length)
})

const projects = ref<Project[]>([])
const tasks = ref<ComicScript[]>([])
const pages = ref<ScriptPage[]>([])
const projectId = ref<number>()
const taskId = ref<number>()
const pageId = ref<number>()
const trialOutputLanguage = ref<AIOutputLanguageOverride>(null)
const loadingTargets = ref(false)
const trial = ref<ScriptReviewTrial>()
const trialRules = ref<ScriptReviewRule[]>([])
const trialError = ref('')
let controller: AbortController | undefined
let targetRevision = 0

const name = (rule: ScriptReviewRule) => {
  const original = defaults.value.find((item) => item.id === rule.id)
  return original?.name === rule.name ? t(`reviewRules.builtinNames.${rule.id}`) : rule.name
}

const reason = (code: string | null | undefined) => {
  if (!code) return ''
  const key = `reviewRules.reasons.${code}`
  return te(key)
    ? t(key)
    : te(`backendErrors.${code}`)
      ? t(`backendErrors.${code}`)
      : t('reviewRules.reasons.other')
}

const summary = computed(() => {
  if (!trial.value) return ''
  const code = trial.value.review.summary_code
  return code === 'script.review.jev_passed'
    ? t('scripts.events.jevPassed')
    : code === 'script.review.semantic_disabled'
      ? t('scripts.events.semanticDisabled')
      : code === 'script.review.llm_uncertain'
        ? t('scripts.events.llmUncertain')
        : code === 'script.review.llm_passed'
          ? t('reviewRules.llmPassed')
          : code === 'script.trial.structure_invalid'
            ? reason(code)
            : trial.value.review.summary
})

const rows = computed(() =>
  trialRules.value.map((rule) => ({
    rule,
    jev: trial.value?.jev.rule_results.find((item) => item.rule_id === rule.id),
    llm: trial.value?.llm.rule_results.find((item) => item.rule_id === rule.id),
  })),
)

const stages = computed(() =>
  trial.value
    ? [
        { key: 'structural', stage: trial.value.structural },
        { key: 'jev', stage: trial.value.jev },
        { key: 'llm', stage: trial.value.llm },
      ]
    : [],
)

async function load() {
  loading.value = true
  try {
    const config = await getScriptReviewRules()
    rules.value = config.rules
    defaults.value = config.defaults
    contextOptions.value = config.context_options
    savedJson.value = JSON.stringify(config.rules)
    if (!rules.value.some((rule) => rule.id === selectedId.value)) {
      selectedId.value = rules.value[0]?.id || ''
    }
    loaded.value = true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('reviewRules.loadFailed')))
  } finally {
    loading.value = false
  }
}

async function save(): Promise<boolean> {
  if (!loaded.value || busy.value || !dirty.value) return false
  saving.value = true
  try {
    const config = await updateScriptReviewRules(rules.value)
    rules.value = config.rules
    savedJson.value = JSON.stringify(config.rules)
    ElMessage.success(t('reviewRules.saved'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('reviewRules.saveFailed')))
    return false
  } finally {
    saving.value = false
  }
}

function discard() {
  if (!loaded.value || !savedJson.value) return
  try {
    rules.value = JSON.parse(savedJson.value) as ScriptReviewRule[]
    if (!rules.value.some((rule) => rule.id === selectedId.value)) {
      selectedId.value = rules.value[0]?.id || ''
    }
  } catch {
    // 忽略异常快照
  }
}

function add() {
  const rule: ScriptReviewRule = {
    id: crypto.randomUUID(),
    name: t('reviewRules.newRule'),
    criterion: '',
    allowed_examples: '',
    blocked_examples: '',
    enabled: true,
    jev_context_sources: [...contextOptions.value],
  }
  rules.value.push(rule)
  selectedId.value = rule.id
}

function remove() {
  if (defaultRule.value) return
  rules.value = rules.value.filter((rule) => rule.id !== selectedId.value)
  selectedId.value = rules.value[0]?.id || ''
}

function restore() {
  if (!selected.value || !defaultRule.value) return
  Object.assign(selected.value, defaultRule.value, {
    enabled: selected.value.enabled,
    jev_context_sources: [...defaultRule.value.jev_context_sources],
  })
}

async function loadTasks() {
  const revision = ++targetRevision
  taskId.value = undefined
  pageId.value = undefined
  tasks.value = []
  pages.value = []
  trial.value = undefined
  if (!projectId.value) return
  loadingTargets.value = true
  try {
    const values = await listProjectScripts(projectId.value)
    if (revision === targetRevision) tasks.value = values
  } catch (error) {
    if (revision === targetRevision) {
      ElMessage.error(apiErrorMessage(error, t, t('reviewRules.targetsFailed')))
    }
  } finally {
    if (revision === targetRevision) loadingTargets.value = false
  }
}

async function loadPages() {
  const revision = ++targetRevision
  pageId.value = undefined
  pages.value = []
  trial.value = undefined
  if (!taskId.value) return
  loadingTargets.value = true
  try {
    const values = await listScriptPages(taskId.value)
    if (revision === targetRevision) pages.value = values.filter((page) => page.summary)
  } catch (error) {
    if (revision === targetRevision) {
      ElMessage.error(apiErrorMessage(error, t, t('reviewRules.targetsFailed')))
    }
  } finally {
    if (revision === targetRevision) loadingTargets.value = false
  }
}

async function test() {
  if (!pageId.value) return
  controller = new AbortController()
  testing.value = true
  trial.value = undefined
  trialError.value = ''
  // 名称和标准随请求冻结，结果不会被后续编辑换成另一套规则。
  trialRules.value = rules.value
    .filter((rule) => rule.enabled)
    .map((rule) => ({
      ...rule,
      jev_context_sources: [...rule.jev_context_sources],
    }))
  try {
    trial.value = await testScriptReviewRules(
      pageId.value,
      rules.value,
      controller.signal,
      trialOutputLanguage.value,
    )
  } catch (error) {
    if (!controller.signal.aborted) {
      trialError.value = apiErrorMessage(error, t, t('reviewRules.testFailed'))
    }
  } finally {
    testing.value = false
    controller = undefined
  }
}

function cancel() {
  controller?.abort()
}

watch(
  rules,
  () => {
    if (!testing.value) {
      trial.value = undefined
      trialError.value = ''
    }
  },
  { deep: true },
)

watch(pageId, () => {
  trial.value = undefined
  trialError.value = ''
})

watch(
  dirty,
  (nextDirty) => {
    emit('dirty-change', nextDirty)
  },
  { immediate: true },
)

onMounted(() => {
  void load()
  void listProjects()
    .then((values) => {
      projects.value = values
    })
    .catch((error) => ElMessage.error(apiErrorMessage(error, t, t('reviewRules.targetsFailed'))))
})

onBeforeUnmount(() => {
  cancel()
  emit('dirty-change', false)
})

defineExpose({
  isDirty: dirty,
  save,
  discard,
})
</script>

<template>
  <section v-loading="loading" class="review-rules sheet" data-testid="script-review-rules">
    <header class="review-rules__header">
      <div class="review-rules__heading">
        <div class="review-rules__title-row">
          <div class="title-with-info">
            <h2>{{ t('reviewRules.title') }}</h2>
            <InfoTip :content="t('reviewRules.description')" :label="t('reviewRules.title')" />
          </div>
          <span v-if="rules.length > 0" class="count-pill tabular">
            {{ t('reviewRules.enabledCount', { count: enabledCount, total: rules.length }) }}
          </span>
          <el-tag
            v-if="dirty && loaded"
            type="warning"
            effect="plain"
            size="small"
            :disable-transitions="true"
          >
            {{ t('systemPrompts.unsaved') }}
          </el-tag>
        </div>
      </div>
      <div class="rules-toolbar__actions">
        <el-button
          :icon="VideoPlay"
          :disabled="!loaded"
          data-testid="rules-open-trial"
          @click="trialDrawerVisible = true"
        >
          {{ t('reviewRules.trialTitle') }}
        </el-button>
        <el-button :disabled="busy" @click="load">{{ t('reviewRules.reload') }}</el-button>
        <el-button
          :disabled="!loaded || busy || rules.length >= 64"
          data-testid="rule-add"
          @click="add"
        >
          {{ t('reviewRules.add') }}
        </el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!loaded || busy || !dirty"
          data-testid="rules-save"
          @click="save"
        >
          {{ t('reviewRules.save') }}
        </el-button>
      </div>
    </header>

    <div v-if="loaded && enabledCount === 0" class="review-rules__alert">
      <el-alert :title="t('reviewRules.allDisabled')" type="warning" :closable="false" />
    </div>

    <div v-if="loaded" class="rules-workspace">
      <nav class="rule-list" :aria-label="t('reviewRules.directory')">
        <div
          v-for="rule in rules"
          :key="rule.id"
          class="rule-row"
          :class="{ selected: rule.id === selectedId }"
          :data-rule-id="rule.id"
        >
          <el-switch
            v-model="rule.enabled"
            size="small"
            :disabled="busy"
            :aria-label="t('reviewRules.enableRule', { name: name(rule) })"
          />
          <button
            type="button"
            class="rule-row__btn"
            :aria-pressed="rule.id === selectedId"
            @click="selectedId = rule.id"
          >
            {{ name(rule) }}
          </button>
        </div>
      </nav>

      <el-form v-if="selected" label-position="top" class="rule-editor" :disabled="busy">
        <div class="rule-editor__top">
          <el-form-item :label="t('reviewRules.name')" class="rule-editor__name">
            <el-input v-model="selected.name" :maxlength="100" data-testid="rule-name" />
          </el-form-item>
          <div class="rule-editor__item-actions">
            <el-button
              v-if="defaultRule"
              :icon="RefreshLeft"
              data-testid="rule-restore"
              @click="restore"
            >
              {{ t('reviewRules.restore') }}
            </el-button>
            <el-button
              v-else
              text
              type="danger"
              :icon="Delete"
              data-testid="rule-delete"
              @click="remove"
            >
              {{ t('reviewRules.remove') }}
            </el-button>
          </div>
        </div>

        <el-form-item :label="t('reviewRules.criterion')">
          <el-input
            v-model="selected.criterion"
            type="textarea"
            :rows="5"
            :maxlength="8000"
            data-testid="rule-criterion"
          />
        </el-form-item>

        <div class="rule-examples-grid">
          <el-form-item :label="t('reviewRules.allowed')">
            <el-input
              v-model="selected.allowed_examples"
              type="textarea"
              :rows="3"
              :maxlength="4000"
              data-testid="rule-allowed"
            />
          </el-form-item>
          <el-form-item :label="t('reviewRules.blocked')">
            <el-input
              v-model="selected.blocked_examples"
              type="textarea"
              :rows="3"
              :maxlength="4000"
              data-testid="rule-blocked"
            />
          </el-form-item>
        </div>

        <div class="context-disclosure-box" data-testid="rule-contexts">
          <button
            type="button"
            class="context-disclosure"
            :aria-expanded="contextExpanded"
            data-testid="rule-contexts-toggle"
            @click="contextExpanded = !contextExpanded"
          >
            <span class="context-disclosure__main">
              <el-icon class="context-disclosure__icon" aria-hidden="true">
                <ArrowDown v-if="contextExpanded" />
                <ArrowRight v-else />
              </el-icon>
              <strong>{{ t('reviewRules.contextTitle') }}</strong>
              <span class="count-pill tabular">{{ selectedContextSummary }}</span>
            </span>
            <span class="context-disclosure__action">
              {{ contextExpanded ? t('reviewRules.collapseContext') : t('reviewRules.expandContext') }}
            </span>
          </button>

          <div v-show="contextExpanded" class="context-picker">
            <div class="context-bar">
              <span class="field-with-info">
                <el-checkbox :model-value="true" disabled>{{ t('reviewRules.fullPage') }}</el-checkbox>
                <InfoTip
                  :content="t('reviewRules.contextHint')"
                  :label="t('reviewRules.contextTitle')"
                />
              </span>
              <div class="context-shortcuts">
                <el-button
                  size="small"
                  data-testid="contexts-all"
                  @click="selected.jev_context_sources = [...contextOptions]"
                >
                  {{ t('reviewRules.selectAll') }}
                </el-button>
                <el-button
                  size="small"
                  data-testid="contexts-page-only"
                  @click="selected.jev_context_sources = []"
                >
                  {{ t('reviewRules.pageOnly') }}
                </el-button>
              </div>
            </div>
            <el-checkbox-group v-model="selected.jev_context_sources">
              <fieldset v-for="group in contextGroups" :key="group.key" class="context-group">
                <legend>{{ t(`reviewRules.contextGroups.${group.key}`) }}</legend>
                <el-checkbox
                  v-for="source in group.sources.filter((item) => contextOptions.includes(item))"
                  :key="source"
                  :value="source"
                  :data-context-source="source"
                >
                  {{ t(`reviewRules.contextNames.${source}`) }}
                </el-checkbox>
              </fieldset>
            </el-checkbox-group>
          </div>
        </div>
      </el-form>
    </div>

    <el-drawer
      v-model="trialDrawerVisible"
      :title="t('reviewRules.trialTitle')"
      size="min(780px, 94vw)"
      append-to-body
      class="rule-trial-drawer"
    >
      <div class="rule-trial" data-testid="rule-trial-drawer">
        <div class="title-with-info">
          <strong class="rule-trial__label">{{ t('reviewRules.trialTargetLabel') }}</strong>
          <InfoTip :content="t('reviewRules.trialHint')" :label="t('reviewRules.trialTitle')" />
        </div>
        <div class="trial-targets">
          <el-select
            v-model="projectId"
            :placeholder="t('reviewRules.project')"
            :aria-label="t('reviewRules.project')"
            :disabled="testing"
            data-testid="trial-project"
            @change="loadTasks"
          >
            <el-option
              v-for="project in projects"
              :key="project.id"
              :label="project.title"
              :value="project.id"
            />
          </el-select>
          <el-select
            v-model="taskId"
            :placeholder="t('reviewRules.task')"
            :aria-label="t('reviewRules.task')"
            :disabled="testing || !projectId || loadingTargets"
            data-testid="trial-task"
            @change="loadPages"
          >
            <el-option
              v-for="task in tasks"
              :key="task.id"
              :label="`${task.title || t('reviewRules.taskLabel', { id: task.id })} (#${task.id})`"
              :value="task.id"
            />
          </el-select>
          <el-select
            v-model="pageId"
            :placeholder="t('reviewRules.page')"
            :aria-label="t('reviewRules.page')"
            :disabled="testing || !taskId || loadingTargets"
            data-testid="trial-page"
          >
            <el-option
              v-for="page in pages"
              :key="page.id"
              :label="t('reviewRules.pageLabel', { no: page.page_no })"
              :value="page.id"
            />
          </el-select>
        </div>
        <div class="trial-actions">
          <OutputLanguageSelect
            v-model="trialOutputLanguage"
            variant="compact"
            :disabled="testing"
            test-id="review-rules-trial-output-language"
          />
          <el-button
            type="primary"
            :loading="testing"
            :disabled="!loaded || busy || !pageId || loadingTargets"
            data-testid="rules-test"
            @click="test"
          >
            {{ t('reviewRules.test') }}
          </el-button>
          <el-button v-if="testing" @click="cancel">{{ t('reviewRules.cancel') }}</el-button>
          <span v-if="testing" role="status" class="trial-status">{{ t('reviewRules.testing') }}</span>
        </div>
        <el-alert v-if="trialError" :title="trialError" type="error" :closable="false" />
        <div v-if="trial" class="trial-result" data-testid="rule-trial-result" aria-live="polite">
          <div class="trial-heading">
            <el-tag
              :type="
                trial.review.summary_code === 'script.review.llm_uncertain'
                  ? 'warning'
                  : trial.review.passed
                    ? 'success'
                    : 'danger'
              "
              effect="plain"
              :disable-transitions="true"
            >
              {{
                t(
                  trial.review.summary_code === 'script.review.llm_uncertain'
                    ? 'reviewRules.noClearViolation'
                    : trial.review.passed
                      ? 'reviewRules.passed'
                      : 'reviewRules.failed',
                )
              }}
            </el-tag>
            <span class="tabular">
              {{ t(`reviewRules.sources.${trial.review.review_source}`) }} ·
              {{ t('reviewRules.elapsed', { ms: trial.elapsed_ms }) }}
            </span>
          </div>
          <p class="trial-summary">{{ summary }}</p>
          <div class="trial-stages">
            <div v-for="item in stages" :key="item.key" class="trial-stage">
              <strong>{{ t(`reviewRules.sources.${item.key}`) }}</strong> ·
              {{ t(`reviewRules.status.${item.stage.status}`) }}
              <p v-if="item.stage.reason_code">{{ reason(item.stage.reason_code) }}</p>
              <p v-if="item.stage.model">{{ item.stage.model }}</p>
              <p v-if="item.stage.elapsed_ms !== null" class="tabular">
                {{ t('reviewRules.elapsed', { ms: item.stage.elapsed_ms }) }}
              </p>
              <p v-if="item.stage.usage" class="tabular">
                {{
                  t('reviewRules.tokens', {
                    input: item.stage.usage.input_tokens,
                    output: item.stage.usage.output_tokens,
                  })
                }}
              </p>
            </div>
          </div>
          <el-table v-if="rows.length" :data="rows" class="trial-table">
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="rule-diagnostics" :data-diagnostic-rule="row.rule.id">
                  <p>
                    <strong>{{ t('reviewRules.contextTitle') }}</strong>{{ t('reviewRules.labelSeparator') }}{{ t('reviewRules.fullPage') }}<template v-if="row.rule.jev_context_sources.length"> · {{ contextNames(row.jev?.context_sources ?? row.rule.jev_context_sources) }}</template>
                  </p>
                  <template v-if="row.jev">
                    <p v-if="row.jev.reason_code">{{ reason(row.jev.reason_code) }}</p>
                    <p v-if="row.jev.missing_context_sources?.length">
                      {{ t('reviewRules.missingContext') }}{{ t('reviewRules.labelSeparator') }}{{ contextNames(row.jev.missing_context_sources) }}
                    </p>
                    <p v-if="row.jev.model">{{ row.jev.model }}</p>
                    <p v-if="row.jev.queue_ms != null" class="tabular">
                      {{ t('reviewRules.queueTime', { ms: row.jev.queue_ms }) }} ·
                      {{ t('reviewRules.callTime', { ms: row.jev.elapsed_ms }) }}
                    </p>
                    <p v-if="row.jev.request_bytes != null" class="tabular">
                      {{ t('reviewRules.requestBytes', { bytes: row.jev.request_bytes }, row.jev.request_bytes) }}
                    </p>
                    <p v-if="row.jev.usage" class="tabular">
                      {{
                        t('reviewRules.tokens', {
                          input: row.jev.usage.input_tokens,
                          output: row.jev.usage.output_tokens,
                        })
                      }}
                    </p>
                    <p v-if="row.jev.probabilities" class="tabular">
                      <span
                        v-for="(value, choice) in row.jev.probabilities"
                        :key="choice"
                        class="choice-probability"
                      >
                        {{ t(`reviewRules.choices.${choice}`) }} {{ (Number(value) * 100).toFixed(2) }}%
                      </span>
                    </p>
                  </template>
                  <template v-if="row.llm">
                    <p>
                      <strong>{{ t('reviewRules.llmCheck') }}</strong>{{ t('reviewRules.labelSeparator') }}{{ row.llm.reason }}
                    </p>
                    <p v-if="row.llm.decision === 'uncertain'" class="insufficient-evidence">
                      {{ t('reviewRules.insufficientHint') }}
                    </p>
                    <div
                      v-for="(item, index) in row.llm.evidence || []"
                      :key="index"
                      class="review-evidence"
                    >
                      <strong>{{ t('reviewRules.evidence') }}</strong> · <code>{{ item.source_path }}</code>
                      <blockquote>{{ item.quote }}</blockquote>
                    </div>
                  </template>
                </div>
              </template>
            </el-table-column>
            <el-table-column :label="t('reviewRules.name')" min-width="130">
              <template #default="{ row }">{{ name(row.rule) }}</template>
            </el-table-column>
            <el-table-column :label="t('reviewRules.jevChoice')" min-width="105">
              <template #default="{ row }">
                {{
                  row.jev?.choice
                    ? t(`reviewRules.choices.${row.jev.choice}`)
                    : t(`reviewRules.status.${row.jev?.status || 'skipped'}`)
                }}
              </template>
            </el-table-column>
            <el-table-column :label="t('reviewRules.probability')" min-width="105">
              <template #default="{ row }">
                <span class="tabular">
                  {{
                    typeof row.jev?.probabilities?.pass === 'number'
                      ? (row.jev.probabilities.pass * 100).toFixed(2) + '%'
                      : '—'
                  }}
                </span>
              </template>
            </el-table-column>
            <el-table-column :label="t('reviewRules.llmCheck')" min-width="200">
              <template #default="{ row }">
                <span v-if="row.llm">
                  {{
                    row.llm.decision === 'uncertain'
                      ? t('reviewRules.insufficientEvidence')
                      : row.llm.decision
                        ? t(`reviewRules.choices.${row.llm.decision}`)
                        : t(row.llm.passed ? 'reviewRules.passed' : 'reviewRules.failed')
                  }}{{ t('reviewRules.labelSeparator') }}{{ row.llm.reason }}
                </span>
                <span v-else>—</span>
              </template>
            </el-table-column>
          </el-table>
          <ul v-if="trial.review.revision_suggestions.length" class="trial-suggestions">
            <li v-for="suggestion in trial.review.revision_suggestions" :key="suggestion">
              {{ suggestion }}
            </li>
          </ul>
        </div>
      </div>
    </el-drawer>
  </section>
</template>

<style scoped>
.review-rules {
  min-width: 0;
  overflow: hidden;
}

.review-rules__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
  padding: 18px 24px;
  border-bottom: 1px solid var(--c-border);
}

.review-rules__heading {
  min-width: 0;
}

.review-rules__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.review-rules__header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.review-rules__header p {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.review-rules__alert {
  padding: 14px 24px 0;
}

.rules-toolbar__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.rules-toolbar__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.rules-workspace {
  display: grid;
  grid-template-columns: 256px minmax(0, 1fr);
  align-items: start;
}

.rule-list {
  position: sticky;
  top: calc(var(--topbar-height) + 56px);
  display: grid;
  align-content: start;
  gap: 4px;
  padding: 14px 12px;
  min-height: 100%;
  border-right: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.rule-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  transition:
    background-color 140ms ease,
    border-color 140ms ease;
}

.rule-row:not(.selected):hover {
  background: var(--c-surface-hover);
}

.rule-row.selected {
  border-color: var(--c-accent-border);
  background: var(--c-surface);
}

.rule-row__btn {
  flex: 1;
  min-width: 0;
  padding: 0;
  text-align: left;
  border: 0;
  background: none;
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.4;
  cursor: pointer;
  overflow-wrap: anywhere;
}

.rule-row.selected .rule-row__btn {
  color: var(--c-accent-text);
  font-weight: 600;
}

.rule-editor {
  min-width: 0;
  padding: 20px 24px;
}

.rule-editor__top {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
}

.rule-editor__name {
  flex: 1;
  min-width: 220px;
}

.rule-editor__item-actions {
  padding-bottom: 18px;
  flex-shrink: 0;
}

.rule-examples-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 16px;
}

.context-disclosure-box {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  overflow: hidden;
}

.context-disclosure {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding: 10px 14px;
  border: 0;
  background: transparent;
  color: var(--c-ink-primary);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease;
}

.context-disclosure:hover {
  background: var(--c-surface-hover);
}

.context-disclosure__main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.context-disclosure__main strong {
  font-weight: 600;
}

.context-disclosure__icon {
  color: var(--c-ink-secondary);
  flex-shrink: 0;
}

.context-disclosure__action {
  color: var(--c-accent-text);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
}

.context-picker {
  padding: 12px 14px 14px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface);
}

.context-hint {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--c-ink-muted);
  line-height: 1.55;
}

.context-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-bottom: 10px;
}

.context-shortcuts {
  display: flex;
  align-items: center;
  gap: 8px;
}

.context-shortcuts :deep(.el-button + .el-button) {
  margin-left: 0;
}

.context-group {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  margin: 10px 0 0;
  padding: 8px 12px;
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
}

.context-group legend {
  padding: 0 4px;
  font-size: 12px;
  color: var(--c-ink-secondary);
  font-weight: 500;
}

.context-group .el-checkbox {
  margin-right: 0;
  height: auto;
  min-height: 30px;
  white-space: normal;
}

/* 抽屉内试审面板 */
.rule-trial {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.rule-trial__label {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.trial-targets {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.trial-targets .el-select {
  min-width: 0;
}

.trial-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.trial-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.trial-status {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.trial-result {
  display: grid;
  gap: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--c-border);
}

.trial-heading {
  display: flex;
  align-items: center;
  gap: 10px 12px;
  flex-wrap: wrap;
}

.trial-heading .el-tag {
  flex-shrink: 0;
}

.trial-summary {
  margin: 0;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.trial-stages {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.trial-stage {
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
  border-radius: var(--radius-md);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.trial-stage p {
  margin: 4px 0 0;
  color: var(--c-ink-secondary);
}

.trial-table {
  width: 100%;
}

.trial-suggestions {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  color: var(--c-ink-secondary);
}

.rule-diagnostics {
  padding: 8px 14px;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.review-evidence {
  margin: 10px 0;
}

.review-evidence code {
  font-family: var(--font-mono);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.review-evidence blockquote {
  margin: 6px 0;
  padding: 8px 12px;
  border-left: 3px solid var(--c-accent);
  white-space: pre-wrap;
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
}

.insufficient-evidence {
  color: var(--c-job-suspended-fg);
}

.choice-probability {
  display: inline-block;
  margin-right: 14px;
}

@media (max-width: 1023.98px) {
  .rules-workspace {
    grid-template-columns: 1fr;
  }

  .rule-list {
    position: static;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }
}

@media (max-width: 767.98px) {
  .review-rules__header,
  .rule-editor {
    padding: 16px;
  }

  .rule-examples-grid,
  .rule-list,
  .trial-targets,
  .trial-stages {
    grid-template-columns: 1fr;
  }

  .rule-editor__item-actions {
    padding-bottom: 8px;
  }
}
</style>
