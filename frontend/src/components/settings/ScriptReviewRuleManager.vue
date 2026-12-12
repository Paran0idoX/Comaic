<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import { listProjects, type Project } from '@/api/projects'
import {
  listProjectScriptTasks,
  listScriptTaskPages,
  type ScriptPage,
  type ScriptTask,
} from '@/api/scripts'
import {
  getScriptReviewRules,
  testScriptReviewRules,
  updateScriptReviewRules,
  type ScriptReviewContextSource,
  type ScriptReviewRule,
  type ScriptReviewTrial,
} from '@/api/settings'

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
const busy = computed(() => loading.value || saving.value || testing.value)
const dirty = computed(() => loaded.value && JSON.stringify(rules.value) !== savedJson.value)
const selected = computed(() => rules.value.find((rule) => rule.id === selectedId.value))
const defaultRule = computed(() => defaults.value.find((rule) => rule.id === selectedId.value))
const enabledCount = computed(() => rules.value.filter((rule) => rule.enabled).length)
const projects = ref<Project[]>([])
const tasks = ref<ScriptTask[]>([])
const pages = ref<ScriptPage[]>([])
const projectId = ref<number>()
const taskId = ref<number>()
const pageId = ref<number>()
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
    const values = await listProjectScriptTasks(projectId.value)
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
    const values = await listScriptTaskPages(taskId.value)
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
    trial.value = await testScriptReviewRules(pageId.value, rules.value, controller.signal)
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
      <h2>{{ t('reviewRules.title') }}</h2>
      <p>{{ t('reviewRules.description') }}</p>
    </header>
    <div class="rules-toolbar">
      <span v-if="rules.length > 0" class="count-pill tabular">
        {{ t('reviewRules.enabledCount', { count: enabledCount, total: rules.length }) }}
      </span>
      <el-tag v-if="dirty && loaded" type="warning" effect="plain" size="small">
        {{ t('systemPrompts.unsaved') }}
      </el-tag>
      <div class="rules-toolbar__actions">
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
    </div>
    <el-alert
      v-if="loaded && enabledCount === 0"
      :title="t('reviewRules.allDisabled')"
      type="warning"
      :closable="false"
    />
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
            :disabled="busy"
            :aria-label="t('reviewRules.enableRule', { name: name(rule) })"
          />
          <button
            type="button"
            :aria-pressed="rule.id === selectedId"
            @click="selectedId = rule.id"
          >
            {{ name(rule) }}
          </button>
        </div>
      </nav>
      <el-form v-if="selected" label-position="top" class="rule-editor" :disabled="busy">
        <el-form-item :label="t('reviewRules.name')">
          <el-input v-model="selected.name" :maxlength="100" data-testid="rule-name" />
        </el-form-item>
        <el-form-item :label="t('reviewRules.criterion')">
          <el-input
            v-model="selected.criterion"
            type="textarea"
            :rows="6"
            :maxlength="8000"
            data-testid="rule-criterion"
          />
        </el-form-item>
        <el-form-item :label="t('reviewRules.allowed')">
          <el-input
            v-model="selected.allowed_examples"
            type="textarea"
            :rows="2"
            :maxlength="4000"
            data-testid="rule-allowed"
          />
        </el-form-item>
        <el-form-item :label="t('reviewRules.blocked')">
          <el-input
            v-model="selected.blocked_examples"
            type="textarea"
            :rows="2"
            :maxlength="4000"
            data-testid="rule-blocked"
          />
        </el-form-item>
        <el-form-item :label="t('reviewRules.contextTitle')" class="context-form-item">
          <div class="context-picker" data-testid="rule-contexts">
            <p class="context-hint">{{ t('reviewRules.contextHint') }}</p>
            <el-checkbox :model-value="true" disabled>{{ t('reviewRules.fullPage') }}</el-checkbox>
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
        </el-form-item>
        <el-button v-if="defaultRule" data-testid="rule-restore" @click="restore">
          {{ t('reviewRules.restore') }}
        </el-button>
        <el-button v-else type="danger" plain data-testid="rule-delete" @click="remove">
          {{ t('reviewRules.remove') }}
        </el-button>
      </el-form>
    </div>
    <section class="rule-trial">
      <h3>{{ t('reviewRules.trialTitle') }}</h3>
      <p>{{ t('reviewRules.trialHint') }}</p>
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
            :label="t('reviewRules.taskLabel', { id: task.id })"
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
        <el-button
          type="primary"
          :disabled="!loaded || busy || !pageId || loadingTargets"
          data-testid="rules-test"
          @click="test"
        >
          {{ t('reviewRules.test') }}
        </el-button>
        <el-button v-if="testing" @click="cancel">{{ t('reviewRules.cancel') }}</el-button>
      </div>
      <p v-if="testing" role="status">{{ t('reviewRules.testing') }}</p>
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
        <p>{{ summary }}</p>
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
          <el-table-column :label="t('reviewRules.name')" min-width="140">
            <template #default="{ row }">{{ name(row.rule) }}</template>
          </el-table-column>
          <el-table-column :label="t('reviewRules.jevChoice')" min-width="120">
            <template #default="{ row }">
              {{
                row.jev?.choice
                  ? t(`reviewRules.choices.${row.jev.choice}`)
                  : t(`reviewRules.status.${row.jev?.status || 'skipped'}`)
              }}
            </template>
          </el-table-column>
          <el-table-column :label="t('reviewRules.probability')" min-width="120">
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
          <el-table-column :label="t('reviewRules.llmCheck')" min-width="230">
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
        <ul v-if="trial.review.revision_suggestions.length">
          <li v-for="suggestion in trial.review.revision_suggestions" :key="suggestion">
            {{ suggestion }}
          </li>
        </ul>
      </div>
    </section>
  </section>
