<script setup lang="ts">
import { Document, Folder, FolderOpened, Search } from '@element-plus/icons-vue'
import { ElMessage, type TreeInstance } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import {
  listLLMConfigs,
  listModelSystemPrompts,
  listSystemPrompts,
  updateModelSystemPrompt,
  updateSystemPrompt,
  type SystemPrompt,
} from '@/api/settings'

import SystemPromptEditor from './SystemPromptEditor.vue'

export type PromptNode = {
  id: string
  label: string
  path: string[]
  children?: PromptNode[]
  item?: SystemPrompt
  configId?: number
}

const emit = defineEmits<{
  'dirty-change': [dirty: boolean, count: number]
}>()

const { t } = useI18n()
const loading = ref(false)
const loaded = ref(false)
const tasks = ref<SystemPrompt[]>([])
const modelGroups = ref<{ id: number; name: string; prompts: SystemPrompt[] }[]>([])
const tree = ref<TreeInstance>()
const treeScrollRef = ref<HTMLElement | null>(null)
const search = ref('')
const customOnly = ref(false)
const selectedId = ref('task-outline_conversation')
// 草稿按节点保留，切换树节点和折叠目录不会丢失正在编辑的内容。
const drafts = ref<Record<string, string>>({})
const pending = ref(new Set<string>())
const taskGroups = [
  { key: 'outline', items: ['outline_conversation', 'outline_update', 'outline_character'] },
  { key: 'script', items: ['script_planning', 'script_writer', 'script_supervisor'] },
  { key: 'reference', items: ['reference_prompt'] },
  { key: 'shot', items: ['shot_planner'] },
]

const treeData = computed<PromptNode[]>(() => [
  {
    id: 'models',
    label: t('systemPrompts.models'),
    path: [],
    children: modelGroups.value.map((group) => ({
      id: `api-${group.id}`,
      label: group.name,
      path: [t('systemPrompts.models')],
      children: group.prompts.map((item) => ({
        id: `model-${group.id}-${item.key}`,
        label: item.key,
        path: [t('systemPrompts.models'), group.name],
        item,
        configId: group.id,
      })),
    })),
  },
  {
    id: 'tasks',
    label: t('systemPrompts.tasks'),
    path: [],
    children: taskGroups.map((group) => ({
      id: group.key,
      label: t(`systemPrompts.groups.${group.key}`),
      path: [t('systemPrompts.tasks')],
      children: tasks.value
        .filter((item) => group.items.includes(item.key))
        .map((item) => ({
          id: `task-${item.key}`,
          label: t(`systemPrompts.labels.${item.key}`),
          path: [t('systemPrompts.tasks'), t(`systemPrompts.groups.${group.key}`)],
          item,
        })),
    })),
  },
])

const flatten = (nodes: PromptNode[]): PromptNode[] =>
  nodes.flatMap((node) => [node, ...flatten(node.children ?? [])])

/** 递归统计目录节点下的真实提示词叶子总数，避免父分组显示子目录个数造成口径冲突。 */
const countLeafPrompts = (node: PromptNode): number => {
  if (node.item) return 1
  if (!node.children?.length) return 0
  return node.children.reduce((total, child) => total + countLeafPrompts(child), 0)
}

const allNodes = computed(() => flatten(treeData.value))
const selected = computed(() => allNodes.value.find((node) => node.id === selectedId.value && node.item))
const promptCount = computed(() => allNodes.value.filter((node) => node.item).length)
const overriddenCount = computed(
  () => allNodes.value.filter((node) => node.item?.is_overridden).length,
)
const expandedKeys = computed(() => [
  'models',
  'tasks',
  'outline',
  'script',
  'reference',
  'shot',
  ...modelGroups.value.map((group) => `api-${group.id}`),
])

const isDirty = (node: PromptNode) =>
  Boolean(node.item && drafts.value[node.id] !== undefined && drafts.value[node.id] !== node.item.content)

