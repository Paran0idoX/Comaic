import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { changeDrawing, createDrawing, type DrawingVersion } from '@/api/drawings'
import { setDrawingScope } from '@/api/http'

export type DrawingScopeStatus = '' | 'needsScript' | 'firstDrawing' | 'scopeError'

const drawingMemoryKey = (scriptId: number) => `comaic-drawing:${scriptId}`

// 共享画风版本作用域：由 AppShell 内的无头协调器驱动路由门控与 HTTP 代理，工作台上下文条只消费展示状态与操作方法。
export const useDrawingScopeStore = defineStore('drawingScope', () => {
  const active = ref(false)
  const versions = ref<DrawingVersion[]>([])
  const current = ref<DrawingVersion | null>(null)
  const status = ref<DrawingScopeStatus>('')
  const projectId = ref<number | null>(null)
  const scriptId = ref<number | null>(null)
  const readyKey = ref<string | null>('story')
  const revisionTick = ref(0)

  const hasMultipleVersions = computed(() => versions.value.length > 1)

  const rememberVersion = (sid: number, versionId: number) => {
    try {
      localStorage.setItem(drawingMemoryKey(sid), String(versionId))
    } catch {
      /* 浏览器禁用本地存储时仅保留当前会话 */
    }
  }

  const readRememberedVersion = (sid: number): number | null => {
    try {
      const raw = Number(localStorage.getItem(drawingMemoryKey(sid)))
      return Number.isInteger(raw) && raw > 0 ? raw : null
    } catch {
      return null
    }
  }

  const setActiveVersion = (version: DrawingVersion, pid: number, suffix = '') => {
    current.value = version
    projectId.value = pid
    scriptId.value = version.script_id
    status.value = ''
    rememberVersion(version.script_id, version.id)
    setDrawingScope({ ...version, project_id: pid })
    readyKey.value = suffix ? `${version.id}-${version.revision}-${suffix}` : `${version.id}-${version.revision}`
  }

  const resetScope = (enabled: boolean) => {
    active.value = enabled
    current.value = null
    versions.value = []
    status.value = ''
    setDrawingScope(null)
    readyKey.value = enabled ? null : 'story'
  }

  const bumpReadyKey = (tag = 'refresh') => {
    if (!current.value) return
    revisionTick.value += 1
    readyKey.value = `${current.value.id}-${current.value.revision}-${tag}-${revisionTick.value}`
  }

  const createVersion = async (name: string, styleText: string | null): Promise<DrawingVersion> => {
    const sid = scriptId.value
    if (!sid) {
      throw new Error('Missing script id')
    }
    const created = await createDrawing(sid, current.value?.id ?? null, name.trim(), styleText?.trim() || null)
    versions.value = [...versions.value, created]
    return created
  }

  const updateCurrentVersion = async (name: string, styleText: string | null): Promise<DrawingVersion> => {
    const original = current.value
    const pid = projectId.value
    if (!original || !pid) {
      throw new Error('Missing drawing version')
    }
    const updated = await changeDrawing(original, name.trim(), styleText?.trim() || null)
    versions.value = versions.value.map((item) => (item.id === updated.id ? updated : item))
    setActiveVersion(updated, pid)
    return updated
  }

  return {
    active,
    versions,
    current,
    status,
    projectId,
    scriptId,
    readyKey,
    hasMultipleVersions,
    rememberVersion,
    readRememberedVersion,
    setActiveVersion,
    resetScope,
    bumpReadyKey,
    createVersion,
    updateCurrentVersion,
  }
})
