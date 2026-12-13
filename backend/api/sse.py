"""公共 SSE 响应头与事件编码辅助。"""

from __future__ import annotations

import json
from typing import Any

from sse_starlette.sse import ServerSentEvent


SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def sse_event(event: str, payload: dict[str, Any]) -> ServerSentEvent:
    """统一把 Python 字典编码为 SSE 事件。"""

    return ServerSentEvent(
        event=event,
        data=json.dumps(payload, ensure_ascii=False),
    )
