<script setup lang="ts">
import { ArrowLeft } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { resolveReturnToLocation } from '@/components/layout/shellNavigation'

// 设置页顶部返回栏：安全解析 return_to 查询参数，仅在存在合法工作台来源或回退路由时渲染。
const props = withDefaults(
  defineProps<{
    returnTo?: string | null
    fallbackTo?: RouteLocationRaw | null
    hint?: string
  }>(),
  {
    returnTo: undefined,
    fallbackTo: null,
    hint: undefined,
  },
)

const emit = defineEmits<{
  return: [target: RouteLocationRaw]
}>()

const route = useRoute()
const router = useRouter()
const { t } = useI18n()

const resolvedFromQuery = computed(() =>
  resolveReturnToLocation(props.returnTo !== undefined ? props.returnTo : route.query.return_to),
)

const targetLocation = computed<RouteLocationRaw | null>(() => {
  if (resolvedFromQuery.value) {
    return resolvedFromQuery.value.fullPath
  }
  return props.fallbackTo ?? null
})

const actionLabel = computed(() => {
  if (resolvedFromQuery.value) {
    return t('returnBar.backToNamed', { name: t(resolvedFromQuery.value.titleKey) })
  }
  return t('returnBar.backToWorkspace')
})

const hintText = computed(() => props.hint?.trim() || t('returnBar.hint'))

const isNavigationAborted = (result: unknown): boolean =>
  Boolean(result && typeof result === 'object' && 'type' in result && 'from' in result && 'to' in result)

const handleReturn = async () => {
  if (!targetLocation.value) return
  const target = targetLocation.value
  const result = await router.push(target)
  if (!isNavigationAborted(result)) {
    emit('return', target)
  }
}
</script>

<template>
  <nav v-if="targetLocation" class="return-bar sheet" :aria-label="actionLabel">
    <el-button class="return-bar__btn" size="small" :icon="ArrowLeft" @click="handleReturn">
      {{ actionLabel }}
    </el-button>
    <span class="return-bar__hint">{{ hintText }}</span>
  </nav>
</template>

<style scoped>
.return-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  min-height: 44px;
  padding: 6px 14px;
  background: var(--c-accent-soft);
  border-color: var(--c-accent-border);
}

.return-bar__btn {
  border-color: var(--c-accent-border);
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-weight: 500;
}

.return-bar__btn:hover,
.return-bar__btn:focus-visible {
  border-color: var(--c-accent);
  background: var(--c-surface);
  color: var(--c-accent-hover);
}

.return-bar__hint {
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.4;
}
</style>
