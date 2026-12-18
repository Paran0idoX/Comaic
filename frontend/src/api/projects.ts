import { request } from './http'

export type Project = {
  id: number
  title: string
  created_at: string
  updated_at: string
  has_pending_character_extraction?: boolean
}

export type ProjectListResponse = {
  items: Project[]
}

export type CreateProjectPayload = {
  title: string
}

export type UpdateProjectPayload = {
  title: string
}

export const listProjects = async (): Promise<Project[]> => {
  const result = await request<ProjectListResponse>('/api/projects')
  return result.items
}

export const createProject = (payload: CreateProjectPayload): Promise<Project> =>
  request<Project>('/api/projects', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateProject = (
  projectId: number,
  payload: UpdateProjectPayload,
): Promise<Project> =>
  request<Project>(`/api/projects/${projectId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const deleteProject = (projectId: number): Promise<void> =>
  request<void>(`/api/projects/${projectId}`, {
    method: 'DELETE',
  })
