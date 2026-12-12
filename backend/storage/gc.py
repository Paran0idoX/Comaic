"""对象存储垃圾回收：清理超过保留期且无业务引用的存储对象。"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.session import init_db, session_scope
from backend.models.comic import ComicImage, ReferenceImage, StoredObject, VisualAsset
from backend.models.time import utc_now
from backend.storage.base import ObjectStore
from backend.storage.factory import get_object_store

# 集中登记所有引用 stored_object.id 的业务表列，新增引用方时必须同步维护此表。
OBJECT_REFERENCE_COLUMNS: tuple[tuple[type[Any], Any], ...] = (
    (ComicImage, ComicImage.object_id),
    (VisualAsset, VisualAsset.object_id),
    (ReferenceImage, ReferenceImage.object_id),
)


@dataclass
class GCResult:
    """一次对象 GC 扫描或执行的统计结果。"""

    scanned: int = 0
    candidates: list[str] = field(default_factory=list)
    deleted_objects: list[str] = field(default_factory=list)
    deleted_rows: int = 0
    orphan_blobs: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "candidates": list(self.candidates),
            "deleted_objects": list(self.deleted_objects),
            "deleted_rows": self.deleted_rows,
            "orphan_blobs": list(self.orphan_blobs),
            "dry_run": self.dry_run,
        }


def referenced_object_ids(session: Session) -> set[int]:
    """扫描引用登记表，返回当前仍被业务表引用的全部 stored_object.id。"""

    ids: set[int] = set()
    for _model, column in OBJECT_REFERENCE_COLUMNS:
        rows = session.scalars(select(column).where(column.is_not(None))).all()
        ids.update(int(item) for item in rows)
    return ids


def collect_unreferenced_objects(
    session: Session,
    store: ObjectStore,
    *,
    min_age_hours: float = 24.0,
    dry_run: bool = False,
    now: datetime | None = None,
) -> GCResult:
    """清理未被引用的过期 StoredObject（先删存储对象，再删元数据行）。"""

    current_time = now or utc_now()
    cutoff = current_time - timedelta(hours=max(0.0, float(min_age_hours)))
    referenced = referenced_object_ids(session)

    all_objects = list(session.scalars(select(StoredObject).order_by(StoredObject.id)).all())
    known_keys = {obj.key for obj in all_objects}
    result = GCResult(scanned=len(all_objects), dry_run=dry_run)

    for obj in all_objects:
        if obj.id in referenced:
            continue
        if obj.created_at > cutoff:
            continue
        result.candidates.append(obj.key)
        if not dry_run:
            store.delete(obj.key)
            session.delete(obj)
            result.deleted_objects.append(obj.key)
            result.deleted_rows += 1

    if not dry_run and result.deleted_rows > 0:
        session.commit()

    # 额外报告存储中未被 DB 登记的孤儿对象键（例如事务回滚后残留）。
    for key in store.iter_keys():
        if key not in known_keys:
            result.orphan_blobs.append(key)

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect unreferenced stored objects.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report candidate objects without deleting anything.",
    )
    parser.add_argument(
        "--min-age-hours",
        type=float,
        default=24.0,
        help="Only collect unreferenced objects older than this many hours (default: 24).",
    )
    args = parser.parse_args(argv)
    init_db()
    store = get_object_store()
    with session_scope() as session:
        summary = collect_unreferenced_objects(
            session,
            store,
            min_age_hours=args.min_age_hours,
            dry_run=args.dry_run,
        )
    print(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
