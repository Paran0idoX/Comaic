<script setup lang="ts">
import { ArrowRight, Document, FolderAdd, InfoFilled, Key, Picture } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { buildSettingsTabLocation } from '@/components/layout/shellNavigation'

export type EmptyGuidanceKind =
  | 'missing-llm'
  | 'missing-image-tool'
  | 'missing-project'
  | 'missing-outline'
  | 'missing-script'
  | 'custom'

// 空态前置诊断卡片：缺 LLM 直链 /settings?tab=api，缺生图工具直链 /settings?tab=image-tools，均携带 return_to 返回原工作台。
const props = withDefaults(
  defineProps<{
    kind?: EmptyGuidanceKind
    title?: string
    description?: string
    actionLabel?: string
    actionTo?: RouteLocationRaw | null
    secondaryActionLabel?: string
    secondaryActionTo?: RouteLocationRaw | null
    compact?: boolean
  }>(),
  {
    kind: 'custom',
    title: undefined,
    description: undefined,
    actionLabel: undefined,
    actionTo: undefined,
    secondaryActionLabel: undefined,
    secondaryActionTo: null,
    compact: false,
  },
)

const emit = defineEmits<{
  action: []
  secondaryAction: []
}>()

const route = useRoute()
const router = useRouter()
const { t } = useI18n()

const presetKey = computed<string | null>(() => {
  switch (props.kind) {
    case 'missing-llm':
      return 'emptyGuidance.missingLlm'
    case 'missing-image-tool':
      return 'emptyGuidance.missingImageTool'
    case 'missing-project':
      return 'emptyGuidance.missingProject'
    case 'missing-outline':
      return 'emptyGuidance.missingOutline'
    case 'missing-script':
      return 'emptyGuidance.missingScript'
    default:
      return null
  }
})

const iconComponent = computed(() => {
  switch (props.kind) {
    case 'missing-llm':
      return Key
    case 'missing-image-tool':
      return Picture
    case 'missing-project':
      return FolderAdd
    case 'missing-outline':
    case 'missing-script':
      return Document
    default:
      return InfoFilled
  }
})

const resolvedTitle = computed(
  () => props.title?.trim() || (presetKey.value ? t(`${presetKey.value}.title`) : ''),
)

const resolvedDescription = computed(
  () => props.description?.trim() || (presetKey.value ? t(`${presetKey.value}.description`) : ''),
)

const resolvedActionLabel = computed(
  () => props.actionLabel?.trim() || (presetKey.value ? t(`${presetKey.value}.action`) : ''),
)

const resolvedActionTo = computed<RouteLocationRaw | null>(() => {
  if (props.actionTo !== undefined) return props.actionTo
  if (props.kind === 'missing-llm') {
    return buildSettingsTabLocation('api', route.path, route.fullPath, route.query.return_to)
  }
  if (props.kind === 'missing-image-tool') {
    return buildSettingsTabLocation('image-tools', route.path, route.fullPath, route.query.return_to)
  }
  const rawProjectId = Array.isArray(route.query.project_id)
    ? route.query.project_id[0]
    : route.query.project_id
  const projectQuery = rawProjectId ? { project_id: rawProjectId } : undefined
  if (props.kind === 'missing-outline') {
    return { path: '/outline', query: projectQuery }
  }
  if (props.kind === 'missing-script') {
    return { path: '/scripts', query: projectQuery }
  }
  return null
})

const handleAction = async () => {
  emit('action')
  if (resolvedActionTo.value) {
    await router.push(resolvedActionTo.value)
  }
}

const handleSecondaryAction = async () => {
  emit('secondaryAction')
  if (props.secondaryActionTo) {
    await router.push(props.secondaryActionTo)
  }
}
</script>

<template>
  <section class="empty-guidance sheet" :class="{ 'empty-guidance--compact': compact }">
    <div class="empty-guidance__icon" aria-hidden="true">
      <slot name="icon">
        <el-icon><component :is="iconComponent" /></el-icon>
      </slot>
    </div>

    <div class="empty-guidance__copy">
      <h2 v-if="resolvedTitle" class="empty-guidance__title">{{ resolvedTitle }}</h2>
      <p v-if="resolvedDescription" class="empty-guidance__description">{{ resolvedDescription }}</p>
    </div>

    <div v-if="resolvedActionLabel || secondaryActionLabel || $slots.actions" class="empty-guidance__actions">
      <el-button v-if="resolvedActionLabel" type="primary" @click="handleAction">
        <span>{{ resolvedActionLabel }}</span>
        <el-icon v-if="resolvedActionTo" class="empty-guidance__arrow" aria-hidden="true">
          <ArrowRight />
        </el-icon>
      </el-button>
      <el-button v-if="secondaryActionLabel" plain @click="handleSecondaryAction">
        {{ secondaryActionLabel }}
      </el-button>
      <slot name="actions" />
    </div>
  </section>
</template>

<style scoped>
.empty-guidance {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  min-width: 0;
  padding: 28px 24px;
  text-align: center;
}

.empty-guidance--compact {
  padding: 20px 18px;
  gap: 10px;
}

.empty-guidance__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-pill);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-size: 20px;
}

.empty-guidance__copy {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  max-width: 52ch;
  min-width: 0;
}

.empty-guidance__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.empty-guidance__description {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.empty-guidance__actions {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 2px;
}

.empty-guidance__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.empty-guidance__arrow {
  margin-left: 4px;
  font-size: 14px;
}
</style>
