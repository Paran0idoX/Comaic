"""绘制版本的作者操作与画风注入。只在最终渲染边界追加自由文本。"""

from __future__ import annotations

from backend.i18n.errors import AppError
from backend.models.comic import DrawingVersion
from backend.repositories.drawing_repository import DrawingRepository


def style_snapshot(version: DrawingVersion) -> dict:
    return {
        "drawing_version_id": version.id,
        "style_revision": version.style_revision,
        "style_text": version.style_text,
    }


def apply_style(prompt: str, style: str | None) -> str:
    """作者已把相同的要求写进手稿时不重复追加。"""
    if not style or style in prompt:
        return prompt
    return f"{prompt.rstrip()}\n{style}"


class DrawingService:
    def __init__(self, repository: DrawingRepository):
        self.repository = repository

    def create(
        self,
        script_id: int,
        *,
        source_id: int | None,
        name: str,
        style_text: str | None,
    ):
        return self.repository.create(
            script_id,
            name=name.strip(),
            source_id=source_id,
            style_text=style_text if style_text and style_text.strip() else None,
        )

    def change(
        self, version_id: int, *, revision: int, name: str, style_text: str | None
    ):
        return self.repository.change(
            version_id,
            revision,
            name.strip(),
            style_text if style_text and style_text.strip() else None,
        )

    def require_scope(self, version_id: int, route: str, keys: dict):
        version = self.repository.get(version_id)
        if not self.repository.owns(version, route, keys):
            raise AppError("drawing.scope", status_code=409)
        return version
