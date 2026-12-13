from datetime import datetime, timezone

from backend.db.types import AwareUTCDateTime


def utc_now() -> datetime:
    """返回带 UTC 时区信息的当前时间，替代已弃用的 datetime.utcnow()。"""

    return datetime.now(timezone.utc)


__all__ = ["AwareUTCDateTime", "utc_now"]
