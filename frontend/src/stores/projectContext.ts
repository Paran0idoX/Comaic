import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { listProjects, type Project } from '@/api/projects'

const STORAGE_KEY = 'comaic-selected-project-id'
const SCRIPT_TASK_STORAGE_KEY = 'comaic-project-script-task-ids'

const parsePositiveId = (value: unknown): number | null => {
  if (typeof value !== 'number' && typeof value !== 'string') return null
  const parsed = Number(value)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null
}

const readSavedProjectId = (): number | null => {
  try {
    if (typeof localStorage === 'undefined') return null
    return parsePositiveId(localStorage.getItem(STORAGE_KEY))
  } catch {
    return null
  }
}

const readSavedScriptTasks = (): Record<number, number> => {
  try {
    if (typeof localStorage === 'undefined') return {}
    const raw = localStorage.getItem(SCRIPT_TASK_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const next: Record<number, number> = {}
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      const projectId = parsePositiveId(key)
      const scriptTaskId = parsePositiveId(value)
      if (projectId !== null && scriptTaskId !== null) {
        next[projectId] = scriptTaskId
      }
    }
    return next
  } catch {
    return {}
  }
}

const writeSavedScriptTasks = (map: Record<number, number>) => {
  try {
    if (typeof localStorage === 'undefined') return
    if (Object.keys(map).length === 0) {
      localStorage.removeItem(SCRIPT_TASK_STORAGE_KEY)
      return
    }
    localStorage.setItem(SCRIPT_TASK_STORAGE_KEY, JSON.stringify(map))
  } catch {
    // 浏览器禁用本地存储时降级为内存态，不中断主流程。
  }
}

/**
 * 在各工作台之间共享当前项目与各项目最近操作的脚本任务 ID，
 * 避免切页后回退到项目列表或脚本列表第一项。
 * 本地持久化只保存主键 ID，不保存任何项目内容或敏感配置。
 */
export const useProjectContextStore = defineStore('projectContext', () => {
  const selectedProjectId = ref<number | null>(readSavedProjectId())
  const scriptTaskByProject = ref<Record<number, number>>(readSavedScriptTasks())
  const projects = ref<Project[]>([])
  const loadingProjects = ref(false)
  let refreshPromise: Promise<void> | null = null

  const getLastScriptTaskId = (projectId: number | null | undefined): number | null => {
    const validProjectId = parsePositiveId(projectId)
    if (validProjectId === null) return null
    return parsePositiveId(scriptTaskByProject.value[validProjectId])
  }

  const clearLastScriptTaskId = (projectId: number | null | undefined) => {
    const validProjectId = parsePositiveId(projectId)
    if (validProjectId === null) return
    if (!(validProjectId in scriptTaskByProject.value)) return
    const next = { ...scriptTaskByProject.value }
    delete next[validProjectId]
    scriptTaskByProject.value = next
  }

  const setLastScriptTaskId = (
    projectId: number | null | undefined,
    scriptTaskId: number | null | undefined,
  ) => {
    const validProjectId = parsePositiveId(projectId)
    if (validProjectId === null) return
    if (scriptTaskId === null || scriptTaskId === undefined) {
      clearLastScriptTaskId(validProjectId)
      return
    }
    const validTaskId = parsePositiveId(scriptTaskId)
    if (validTaskId === null) return
    if (scriptTaskByProject.value[validProjectId] === validTaskId) return
    scriptTaskByProject.value = {
      ...scriptTaskByProject.value,
      [validProjectId]: validTaskId,
    }
  }

  /** 按最新项目列表清理已删除项目的脚本上下文残留。 */
  const pruneRemovedProjects = (validIds: Iterable<number>) => {
    const validSet = new Set<number>()
    for (const id of validIds) {
      const validId = parsePositiveId(id)
      if (validId !== null) validSet.add(validId)
    }
    const entries = Object.entries(scriptTaskByProject.value)
    if (entries.length === 0) return
    let changed = false
    const next: Record<number, number> = {}
    for (const [key, value] of entries) {
      const projectId = Number(key)
      if (validSet.has(projectId)) {
        next[projectId] = value
      } else {
        changed = true
      }
    }
    if (changed) {
      scriptTaskByProject.value = next
    }
  }

  const selectedProjectLastScriptTaskId = computed<number | null>(() =>
    getLastScriptTaskId(selectedProjectId.value),
  )

  /** 全局项目入口刷新失败时保留当前上下文，避免运行任务被重置。 */
  const refreshProjects = (options: { force?: boolean } = {}): Promise<void> => {
    if (refreshPromise) {
      // 项目增删改后不能复用修改前发出的列表，否则新项目会被旧列表丢弃。
      return options.force
        ? refreshPromise.catch(() => undefined).then(() => refreshProjects())
        : refreshPromise
    }
    loadingProjects.value = true
    refreshPromise = listProjects()
      .then((items) => {
        projects.value = items
        pruneRemovedProjects(items.map((project) => project.id))
        if (!items.some((project) => project.id === selectedProjectId.value)) {
          selectedProjectId.value = items[0]?.id ?? null
        }
      })
      .finally(() => {
        loadingProjects.value = false
        refreshPromise = null
      })
    return refreshPromise
  }

  watch(
    selectedProjectId,
    (projectId) => {
      try {
        if (typeof localStorage === 'undefined') return
        if (projectId === null) {
          localStorage.removeItem(STORAGE_KEY)
          return
        }
        localStorage.setItem(STORAGE_KEY, String(projectId))
      } catch {
        // 忽略本地存储写入失败。
      }
    },
    { flush: 'sync' },
  )

  watch(
    scriptTaskByProject,
    (value) => {
      writeSavedScriptTasks(value)
    },
    { deep: true, flush: 'sync' },
  )

  return {
    selectedProjectId,
    scriptTaskByProject,
    selectedProjectLastScriptTaskId,
    projects,
    loadingProjects,
    getLastScriptTaskId,
    setLastScriptTaskId,
    clearLastScriptTaskId,
    pruneRemovedProjects,
    refreshProjects,
  }
})
