"""对象存储垃圾回收：清理超过保留期且无业务引用的存储对象。"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.db.session import init_db, session_scope
from backend.models.comic import ComicImage, ReferenceImage, StoredObject, VisualAsset
from backend.models.time import utc_now
from backend.storage.base import ObjectStore
from backend.storage.factory import get_object_store
from backend.storage.variants import (
    delete_image_variants,
    is_variant_key,
    parse_variant_sha256,
)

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
    """逐条事务化清理未被引用的过期 StoredObject，避免并发新增引用时误删底层对象。"""

    current_time = now or utc_now()
    cutoff = current_time - timedelta(hours=max(0.0, float(min_age_hours)))
    referenced = referenced_object_ids(session)

    all_objects = list(session.scalars(select(StoredObject).order_by(StoredObject.id)).all())
    snapshots = [(int(obj.id), obj.key, obj.sha256, obj.created_at) for obj in all_objects]
    known_keys = {key for _, key, _, _ in snapshots}
    live_sha256s = {sha256.lower() for _, _, sha256, _ in snapshots if sha256}
    result = GCResult(scanned=len(snapshots), dry_run=dry_run)

    for obj_id, obj_key, obj_sha256, created_at in snapshots:
        if obj_id in referenced:
            continue
        if created_at > cutoff:
            continue
        result.candidates.append(obj_key)
        if dry_run:
            continue
        current = session.get(StoredObject, obj_id)
        if current is None:
            continue
        try:
            # 先在独立事务中删除元数据并 flush：若并发上传已挂接外键引用，ON DELETE RESTRICT 会在此拦截，
            # 绝不误删底层对象；同时 flush 后数据库持有写锁，避免删文件期间被并发事务再次挂接。
            session.delete(current)
            session.flush()
            store.delete(obj_key)
            session.commit()
        except IntegrityError:
            session.rollback()
            continue
        except Exception:
            session.rollback()
            raise
        if obj_sha256:
            live_sha256s.discard(obj_sha256.lower())
            # 原图已删除后顺手回收其衍生缩略图缓存；缩略图可按需重建，回收不阻塞主事务。
            delete_image_variants(store, obj_sha256)
        result.deleted_objects.append(obj_key)
        result.deleted_rows += 1

    # 额外报告存储中未被 DB 登记的孤儿对象键（例如事务回滚后残留）。
    # 属于存活原图的 variants/ 衍生缩略图属于正常缓存；已无对应原图的孤儿衍生缓存仅在非 dry_run 时顺手清理。
    for key in store.iter_keys():
        if key in known_keys:
            continue
        if is_variant_key(key):
            variant_sha = parse_variant_sha256(key)
            if variant_sha is not None and variant_sha in live_sha256s:
                continue
            if not dry_run and variant_sha is not None:
                store.delete(key)
                continue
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
