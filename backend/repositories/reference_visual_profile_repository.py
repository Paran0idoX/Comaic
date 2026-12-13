"""视觉摘要的持久化与修订冲突检查，不调用模型。"""

from copy import deepcopy

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.i18n.errors import AppError
from backend.models.comic import ReferenceVisualProfile
from backend.models.enums import ResolvedOutputLanguage
from backend.models.reference_visual import PROFILE_FORMAT_VERSION, ReferenceProfileResponse
from backend.models.time import utc_now


def profile_response(profile: ReferenceVisualProfile) -> ReferenceProfileResponse:
    return ReferenceProfileResponse(
        id=profile.id,
        project_id=profile.project_id,
        kind=profile.kind,
        owner_id=profile.owner_id,
        output_language=profile.output_language or ResolvedOutputLanguage.ENGLISH,
        source_hash=profile.source_hash,
        revision=profile.revision,
        format_version=profile.format_version,
        data=deepcopy(profile.data or {}),
    )


class ReferenceVisualProfileRepository:
    def __init__(self, session):
        self.session = session

    def find(self, project_id: int, kind, owner_id: int):
        return self.session.scalar(
            select(ReferenceVisualProfile)
            .where(
                ReferenceVisualProfile.project_id == project_id,
                ReferenceVisualProfile.kind == kind,
                ReferenceVisualProfile.owner_id == owner_id,
            )
            .execution_options(populate_existing=True)
        )

    def get(self, profile_id: int):
        return self.session.get(
            ReferenceVisualProfile, profile_id, populate_existing=True
        )

    def save(
        self,
        *,
        project_id: int,
        kind,
        owner_id: int,
        source_hash: str,
        data: dict,
        expected_revision: int | None,
        output_language: ResolvedOutputLanguage = ResolvedOutputLanguage.ENGLISH,
    ):
        """比较修订号，避免迟到的模型结果覆盖人工编辑或另一次提炼。"""
        existing = self.find(project_id, kind, owner_id)
        if existing is None:
            if expected_revision is not None:
                raise AppError("reference.profile_conflict", status_code=409)
            existing = ReferenceVisualProfile(
                project_id=project_id,
                kind=kind,
                owner_id=owner_id,
                source_hash=source_hash,
                output_language=output_language,
                format_version=PROFILE_FORMAT_VERSION,
                revision=1,
                data=deepcopy(data),
            )
            self.session.add(existing)
            try:
                self.session.flush()
            except IntegrityError as exc:
                self.session.rollback()
                raise AppError("reference.profile_conflict", status_code=409) from exc
        else:
            if expected_revision is None:
                raise AppError("reference.profile_conflict", status_code=409)
            result = self.session.execute(
                update(ReferenceVisualProfile)
                .where(
                    ReferenceVisualProfile.id == existing.id,
                    ReferenceVisualProfile.revision == expected_revision,
                )
                .values(
                    source_hash=source_hash,
                    output_language=output_language,
                    data=deepcopy(data),
                    format_version=PROFILE_FORMAT_VERSION,
                    revision=expected_revision + 1,
                    updated_at=utc_now(),
                )
            )
            if result.rowcount != 1:
                raise AppError("reference.profile_conflict", status_code=409)
            self.session.expire(existing)
        return existing

    def get_owner(self, model: type, owner_id: int):
        return self.session.get(model, owner_id, populate_existing=True)

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()

    def expire_all(self) -> None:
        self.session.expire_all()
