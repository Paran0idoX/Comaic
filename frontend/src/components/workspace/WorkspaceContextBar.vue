<script setup lang="ts">
import { ArrowRight } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useRouter, type RouteLocationRaw } from 'vue-router'

// 单行工作台上下文栏：承载当前工序上下文选择与核心动作，不重复展示项目名，右侧可选挂「前往下一工序」交接按钮。
const props = withDefaults(
  defineProps<{
    nextLabel?: string
    nextTo?: RouteLocationRaw | null
    nextDisabled?: boolean
    nextHint?: string
    ariaLabel?: string
    sticky?: boolean
  }>(),
  {
    nextLabel: undefined,
    nextTo: null,
    nextDisabled: false,
    nextHint: undefined,
    ariaLabel: undefined,
    sticky: false,
  },
)

const emit = defineEmits<{
  next: []
}>()

const router = useRouter()

const hasHandoff = computed(() => Boolean(props.nextLabel?.trim()))

const handleNext = async () => {
  if (props.nextDisabled) return
  emit('next')
  if (props.nextTo) {
    await router.push(props.nextTo)
  }
}
</script>

<template>
  <section
    class="workspace-context-bar workspace-bar"
    :class="{ 'workspace-context-bar--sticky': sticky }"
    :aria-label="ariaLabel"
  >
    <div class="workspace-context-bar__main">
      <slot />
    </div>

    <div v-if="$slots.meta" class="workspace-context-bar__meta">
      <slot name="meta" />
    </div>

    <div v-if="$slots.actions || $slots.handoff || hasHandoff" class="workspace-context-bar__right">
      <slot name="actions" />
      <slot name="handoff">
        <el-button
          v-if="hasHandoff"
          class="workspace-context-bar__handoff"
          :disabled="nextDisabled"
          :title="nextHint"
          @click="handleNext"
        >
          <span>{{ nextLabel }}</span>
          <el-icon class="workspace-context-bar__handoff-icon" aria-hidden="true">
            <ArrowRight />
          </el-icon>
        </el-button>
      </slot>
    </div>
  </section>
</template>

<style scoped>
.workspace-context-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  min-width: 0;
}

.workspace-context-bar--sticky {
  position: sticky;
  top: calc(var(--topbar-height) + 8px);
  z-index: 9;
}

.workspace-context-bar__main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  flex: 1 1 280px;
  min-width: 0;
}

.workspace-context-bar__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.workspace-context-bar__right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
  min-width: 0;
}

.workspace-context-bar__right :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* 工序交接按钮使用克制浅蓝面，不占用每页至多 1 处的 AI 生成渐变预算。 */
.workspace-context-bar__handoff {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 500;
}

.workspace-context-bar__handoff:hover:not(:disabled),
.workspace-context-bar__handoff:focus-visible:not(:disabled) {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent-hover);
}

.workspace-context-bar__handoff:disabled,
.workspace-context-bar__handoff.is-disabled {
  border-color: var(--c-border);
  background: var(--c-disabled-bg);
  color: var(--c-disabled-fg);
}

.workspace-context-bar__handoff-icon {
  margin-left: 4px;
  font-size: 14px;
}

@media (max-width: 767.98px) {
  .workspace-context-bar {
    padding: 10px 12px;
  }

  .workspace-context-bar__right {
    width: 100%;
    margin-left: 0;
    justify-content: flex-end;
  }
}
</style>
