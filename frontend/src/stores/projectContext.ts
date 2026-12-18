import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { listProjects, type Project } from '@/api/projects'

const STORAGE_KEY = 'comaic-selected-project-id'
const SCRIPT_STORAGE_KEY = 'comaic-project-script-ids'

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

const readSavedScriptIds = (): Record<number, number> => {
  try {
    if (typeof localStorage === 'undefined') return {}
    const raw = localStorage.getItem(SCRIPT_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const next: Record<number, number> = {}
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      const projectId = parsePositiveId(key)
      const scriptId = parsePositiveId(value)
      if (projectId !== null && scriptId !== null) {
        next[projectId] = scriptId
      }
    }
    return next
  } catch {
    return {}
  }
}

const writeSavedScriptIds = (map: Record<number, number>) => {
  try {
    if (typeof localStorage === 'undefined') return
    if (Object.keys(map).length === 0) {
      localStorage.removeItem(SCRIPT_STORAGE_KEY)
      return
    }
    localStorage.setItem(SCRIPT_STORAGE_KEY, JSON.stringify(map))
  } catch {
    // 浏览器禁用本地存储时降级为内存态，不中断主流程。
  }
}

/**
 * 在各工作台之间共享当前项目与各项目最近操作的剧本 ID，
 * 避免切页后回退到项目列表或剧本列表第一项。
 * 本地持久化只保存主键 ID，不保存任何项目内容或敏感配置。
 */
export const useProjectContextStore = defineStore('projectContext', () => {
  const selectedProjectId = ref<number | null>(readSavedProjectId())
  const scriptByProject = ref<Record<number, number>>(readSavedScriptIds())
  const projects = ref<Project[]>([])
  const loadingProjects = ref(false)
  let refreshPromise: Promise<void> | null = null

  const getLastScriptId = (projectId: number | null | undefined): number | null => {
    const validProjectId = parsePositiveId(projectId)
    if (validProjectId === null) return null
    return parsePositiveId(scriptByProject.value[validProjectId])
  }

  const clearLastScriptId = (projectId: number | null | undefined) => {
    const validProjectId = parsePositiveId(projectId)
    if (validProjectId === null) return
    if (!(validProjectId in scriptByProject.value)) return
    const next = { ...scriptByProject.value }
    delete next[validProjectId]
    scriptByProject.value = next
  }

  const setLastScriptId = (
    projectId: number | null | undefined,
    scriptId: number | null | undefined,
  ) => {
    const validProjectId = parsePositiveId(projectId)
    if (validProjectId === null) return
    if (scriptId === null || scriptId === undefined) {
      clearLastScriptId(validProjectId)
      return
    }
    const validScriptId = parsePositiveId(scriptId)
    if (validScriptId === null) return
    if (scriptByProject.value[validProjectId] === validScriptId) return
    scriptByProject.value = {
      ...scriptByProject.value,
      [validProjectId]: validScriptId,
    }
  }

  /** 按最新项目列表清理已删除项目的剧本上下文残留。 */
  const pruneRemovedProjects = (validIds: Iterable<number>) => {
    const validSet = new Set<number>()
    for (const id of validIds) {
      const validId = parsePositiveId(id)
      if (validId !== null) validSet.add(validId)
    }
    const entries = Object.entries(scriptByProject.value)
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
      scriptByProject.value = next
    }
  }

  const selectedProjectLastScriptId = computed<number | null>(() =>
    getLastScriptId(selectedProjectId.value),
  )

  /** 全局项目入口刷新失败时保留当前上下文，避免运行任务被重置。 */
  const refreshProjects = (options: { force?: boolean } = {}): Promise<void> => {
    if (refreshPromise) {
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
    scriptByProject,
    (value) => {
      writeSavedScriptIds(value)
    },
    { deep: true, flush: 'sync' },
  )

  return {
    selectedProjectId,
    scriptByProject,
    selectedProjectLastScriptId,
    projects,
    loadingProjects,
    getLastScriptId,
    setLastScriptId,
    clearLastScriptId,
    pruneRemovedProjects,
    refreshProjects,
  }
})
