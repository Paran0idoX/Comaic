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
