<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import { updateVisualProfile, type VisualFact, type VisualProfile } from '@/api/references'
import {
  areVisualProfilesEqual,
  cloneVisualProfile,
  cloneVisualProfiles,
  createFactKeyRegistry,
  isVisualProfileEqual,
  viewsForProfileKind,
} from './visualProfileUi'

const props = defineProps<{
  profiles: VisualProfile[]
  disabled?: boolean
  confirmReplacement: () => Promise<boolean>
}>()
const emit = defineEmits<{
  updated: [profiles: VisualProfile[]]
  dirty: [value: boolean]
  busy: [value: boolean]
}>()

const { locale, t } = useI18n()
const colonSeparator = computed(() =>
  String(locale?.value ?? 'zh').toLowerCase().startsWith('zh') ? '：' : ': ',
)

const factKeys = createFactKeyRegistry()
const drafts = ref<VisualProfile[]>([])
const baselineProfiles = ref<VisualProfile[]>([])
const saving = ref(false)

// 结构化逐字段比对脏态，避免编辑期每次击键反复序列化对象。
const dirty = computed(() => !areVisualProfilesEqual(drafts.value, baselineProfiles.value))

const sourceLabel = (field: string) => t(`referenceLibrary.visual.sources.${field}`)
const factKeyOf = (fact: VisualFact) => factKeys.keyOf(fact)
const removeFact = (profile: VisualProfile, fact: VisualFact) => {
  const index = profile.data.facts.indexOf(fact)
  if (index >= 0) {
    profile.data.facts.splice(index, 1)
  }
}

const reset = () => {
  const cloned = cloneVisualProfiles(props.profiles)
  factKeys.assignProfiles(cloned)
  drafts.value = cloned
  baselineProfiles.value = cloneVisualProfiles(cloned)
}

watch(() => props.profiles, reset, { immediate: true })
watch(dirty, (value) => emit('dirty', value))

const save = async () => {
  if (saving.value || props.disabled || !dirty.value || !(await props.confirmReplacement())) return
  saving.value = true
  emit('busy', true)
  // 逐条保存后保留成功修订；遇到冲突不会再次使用过期修订提交。
  try {
    for (let index = 0; index < drafts.value.length; index += 1) {
      const profile = drafts.value[index]!
      const original = baselineProfiles.value[index]
      if (original && isVisualProfileEqual(profile, original)) continue
      const updated = await updateVisualProfile(profile)
      factKeys.assignProfiles([updated])
      drafts.value[index] = updated
      // 逐条成功即刷新该条基线，避免后续条目冲突重试时重复提交已保存修订。
      baselineProfiles.value[index] = cloneVisualProfile(updated)
    }
    emit('updated', cloneVisualProfiles(drafts.value))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.visual.saveFailed')))
  } finally {
    saving.value = false
    emit('busy', false)
  }
}
</script>

<template>
  <el-collapse v-if="profiles.length" class="visual-profile-editor">
    <el-collapse-item name="visual-summary" :title="t('referenceLibrary.visual.title')">
      <p class="visual-help">{{ t('referenceLibrary.visual.help') }}</p>
      <section v-for="profile in drafts" :key="profile.id" class="visual-profile">
        <strong class="visual-profile__heading tabular">
          {{ t(`referenceLibrary.visual.kinds.${profile.kind}`) }} ·
          {{ t('referenceLibrary.visual.revision', { revision: profile.revision }) }}
        </strong>
        <div
          v-for="fact in profile.data.facts"
          :key="factKeyOf(fact)"
          class="visual-fact"
        >
          <div class="visual-fact-heading">
            <span>
              {{ fact.attribute }}
              <span v-if="fact.must_keep"> · {{ t('referenceLibrary.visual.mustKeep') }}</span>
            </span>
            <el-select
              v-model="fact.polarity"
              :disabled="disabled || saving"
              :aria-label="t('referenceLibrary.visual.polarity')"
            >
              <el-option value="required" :label="t('referenceLibrary.visual.required')" />
              <el-option value="forbidden" :label="t('referenceLibrary.visual.forbidden')" />
            </el-select>
            <el-button
              link
              type="danger"
              :disabled="disabled || saving"
              @click="removeFact(profile, fact)"
            >
              {{ t('referenceLibrary.visual.remove') }}
            </el-button>
          </div>
          <p class="visual-source">
            {{ sourceLabel(fact.source_field) }}{{ colonSeparator }}{{ fact.source_excerpt }}
          </p>
          <el-select
            v-if="fact.options.length > 1"
            v-model="fact.selected"
            :disabled="disabled || saving"
            :aria-label="t('referenceLibrary.visual.choice')"
          >
            <el-option
              v-for="(option, optionIndex) in fact.options"
              :key="optionIndex"
              :value="optionIndex"
              :label="option.natural"
            />
          </el-select>
          <p v-if="fact.options.length > 1" class="visual-help">
            {{ t('referenceLibrary.visual.defaultChoice', { value: fact.options[fact.default_index]?.natural }) }}
          </p>
          <span class="visual-help">{{ t('referenceLibrary.visual.description') }}</span>
          <el-input
            v-model="fact.options[fact.selected]!.natural"
            type="textarea"
            :rows="2"
            :disabled="disabled || saving"
            :aria-label="t('referenceLibrary.visual.description')"
          />
          <span class="visual-help">{{ t('referenceLibrary.visual.tags') }}</span>
          <el-input
            :model-value="fact.options[fact.selected]!.tags.join(', ')"
            :disabled="disabled || saving"
            :aria-label="t('referenceLibrary.visual.tags')"
            @update:model-value="
              (value: string) =>
                (fact.options[fact.selected]!.tags = value
                  .split(',')
                  .map((tag: string) => tag.trim())
                  .filter(Boolean))
            "
          />
          <el-select
            v-model="fact.views"
            multiple
            :disabled="disabled || saving"
            :aria-label="t('referenceLibrary.visual.views')"
          >
            <el-option
              v-for="view in viewsForProfileKind(profile.kind)"
              :key="view"
              :value="view"
              :label="t(`visualSettings.roleLabels.${view}`)"
            />
          </el-select>
        </div>
      </section>
      <div class="visual-actions">
        <el-button :disabled="!dirty || disabled || saving" @click="reset">
          {{ t('referenceLibrary.visual.reset') }}
        </el-button>
        <el-button type="primary" :disabled="!dirty || disabled" :loading="saving" @click="save">
          {{ t('referenceLibrary.visual.save') }}
        </el-button>
      </div>
      <p v-if="dirty" class="visual-help">{{ t('referenceLibrary.visual.unsaved') }}</p>
    </el-collapse-item>
  </el-collapse>
</template>

<style scoped>
.visual-profile-editor {
  margin: 0;
}

.visual-help,
.visual-source {
  font-size: 13px;
  line-height: 1.55;
  color: var(--c-ink-muted);
  overflow-wrap: anywhere;
}

.visual-profile {
  margin: 12px 0;
}

.visual-profile__heading {
  display: block;
  margin-bottom: 8px;
  color: var(--c-ink-primary);
  font-size: 13px;
}

.visual-fact {
  display: grid;
  gap: 8px;
  padding: 12px;
  margin: 10px 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.visual-fact-heading {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}

.visual-fact-heading .el-select {
  width: 140px;
}

.visual-source,
.visual-help {
  margin: 0 0 6px;
}

.visual-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}

.visual-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
</style>
