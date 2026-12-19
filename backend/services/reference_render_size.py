"""参考图按用途设置尺寸；只消费工具声明的绑定，不猜测模型或节点。"""

from backend.i18n.errors import AppError
from backend.models.enums import ImageGenerationProvider, VisualAssetRole
from backend.services.workflow_compiler import parse_bindings

# 统一渲染宽高边界：覆盖 1K / 2K(4MP) / 3K(8MP) / 4K(16MP) 常见多比例 32 倍数画幅，同时防止单张超大像素 OOM。
MIN_RENDER_DIMENSION = 256
MAX_RENDER_DIMENSION = 6144
RENDER_DIMENSION_STEP = 32
MAX_RENDER_PIXELS = 25_000_000


def supports_reference_size(tool) -> bool:
    """宽高必须同时绑定；外部图片 API 通过其 size 参数传递。"""
    if tool.provider in {
        ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
    }:
        return True
    sources = {item.source for item in parse_bindings(tool.bindings).bindings}
    return {"render.width", "render.height"}.issubset(sources)


def _default_reference_size(role: VisualAssetRole) -> dict[str, int]:
    """按参考图用途返回默认像素宽高，确保全身图脸部与手足保留足够清晰像素。"""
    if role == VisualAssetRole.IDENTITY_FACE:
        return {"width": 1024, "height": 1024}
    if role in {
        VisualAssetRole.IDENTITY_FULL_BODY,
        VisualAssetRole.IDENTITY_SIDE,
        VisualAssetRole.IDENTITY_BACK,
    }:
        return {"width": 896, "height": 1344}
    if role == VisualAssetRole.SCENE_MASTER:
        return {"width": 1024, "height": 1536}
    return {"width": 1024, "height": 1024}


def reference_sizes(tool, roles, sizes=None) -> dict:
    """旧工具未传尺寸时保持兼容；显式尺寸无法消费时必须在提交前失败。"""
    sizes = sizes or {}
    if set(sizes) - {role.value for role in roles}:
        raise AppError("reference.size_invalid", status_code=422)
    if not supports_reference_size(tool):
        if sizes:
            raise AppError("reference.size_unsupported", status_code=422)
        return {}
    result = {}
    for role in roles:
        default = _default_reference_size(role)
        size = sizes.get(role.value, default)
        if (
            not isinstance(size, dict)
            or set(size) != {"width", "height"}
            or any(
                type(value) is not int
                or not MIN_RENDER_DIMENSION <= value <= MAX_RENDER_DIMENSION
                or value % RENDER_DIMENSION_STEP
                for value in size.values()
            )
            or size["width"] * size["height"] > MAX_RENDER_PIXELS
        ):
            raise AppError("reference.size_invalid", status_code=422)
        result[role.value] = dict(size)
    return result
