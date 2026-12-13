import type { LocationQueryRaw, RouteLocationRaw } from 'vue-router'

export const SCRIPT_TASK_ROUTES = new Set<string>([
  '/scripts',
  '/visual-settings',
  '/image-specs',
  '/image-generation',
])

export const isScriptTaskRoute = (path: string): boolean => SCRIPT_TASK_ROUTES.has(path)

/** 构造 01–05 工作台链接，自动继承当前项目及该项目的最近脚本任务上下文。 */
export const buildWorkflowLocation = (
  path: string,
  projectId: number | null,
  lastScriptTaskId: number | null,
): RouteLocationRaw => {
  if (projectId === null) {
    return { path }
  }
  const query: LocationQueryRaw = { project_id: String(projectId) }
  if (isScriptTaskRoute(path) && lastScriptTaskId !== null) {
    query.script_task_id = String(lastScriptTaskId)
  }
  return { path, query }
}

export const WORKSPACE_TITLE_KEYS: Readonly<Record<string, string>> = {
  '/outline': 'routeTitles.outline',
  '/scripts': 'routeTitles.scripts',
  '/visual-settings': 'routeTitles.visualSettings',
  '/image-specs': 'routeTitles.imageSpecs',
  '/image-generation': 'routeTitles.imageGeneration',
}

export type SettingsTabKey = 'api' | 'image-tools' | 'prompts' | 'review-rules' | 'evaluation'

export type ResolvedReturnTarget = {
  fullPath: string
  path: string
  titleKey: string
}

/** 构造系统设置入口链接，在非设置页进入时附带 return_to 以便后续一键返回；已在设置页时保留当前 tab 与 return_to。 */
export const buildSettingsLocation = (currentPath: string, currentFullPath: string): RouteLocationRaw => {
  if (currentPath === '/settings') {
    return currentFullPath || { path: '/settings' }
  }
  return {
    path: '/settings',
    query: { return_to: currentFullPath },
  }
}

/** 构造直达指定设置页签的链接，并自动携带安全 return_to 以便配置完一键返回原工作台。 */
export const buildSettingsTabLocation = (
  tab: SettingsTabKey,
  currentPath: string,
  currentFullPath: string,
  existingReturnTo?: unknown,
): RouteLocationRaw => {
  const query: LocationQueryRaw = { tab }
  if (currentPath === '/settings') {
    const preserved = resolveReturnToLocation(existingReturnTo)
    if (preserved) {
      query.return_to = preserved.fullPath
    }
  } else if (currentFullPath) {
    const validated = resolveReturnToLocation(currentFullPath)
    if (validated) {
      query.return_to = validated.fullPath
    }
  }
  return {
    path: '/settings',
    query,
  }
}

const hasControlCharacter = (value: string): boolean => {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i)
    if (code <= 0x1f || code === 0x7f) return true
  }
  return false
}

/** 校验并解析 return_to 查询参数，仅允许返回本站 5 个工作台路由，防止开放重定向或回到 /settings 死循环。 */
export const resolveReturnToLocation = (raw: unknown): ResolvedReturnTarget | null => {
  const candidate = Array.isArray(raw) ? raw[0] : raw
  if (typeof candidate !== 'string') return null
  const trimmed = candidate.trim()
  if (!trimmed || !trimmed.startsWith('/') || trimmed.startsWith('//') || hasControlCharacter(trimmed)) {
    return null
  }
  const [rawPath] = trimmed.split(/[?#]/)
  const normalizedPath = rawPath && rawPath.length > 1 ? rawPath.replace(/\/+$/, '') : rawPath
  if (!normalizedPath || normalizedPath === '/settings') {
    return null
  }
  const titleKey = WORKSPACE_TITLE_KEYS[normalizedPath]
  if (!titleKey) {
    return null
  }
  const suffix = rawPath ? trimmed.slice(rawPath.length) : ''
  return {
    fullPath: `${normalizedPath}${suffix}`,
    path: normalizedPath,
    titleKey,
  }
}

/** 切换项目时生成干净的路由查询参数：清除旧项目任务定位，按需恢复目标项目的最近脚本任务。 */
export const buildProjectSwitchQuery = (
  currentPath: string,
  currentQuery: Record<string, unknown>,
  nextProjectId: number | null,
  rememberedScriptTaskId: number | null,
): LocationQueryRaw => {
  const query: LocationQueryRaw = {}
  const tab = currentQuery.tab
  if (currentPath !== '/outline' && typeof tab === 'string' && tab.length > 0) {
    query.tab = tab
  }
  if (currentPath === '/settings') {
    const returnTo = currentQuery.return_to
    if (typeof returnTo === 'string' && returnTo.length > 0) {
      query.return_to = returnTo
    }
    return query
  }
  if (nextProjectId !== null) {
    query.project_id = String(nextProjectId)
    if (isScriptTaskRoute(currentPath) && rememberedScriptTaskId !== null) {
      query.script_task_id = String(rememberedScriptTaskId)
    }
  }
  return query
}
