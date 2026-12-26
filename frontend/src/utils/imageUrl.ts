/** 与后端 backend/storage/variants.py 保持一致的白名单缩略图宽度档位。 */
export type ThumbnailWidth = 160 | 480 | 960

const OBJECT_CONTENT_PATH_RE = /^(\/api\/objects\/[1-9]\d*\/content)(?:\?.*)?$/

/**
 * 为受管对象图片地址附加白名单缩略图宽度参数，避免列表/缩略图直接加载原分辨率大图。
 * 非受管地址（data:/blob:/外链或测试桩路径）原样返回；放大查看与下载原图请直接传原始 object_url。
 */
export const thumbnailUrl = (
  url: string | null | undefined,
  width: ThumbnailWidth,
): string => {
  if (!url) return ''
  const trimmed = url.trim()
  const match = OBJECT_CONTENT_PATH_RE.exec(trimmed)
  if (!match) return trimmed
  return `${match[1]}?w=${width}`
}
