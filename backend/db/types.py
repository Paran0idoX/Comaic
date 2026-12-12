"""跨数据库方言可移植的 SQLAlchemy 列类型定义。"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum as PyEnum

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON, String, TypeDecorator


# PostgreSQL 使用原生 JSONB，SQLite/MySQL 等回退到标准 JSON。
JSONType = JSON().with_variant(JSONB, "postgresql")


class AwareUTCDateTime(TypeDecorator[datetime]):
    """把 aware UTC datetime 以 ISO8601 字符串存储，兼容无原生时区类型的 SQLite。"""

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> str | None:
        """写库前统一转成 UTC ISO8601；禁止写入无时区时间。"""

        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("datetime value must include timezone info.")
        return value.astimezone(timezone.utc).isoformat()

    def process_result_value(self, value: str | None, dialect) -> datetime | None:
        """读库后还原为带 UTC 时区的 datetime。"""

        if value is None:
            return None
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("stored datetime value must include timezone info.")
        return parsed.astimezone(timezone.utc)


def enum_column(enum_cls: type[PyEnum], **kwargs) -> sa.Enum:
    """创建各方言通用的非原生字符串枚举列，始终以枚举 `.value` 持久化。"""

    return sa.Enum(
        enum_cls,
        values_callable=lambda obj: [item.value for item in obj],
        native_enum=False,
        **kwargs,
    )