const dirtyNodes = computed(() => allNodes.value.filter((node) => isDirty(node)))
const dirtyCount = computed(() => dirtyNodes.value.length)
const hasDirty = computed(() => dirtyCount.value > 0)

const visibleTreeData = computed(() => {
  const query = search.value.trim().toLowerCase()
  const onlyCustom = customOnly.value
  if (!query && !onlyCustom) return treeData.value
  // 直接筛选目录数据并保留父级，避免快速搜索/清空时异步树过滤留下隐藏节点。
  const filter = (nodes: PromptNode[]): PromptNode[] =>
    nodes.flatMap((node) => {
      if (node.item) {
        const matchesCustom = !onlyCustom || node.item.is_overridden || isDirty(node)
        const matchesQuery =
          !query || [...node.path, node.label].join(' ').toLowerCase().includes(query)
        return matchesCustom && matchesQuery ? [node] : []
      }
      const children = filter(node.children ?? [])
      return children.length ? [{ ...node, children }] : []
    })
  return filter(treeData.value)
})

const visibleAllNodes = computed(() => flatten(visibleTreeData.value))

const findNodeById = (id: string | null | undefined): PromptNode | undefined =>
  id ? allNodes.value.find((node) => node.id === id) : undefined

const syncTreeTabIndex = (preferredKey?: string | null) => {
  const container = treeScrollRef.value
  if (!container) return
  const items = Array.from(container.querySelectorAll<HTMLElement>('.el-tree-node[role="treeitem"]'))
  if (items.length === 0) return
  const activeKey = preferredKey ?? selectedId.value
  const target =
    (activeKey ? items.find((el) => el.dataset.key === activeKey) : undefined) ?? items[0]
  for (const item of items) {
    item.setAttribute('tabindex', item === target ? '0' : '-1')
  }
}

const syncCurrentTreeNode = async () => {
  await nextTick()
  const isSelectedVisible =
    Boolean(selectedId.value) && visibleAllNodes.value.some((node) => node.id === selectedId.value)
  if (isSelectedVisible) {
    tree.value?.setCurrentKey(selectedId.value)
  }
  syncTreeTabIndex(isSelectedVisible ? selectedId.value : null)
}

const load = async () => {
  loading.value = true
  try {
    const [taskPrompts, configs] = await Promise.all([listSystemPrompts(), listLLMConfigs()])
    modelGroups.value = await Promise.all(
      configs.items.map(async (config) => ({
        id: config.id,
        name: config.name,
        prompts: await listModelSystemPrompts(config.id),
      })),
    )
    tasks.value = taskPrompts
    loaded.value = true
    if (!selected.value) selectedId.value = allNodes.value.find((node) => node.item)?.id ?? ''
    void syncCurrentTreeNode()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('systemPrompts.loadFailed')))
  } finally {
    loading.value = false
  }
}

const toggleAll = (expand: boolean) => {
  allNodes.value
    .filter((node) => node.children)
    .forEach((node) => {
      const current = tree.value?.getNode(node.id)
      if (expand) current?.expand()
      else current?.collapse()
    })
}

const selectNode = (node: PromptNode | null | undefined) => {
  if (node?.item) {
    selectedId.value = node.id
  }
}

// 绑定 @current-change，并在焦点/键盘操作时同步 current node：
// Element Plus el-tree 的 ArrowUp/ArrowDown 只移动焦点而不自动触发 current-change，Enter/Space 在无复选框时也会忽略。
const handleCurrentChange = (node: PromptNode | null) => {
  selectNode(node)
}

const resolveTreeItemFromEvent = (event: Event): HTMLElement | null => {
  const target = event.target as HTMLElement | null
  if (!target || typeof target.closest !== 'function') return null
  return target.closest<HTMLElement>('.el-tree-node[role="treeitem"]')
}

const handleTreeFocusIn = (event: FocusEvent) => {
  const itemEl = resolveTreeItemFromEvent(event)
  const key = itemEl?.dataset.key
  if (!key) return
  syncTreeTabIndex(key)
  const node = findNodeById(key)
  if (node?.item) {
    if (tree.value && typeof tree.value.setCurrentKey === 'function') {
      tree.value.setCurrentKey(node.id)
    }
    selectNode(node)
  }
}