</template>

<style scoped>
.review-rules {
  padding: 20px 24px;
  min-width: 0;
}

.review-rules__header h2 {
  margin: 0 0 6px;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.review-rules__header p,
.rule-trial > p {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.rule-trial h3 {
  margin: 0 0 6px;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

.rules-toolbar,
.trial-heading {
  display: flex;
  align-items: center;
  gap: 10px 12px;
  flex-wrap: wrap;
  margin: 16px 0;
}

.rules-toolbar__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
}

.rules-toolbar__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.trial-heading .el-tag {
  flex-shrink: 0;
}

.rules-workspace {
  display: grid;
  grid-template-columns: 230px minmax(0, 1fr);
  gap: 20px;
  margin-top: 16px;
}

.rule-list {
  display: grid;
  align-content: start;
  gap: 6px;
}

.rule-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
}

.rule-row.selected {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.rule-row button {
  flex: 1;
  text-align: left;
  border: 0;
  background: none;
  color: var(--c-ink-primary);
  font-size: 13px;
  cursor: pointer;
  overflow-wrap: anywhere;
}

.rule-row.selected button {
  color: var(--c-accent-text);
  font-weight: 600;
}

.rule-editor {
  min-width: 0;
}

.context-picker {
  width: 100%;
}

.context-hint {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--c-ink-muted);
  line-height: 1.55;
}

.context-shortcuts {
  display: flex;
  gap: 8px;
  margin: 8px 0;
}

.context-group {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  margin: 12px 0;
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
  min-height: 32px;
  white-space: normal;
}

.rule-diagnostics {
  padding: 8px 18px;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.review-evidence {
  margin: 12px 0;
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
  margin-right: 16px;
}

.rule-trial {
  border-top: 1px solid var(--c-border);
  margin-top: 22px;
  padding-top: 18px;
  min-width: 0;
}

.trial-targets {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr)) auto auto;
  gap: 10px;
  margin-top: 12px;
}

.trial-targets .el-select {
  min-width: 0;
}

.trial-stages {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin: 16px 0;
}

.trial-stage {
  padding: 12px;
  border: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
  border-radius: var(--radius-md);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.trial-stage p {
  margin: 4px 0 0;
  color: var(--c-ink-secondary);
}

.trial-table {
  width: 100%;
}

@media (max-width: 1023.98px) {
  .rules-workspace {
    grid-template-columns: 1fr;
  }

  .rule-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .trial-targets {
    grid-template-columns: 1fr 1fr;
  }
}

@media (max-width: 767.98px) {
  .review-rules {
    padding: 16px;
  }

  .rules-toolbar__actions {
    width: 100%;
    margin-left: 0;
  }

  .rule-list,
  .trial-targets,
  .trial-stages {
    grid-template-columns: 1fr;
  }
}
</style>
