import { request, type DrawingScope } from './http'

export type DrawingVersion = Omit<DrawingScope, 'project_id'> & {
  name: string
  style_text: string | null
  revision: number
  style_revision: number
}

export type VersionPage = {
  page_id: number
  render_page_id: number
  source_revision: number
  needs_review: boolean
}

export type ReusableReferenceCandidate = {
  id: number
  object_id: string
  object_url: string
  role: string
  name: string
}

export const versions = (scriptId: number) =>
  request<DrawingVersion[]>('/api/scripts/' + scriptId + '/drawing-versions')
export const createDrawing = (
  scriptId: number,
  source_id: number | null,
  name: string,
  style_text: string | null,
) =>
  request<DrawingVersion>('/api/scripts/' + scriptId + '/drawing-versions', {
    method: 'POST',
    body: JSON.stringify({ source_id, name, style_text }),
  })
export const changeDrawing = (version: DrawingVersion, name: string, style_text: string | null) =>
  request<DrawingVersion>('/api/drawing-versions/' + version.id, {
    method: 'PATCH',
    body: JSON.stringify({ name, style_text, revision: version.revision }),
  })
export const readVersionPages = (version: number) =>
  request<VersionPage[]>('/api/drawing-versions/' + version + '/pages')

export const listReusableReferences = (versionId: number, sourceId: number) =>
  request<ReusableReferenceCandidate[]>(
    `/api/drawing-versions/${versionId}/references?source_id=${sourceId}`,
  )

export const reuseReferences = (versionId: number, sourceId: number, assetIds: number[]) =>
  request<void>(`/api/drawing-versions/${versionId}/references`, {
    method: 'POST',
    body: JSON.stringify({ source_id: sourceId, asset_ids: assetIds }),
  })