const handleTreeKeydown = (event: KeyboardEvent) => {
  if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
    // el-tree 内部 useKeydown 先执行并移动 document.activeElement；冒泡到容器后按新焦点同步 current node。
    const activeEl =
      typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null
    const focusedItem = activeEl?.closest?.<HTMLElement>('.el-tree-node[role="treeitem"]')
    const focusedKey = focusedItem?.dataset.key
    if (focusedKey) {
      syncTreeTabIndex(focusedKey)
      const focusedNode = findNodeById(focusedKey)
      if (focusedNode?.item) {
        if (tree.value && typeof tree.value.setCurrentKey === 'function') {
          tree.value.setCurrentKey(focusedNode.id)
        }
        selectNode(focusedNode)
      }
    }
    return
  }
  if (event.key !== 'Enter' && event.key !== ' ') return
  const itemEl = resolveTreeItemFromEvent(event)
  const key = itemEl?.dataset.key
  if (!key) return
  const node = findNodeById(key)
  if (!node) return
  event.preventDefault()
  if (node.item) {
    if (tree.value && typeof tree.value.setCurrentKey === 'function') {
      tree.value.setCurrentKey(node.id)
    }
    selectNode(node)
    return
  }
  if (node.children) {
    const treeNode = tree.value?.getNode(node.id)
    if (treeNode) {
      if (treeNode.expanded) treeNode.collapse()
      else treeNode.expand()
    }
  }
}

const saved = ({ nodeId, item }: { nodeId: string; item: SystemPrompt }) => {
  const node = allNodes.value.find((entry) => entry.id === nodeId)
  const items =
    node?.configId === undefined
      ? tasks.value
      : modelGroups.value.find((group) => group.id === node.configId)?.prompts
  const index = items?.findIndex((value) => value.key === item.key) ?? -1
  if (items && index >= 0) items[index] = item
  drafts.value[nodeId] = item.content
}

const setBusy = ({ nodeId, busy }: { nodeId: string; busy: boolean }) => {
  if (busy) pending.value.add(nodeId)
  else pending.value.delete(nodeId)
}

const discardAll = () => {
  drafts.value = {}
}

const saveAll = async (): Promise<boolean> => {
  const targets = [...dirtyNodes.value]
  if (targets.length === 0) return true
  let allSucceeded = true
  for (const node of targets) {
    const item = node.item
    if (!item) continue
    const draft = drafts.value[node.id] ?? item.content
    if (node.configId === undefined && !draft.trim()) {
      selectedId.value = node.id
      void syncCurrentTreeNode()
      ElMessage.warning(t('systemPrompts.saveFailed'))
      allSucceeded = false
      continue
    }
    setBusy({ nodeId: node.id, busy: true })
    try {
      const updated =
        node.configId === undefined
          ? await updateSystemPrompt(item.key, draft)
          : await updateModelSystemPrompt(node.configId, item.key, draft)
      saved({ nodeId: node.id, item: updated })
    } catch (error) {
      ElMessage.error(apiErrorMessage(error, t, t('systemPrompts.saveFailed')))
      allSucceeded = false
    } finally {
      setBusy({ nodeId: node.id, busy: false })
    }
  }
  if (allSucceeded) {
    ElMessage.success(t('systemPrompts.saved'))
  }
  return allSucceeded
}

watch(
  [hasDirty, dirtyCount],
  ([dirty, count]) => {
    emit('dirty-change', dirty, count)
  },
  { immediate: true },
)

watch(
  [visibleTreeData, selectedId],
  () => {
    if (loaded.value) {
      void syncCurrentTreeNode()
    }
  },
)

onMounted(load)

onBeforeUnmount(() => {
  emit('dirty-change', false, 0)
})

defineExpose({
  isDirty: hasDirty,
  dirtyCount,
  saveAll,
  discardAll,
})
</script>

