"""后台 Job 框架 ORM 模型：持久化任务队列、目标互斥锁与可重放事件流。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select, Boolean, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, column_property

from backend.models.comic import DrawingVersion, ComicScript

from backend.db.base import Base
from backend.db.types import AwareUTCDateTime, JSONType, enum_column as db_enum_column
from backend.models.enums import JobKind, JobLane, JobStatus
from backend.models.time import utc_now


def make_active_key(target_type: str, target_id: int) -> str:
    """构造目标级活跃互斥键，终态置 NULL 以兼容 SQLite/PostgreSQL/MySQL。"""

    return f"{target_type}:{target_id}"


class BackgroundJob(Base):
    """统一后台任务表：以数据库为队列、租约与状态机的唯一事实源。"""

    __tablename__ = "background_job"
    __table_args__ = (
        Index(
            "ix_background_job_lane_status_created",
            "lane",
            "status",
            "created_at",
            "id",
        ),
        Index("ix_background_job_target", "target_type", "target_id", "id"),
        Index("ix_background_job_status_lease", "status", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[JobKind] = mapped_column(db_enum_column(JobKind), index=True)
    lane: Mapped[JobLane] = mapped_column(db_enum_column(JobLane), index=True)
    project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # 只读定位字段随任务一起加载，出队或会话关闭后仍可安全地序列化。
    drawing_version_id = column_property(select(DrawingVersion.id).where(
        DrawingVersion.render_project_id == project_id
    ).correlate_except(DrawingVersion).scalar_subquery())
    source_script_id = column_property(select(DrawingVersion.script_id).where(
        DrawingVersion.render_project_id == project_id
    ).correlate_except(DrawingVersion).scalar_subquery())
    source_project_id = column_property(select(ComicScript.project_id).join(
        DrawingVersion, DrawingVersion.script_id == ComicScript.id
    ).where(DrawingVersion.render_project_id == project_id)
      .correlate_except(DrawingVersion, ComicScript).scalar_subquery())
    target_type: Mapped[str] = mapped_column(String(64), index=True)
    target_id: Mapped[int] = mapped_column(Integer, index=True)
    # 处于 queued/running 时填 "{target_type}:{target_id}"，终态置 NULL；普通 UNIQUE 约束跨方言通用。
    active_key: Mapped[Optional[str]] = mapped_column(
        String(128),
        nullable=True,
        unique=True,
    )
    status: Mapped[JobStatus] = mapped_column(
        db_enum_column(JobStatus),
        default=JobStatus.QUEUED,
        index=True,
    )
    run_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    owner_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
        index=True,
    )
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    # 仅存冻结后的非敏感输入参数，严禁写入任何 API Key。
    params: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_params: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        onupdate=utc_now,
    )


class JobEvent(Base):
    """后台任务结构化事件流：支持 SSE Last-Event-ID 断线重放，与 locale 解耦。"""

    __tablename__ = "job_event"

    job_id: Mapped[int] = mapped_column(
        ForeignKey("background_job.id", ondelete="CASCADE"),
        primary_key=True,
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        index=True,
    )
