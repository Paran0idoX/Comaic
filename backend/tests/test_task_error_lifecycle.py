"""验证分段写作状态与生图任务重试/成功后清除遗留错误码与错误信息。"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.db.base import Base
from backend.models.comic import (
    ComicProject,
    ComicScript,
    GenerationTask,
    ImageGenerationToolPreset,
    ScriptSection,
)
from backend.models.enums import (
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    ScriptSectionWritingStatus,
)
from backend.repositories.comic_repository import ComicRepository


def _repository() -> tuple[ComicRepository, object]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    return ComicRepository(session), session


def test_script_section_retry_and_completion_clear_stale_error() -> None:
    repository, session = _repository()
    try:
        project = ComicProject(title="section lifecycle")
        session.add(project)
        session.flush()
        script = ComicScript(project_id=project.id, title="S1", total_pages=1)
        session.add(script)
        session.flush()
        section = ScriptSection(
            script_id=script.id,
            section_no=1,
            page_start=1,
            page_end=1,
            writing_status=ScriptSectionWritingStatus.FAILED,
            error_code="script.section_generation_failed",
        )
        session.add(section)
        session.commit()

        writing = repository.update_script_section_writing_status(
            section_id=section.id,
            status=ScriptSectionWritingStatus.WRITING,
            error_code=None,
        )
        assert writing.writing_status == ScriptSectionWritingStatus.WRITING
        assert writing.error_code is None

        repository.update_script_section_writing_status(
            section_id=section.id,
            status=ScriptSectionWritingStatus.FAILED,
            error_code="script.page_count_mismatch",
        )
        completed = repository.update_script_section_writing_status(
            section_id=section.id,
            status=ScriptSectionWritingStatus.COMPLETED,
            error_code=None,
        )
        assert completed.writing_status == ScriptSectionWritingStatus.COMPLETED
        assert completed.error_code is None
    finally:
        session.close()


def test_generation_task_retry_and_success_clear_stale_error() -> None:
    repository, session = _repository()
    try:
        project = ComicProject(title="generation lifecycle")
        tool = ImageGenerationToolPreset(
            name="Lifecycle Tool",
            provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            api_base_url="https://api.invalid",
            model="m",
        )
        session.add_all([project, tool])
        session.flush()
        task = GenerationTask(
            project_id=project.id,
            tool_preset_id=tool.id,
            status=GenerationTaskStatus.FAILED,
            batch_size=1,
            error_code="image_generation.failed",
            error_message="old ComfyUI failure",
        )
        session.add(task)
        session.commit()

        running = repository.update_generation_task(
            task_id=task.id,
            status=GenerationTaskStatus.RUNNING,
        )
        assert running.error_code is None
        assert running.error_message is None

        repository.update_generation_task(
            task_id=task.id,
            status=GenerationTaskStatus.FAILED,
            error_code="image_generation.timeout",
            error_message="new failure",
        )
        succeeded = repository.update_generation_task(
            task_id=task.id,
            status=GenerationTaskStatus.SUCCEEDED,
        )
        assert succeeded.error_code is None
        assert succeeded.error_message is None
    finally:
        session.close()