<template>
  <section v-loading="loading" class="sheet prompt-manager">
    <header class="prompt-manager__header">
      <div class="prompt-manager__heading">
        <div class="prompt-manager__title-row">
          <h2>{{ t('systemPrompts.title') }}</h2>
          <span v-if="promptCount > 0" class="count-pill tabular">
            {{ t('systemPrompts.count', { count: promptCount }, promptCount) }}
          </span>
          <span v-if="overriddenCount > 0" class="prompt-manager__custom-pill tabular">
            {{ t('systemPrompts.customCount', { count: overriddenCount }, overriddenCount) }}
          </span>
        </div>
      </div>
    </header>
    <el-button v-if="!loaded && !loading" class="prompt-manager__retry" @click="load">
      {{ t('systemPrompts.retry') }}
    </el-button>
    <div v-if="loaded" class="prompt-manager__layout">
      <aside class="prompt-manager__navigator" :aria-label="t('systemPrompts.directory')">
        <el-input
          v-model="search"
          clearable
          :prefix-icon="Search"
          :placeholder="t('systemPrompts.search')"
          :aria-label="t('systemPrompts.search')"
        />
        <div class="prompt-manager__tree-toolbar">
          <button
            type="button"
            class="prompt-manager__filter-chip"
            :class="{ 'is-active': customOnly }"
            :aria-pressed="customOnly"
            @click="customOnly = !customOnly"
          >
            {{ t('systemPrompts.customOnly') }}
          </button>
          <div class="prompt-manager__tree-controls">
            <button
              type="button"
              class="prompt-manager__tree-btn"
              @click="toggleAll(true)"
            >
              {{ t('systemPrompts.expandAll') }}
            </button>
            <button
              type="button"
              class="prompt-manager__tree-btn"
              @click="toggleAll(false)"
            >
              {{ t('systemPrompts.collapseAll') }}
            </button>
          </div>
        </div>
        <div
          ref="treeScrollRef"
          class="prompt-manager__tree-scroll"
          @focusin="handleTreeFocusIn"
          @keydown="handleTreeKeydown"
        >
          <el-tree
            ref="tree"
            :data="visibleTreeData"
            node-key="id"
            highlight-current
            :current-node-key="selectedId"
            :default-expanded-keys="expandedKeys"
            :indent="14"
            :empty-text="t('systemPrompts.noResults')"
            @node-click="selectNode"
            @current-change="handleCurrentChange"
          >
            <template #default="{ node, data }">
              <span class="prompt-manager__node" :title="data.label">
                <el-icon class="prompt-manager__node-icon" aria-hidden="true">
                  <Document v-if="data.item" />
                  <FolderOpened v-else-if="node.expanded" />
                  <Folder v-else />
                </el-icon>
                <span class="prompt-manager__node-label">{{ data.label }}</span>
                <span
                  v-if="isDirty(data)"
                  class="prompt-manager__dot prompt-manager__dot--dirty"
                  :title="t('systemPrompts.unsaved')"
                />
                <span
                  v-else-if="data.item?.is_overridden"
                  class="prompt-manager__dot"
                  :title="t('systemPrompts.custom')"
                />
                <span
                  v-else-if="data.children && countLeafPrompts(data) > 0"
                  class="count-pill prompt-manager__node-count tabular"
                >
                  {{ countLeafPrompts(data) }}
                </span>
              </span>
            </template>
          </el-tree>
        </div>
        <div class="prompt-manager__nav-note">
          <span class="prompt-manager__dot" aria-hidden="true" />
          <span>{{ t('systemPrompts.customLegend') }}</span>
        </div>
      </aside>
      <SystemPromptEditor
        v-if="selected?.item"
        :key="selected.id"
        :node-id="selected.id"
        :item="selected.item"
        :title="selected.label"
        :path="selected.path"
        :config-id="selected.configId"
        :draft="drafts[selected.id] ?? selected.item.content"
        :saving="pending.has(selected.id)"
        @change="drafts[$event.nodeId] = $event.value"
        @saved="saved"
        @busy="setBusy"
      />
    </div>
  </section>
</template>

<style scoped>
.prompt-manager {
  min-width: 0;
  overflow: hidden;
}

.prompt-manager__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 18px 24px;
  border-bottom: 1px solid var(--c-border);
}

.prompt-manager__heading {
  min-width: 0;
}

.prompt-manager__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.prompt-manager__custom-pill {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-pill);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-size: 11.5px;
  font-weight: 600;
}

.prompt-manager__filter-chip {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
  padding: 2px 9px;
  cursor: pointer;
}

.prompt-manager__filter-chip:hover {
  border-color: var(--c-border-strong);
  color: var(--c-ink-primary);
}

.prompt-manager__filter-chip.is-active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.prompt-manager__heading h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.prompt-manager__heading p {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.prompt-manager__layout {
  display: grid;
  grid-template-columns: 272px minmax(0, 1fr);
  height: clamp(580px, calc(100dvh - 240px), 840px);
}

.prompt-manager__navigator {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  min-width: 0;
  padding: 16px 12px;
  background: var(--c-surface-subtle);
  border-right: 1px solid var(--c-border);
}

.prompt-manager__navigator > :deep(.el-input) {
  width: auto;
  margin: 0 4px;
}

.prompt-manager__tree-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-left: 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--c-ink-secondary);
}

.prompt-manager__tree-controls {
  display: flex;
  align-items: center;
  gap: 4px;
}

.prompt-manager__tree-btn {
  padding: 2px 6px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.4;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.prompt-manager__tree-btn:hover {
  border-color: var(--c-border);
  background: var(--c-surface);
  color: var(--c-ink-primary);
}

.prompt-manager__tree-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
}

.prompt-manager__tree-scroll :deep(.el-tree) {
  background: transparent;
  color: var(--c-ink-primary);
  --el-tree-node-hover-bg-color: var(--c-surface-hover);
}

.prompt-manager__tree-scroll :deep(.el-tree-node__content) {
  height: 36px;
  margin: 2px 0;
  border-radius: var(--radius-sm);
  padding-right: 8px;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.prompt-manager__tree-scroll :deep(.el-tree-node.is-current > .el-tree-node__content) {
  color: var(--c-accent-text);
  background: var(--c-accent-soft);
  font-weight: 600;
}

.prompt-manager__tree-scroll :deep(.el-tree-node__expand-icon) {
  color: var(--c-ink-secondary);
}

.prompt-manager__node {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  min-width: 0;
  padding-right: 10px;
}

.prompt-manager__node-icon {
  flex-shrink: 0;
  color: var(--c-ink-muted);
  font-size: 14px;
}

.prompt-manager__tree-scroll :deep(.el-tree-node.is-current) .prompt-manager__node-icon {
  color: var(--c-accent-text);
}

.prompt-manager__node-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.prompt-manager__node-count {
  margin-left: auto;
  background: var(--c-surface);
  color: var(--c-ink-secondary);
}

.prompt-manager__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--c-accent);
  flex-shrink: 0;
  margin-left: auto;
}

.prompt-manager__dot--dirty {
  background: var(--c-job-suspended-fg);
}

.prompt-manager__nav-note {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 8px 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  border-top: 1px solid var(--c-border);
}

.prompt-manager__nav-note .prompt-manager__dot {
  margin-left: 0;
}

.prompt-manager__retry {
  margin: 20px 24px;
}

@media (max-width: 1023.98px) {
  .prompt-manager__layout {
    grid-template-columns: 220px minmax(0, 1fr);
  }
}

@media (max-width: 767.98px) {
  .prompt-manager__header {
    padding: 16px;
    align-items: flex-start;
  }

  .prompt-manager__layout {
    grid-template-columns: minmax(0, 1fr);
    height: auto;
  }

  .prompt-manager__navigator {
    height: 260px;
    gap: 10px;
    padding: 12px;
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }

  .prompt-manager__nav-note {
    display: none;
  }
}
</style>
