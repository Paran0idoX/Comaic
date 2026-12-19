"""浏览器验收用真实 API：隔离 SQLite，模拟模型、ComfyUI 和评测指标。"""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--port", type=int, default=18124)
parser.add_argument("--artifacts", required=True)
args = parser.parse_args()
ARTIFACTS = Path(args.artifacts).resolve()
ARTIFACTS.relative_to(ROOT / ".codex-artifacts")
ARTIFACTS.mkdir(parents=True, exist_ok=True)
database = ARTIFACTS / "test.sqlite3"
if database.exists():
    raise RuntimeError("Use a fresh E2E artifacts directory; existing databases are preserved.")
os.environ["DATABASE_URL"] = "sqlite:///" + database.as_posix()
os.environ["STORAGE_LOCAL_ROOT"] = str(ARTIFACTS / "objects")

from copy import deepcopy
import requests
import uvicorn
from sqlalchemy import select
from backend.config import sqlite_url_for_path
from backend.db.session import init_db, session_scope
from backend.i18n.errors import AppError
from backend.main import app
from backend.models.comic import ComicImage, ComicPage, ConsistencyEvaluationTask, GenerationTask, ImageSpec, ImageSpecCompilation, VisualAsset
from backend.models.comic import LLMConfig
from backend.models.enums import LLMProvider, ApprovalStatus, ComicPageStatus, GenerationTaskKind, GenerationTaskStatus, VisualEntityType
from backend.repositories.comic_repository import ComicRepository
from backend.services.image_generation_service import ImageGenerationService
import backend.api.image_generation as generation_api
import backend.api.consistency_evaluation as evaluation_api
import backend.api.settings as settings_api
import backend.jobs.handlers.consistency_evaluation as evaluation_handler_module
import backend.jobs.handlers.image_generation as generation_handler_module
from backend.jobs.models import BackgroundJob
from backend.jobs.runner import get_job_runtime
import backend.services.image_generation_service as generation_service_module
import backend.services.image_spec_service as spec_module
import backend.services.renderer_backends as render_module
from backend.services.consistency_evaluation_service import ConsistencyEvaluationService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.test_consistency_evaluation_service import (
    BelowBenchmarkRunner, FakeComfyClient as EvaluationComfyClient, _ready_runtime,
)
from backend.tests.test_image_spec_service import _seed_project
from backend.tests.test_reference_batch_snapshot import BatchShotPlanner, FakeComfyClient, _png
from backend.tests.test_reference_inputs import _preset
from backend.agents.outline_agent import OutlineAgent
from backend.services.workflow_compiler import parse_bindings, parse_capabilities


def deny_network(*_args, **_kwargs):
    raise AssertionError("E2E must not call a real LLM or image service")


requests.sessions.Session.request = deny_network
original_load_messages = OutlineAgent.load_conversation_messages


async def isolated_load_messages(cls, *, thread_id, **kwargs):
    return await original_load_messages(
        thread_id=thread_id,
        checkpoint_database_url=sqlite_url_for_path(ARTIFACTS / "outline-memory.sqlite3"),
    )


OutlineAgent.load_conversation_messages = classmethod(isolated_load_messages)
CONTROL = {"fail_page_no": None, "pause_next": False}
PLANNED = []
ORIGINAL_BYTES = {}
ORIGINAL_TOOL = {}


class E2EPlanner(BatchShotPlanner):
    async def plan(self, *, page, **kwargs):
        PLANNED.append(page["page_id"])
        await asyncio.sleep(0.15)
        if CONTROL["fail_page_no"] == page["page_no"]:
            CONTROL["fail_page_no"] = None
            raise AppError("image_spec.shot_plan_invalid", status_code=422, params={"count": 1})
        plan = await super().plan(page=page, **kwargs)
        lang = getattr(self.output_language, "value", str(self.output_language or "en"))
        if lang == "zh":
            plan["positive_prompt"] = "中景画面，角色的琥珀色眼睛注视发电机，水彩漫画单幅。"
        else:
            plan["positive_prompt"] = "Medium shot, character with amber eyes inspecting the generator, full-bleed comic illustration."
        return plan


class E2EClient(FakeComfyClient):
    def queue_prompt(self, workflow):
        result = super().queue_prompt(workflow)
        if CONTROL["pause_next"]:
            CONTROL["pause_next"] = False
            with session_scope() as db:
                job = db.scalar(
                    select(BackgroundJob)
                    .where(
                        BackgroundJob.target_type == "generation_task",
                        BackgroundJob.active_key.is_not(None),
                    )
                    .order_by(BackgroundJob.id.desc())
                )
                if job is not None:
                    get_job_runtime().suspend_job(db, job.id)
        return result


CLIENT = E2EClient()
spec_module.ShotPlannerAgent = E2EPlanner
render_module.ComfyUIClient = lambda *_args, **_kwargs: CLIENT


class E2EGenerationService(ImageGenerationService):
    def __init__(self, repository, **kwargs):
        super().__init__(repository, comfy_client=CLIENT, **kwargs)


generation_api.ImageGenerationService = E2EGenerationService
generation_service_module.ImageGenerationService = E2EGenerationService
generation_handler_module._default_service_factory = lambda session, store=None: E2EGenerationService(
    ComicRepository(session),
    store=store,
)


class E2EEvaluationService(ConsistencyEvaluationService):
    """使用低于参考值的固定指标，验收真实评测入库及人工采用流程。"""

    def __init__(self, repository, **kwargs):
        super().__init__(
            repository,
            work_dir=ARTIFACTS / "eval-work",
            comfy_client=EvaluationComfyClient(),
            runtime_probe=_ready_runtime,
            process_runner=BelowBenchmarkRunner(),
            **kwargs,
        )


evaluation_api.ConsistencyEvaluationService = E2EEvaluationService
evaluation_handler_module.ConsistencyEvaluationService = E2EEvaluationService
settings_api.ConsistencyEvaluationService = E2EEvaluationService

init_db()
get_job_runtime().start()
with session_scope() as db:
    # 预检也走真实模型配置读取。使用不要求密钥的离线占位模型，实际编译走 E2EPlanner。
    for config in db.scalars(select(LLMConfig)):
        config.is_active = False
    db.add(LLMConfig(name="Offline test", provider=LLMProvider.OLLAMA,
                     base_url="http://example.invalid", model_names=["fixture"],
                     default_model="fixture", is_active=True))
    script, pages = _seed_project(db)
    script.outline_version.confirmed_at = script.created_at
    from backend.repositories.drawing_repository import DrawingRepository
    from backend.models.comic import ProjectCharacter, ProjectProp, OutfitVariant, ProjectScene

    version = DrawingRepository(db).create(script.id, name="A", style_text=None, source_id=None)
    pages = ComicRepository(db).list_script_pages(version.render_script_id)
    for asset in db.scalars(select(VisualAsset)):
        asset.project_id = version.render_project_id
        for key, model in (("character_id", ProjectCharacter), ("scene_id", ProjectScene),
                           ("prop_id", ProjectProp), ("outfit_variant_id", OutfitVariant)):
            if getattr(asset, key) is not None:
                setattr(asset, key, db.scalar(select(model.id).where(model.project_id == version.render_project_id)))
    db.commit()
    ingest = ImageIngestService(db, get_object_store())
    for index, asset in enumerate(db.scalars(select(VisualAsset)), 1):
        content = _png((index * 20, 60, 90))
        ingested = ingest.ingest(content)
        ORIGINAL_BYTES[ingested.stored_object.key] = content
        asset.object_id = ingested.stored_object.id
        asset.sha256 = ingested.sha256
        asset.mime_type, asset.width, asset.height = ingested.content_type, ingested.width, ingested.height
    tool = _preset(comfy=True)
    bindings, workflow = deepcopy(tool.bindings), deepcopy(tool.workflow)
    bindings["bindings"].insert(1, {"source": "prompt.negative", "node_id": "6", "input_name": "text"})
    workflow["6"] = {"inputs": {"text": "old negative"}}
    tool.bindings = parse_bindings(bindings).model_dump(mode="json")
    tool.workflow = workflow
    tool.capabilities = parse_capabilities(tool.capabilities).model_dump(mode="json")
    tool.name, tool.is_default = "E2E simulated ComfyUI", True
    tool.comfy_base_url = CLIENT.base_url
    ORIGINAL_TOOL = {key: deepcopy(getattr(tool, key)) for key in (
        "workflow", "bindings", "capabilities",
    )}
    db.add(tool)
    old_ingested = ingest.ingest(_png())
    old = ComicImage(page=pages[0], object_id=old_ingested.stored_object.id, seed=7, is_selected=True,
                     sha256=old_ingested.sha256, width=old_ingested.width, height=old_ingested.height,
                     prompt="Previous manually selected candidate")
    db.add(old)
    db.flush()
    pages[0].selected_image_id = old.id
    pages[0].status = ComicPageStatus.IMAGE_SELECTED
    db.commit()
    FIXTURE = {"project_id": script.project_id, "script_id": script.id,
               "drawing_version_id": version.id, "render_script_id": version.render_script_id,
               "render_project_id": version.render_project_id,
               "page_ids": [page.id for page in pages], "old_image_id": old.id,
               "tool_id": tool.id, "character_id": pages[0].visual_characters[0].id,
               "scene_id": pages[0].scene_id}


@app.get("/__e2e/state")
def state():
    """仅测试进程提供观测接口，用数据库证据核对浏览器操作。"""
    with session_scope() as db:
        repo = ComicRepository(db)
        batches = db.scalars(select(GenerationTask).where(
            GenerationTask.task_kind == GenerationTaskKind.BATCH,
        ).order_by(GenerationTask.id)).all()
        return {**FIXTURE, "planned": PLANNED, "queued": CLIENT.queued,
                "compilations": [{"id": item.id, "status": item.status.value} for item in db.scalars(select(ImageSpecCompilation).order_by(ImageSpecCompilation.id))],
                "upload_count": len(CLIENT.uploads),
                "pages": [{"id": page.id, "selected_image_id": page.selected_image_id,
                           "images": [{"id": image.id, "selected": image.is_selected} for image in page.images]}
                          for page in repo.list_script_pages(FIXTURE["render_script_id"])],
                "specs": [{"id": spec.id, "page_id": spec.page_id, "type": spec.prompt_type.value,
                           "shot_plan_id": spec.shot_plan_id,
                           "language": (spec.spec or {}).get("prompt_language", "zh")}
                          for spec in db.scalars(select(ImageSpec).order_by(ImageSpec.id))],
                "batches": [{"id": batch.id, "status": batch.status.value,
                             "snapshot": batch.input_snapshot or {}}
                            for batch in batches],
                "evaluations": [{"id": task.id, "status": task.status.value, "batch_id": task.batch_task_id,
                                 "tracks": [{"id": track.id, "status": track.status.value,
                                             "image_ids": dict(track.image_ids or {}),
                                             "adopted": track.adopted_at is not None} for track in task.tracks]}
                                for task in db.scalars(select(ConsistencyEvaluationTask).order_by(ConsistencyEvaluationTask.id))]}


@app.post("/__e2e/control")
def control(values: dict):
    """可重复构造本页过期、一次失败、暂停和冻结文件变动。"""
    if "fail_page_no" in values:
        CONTROL["fail_page_no"] = values["fail_page_no"]
    if "pause_next" in values:
        CONTROL["pause_next"] = bool(values["pause_next"])
    with session_scope() as db:
        if "stale_page_no" in values:
            page = db.scalar(select(ComicPage).where(ComicPage.script_id == FIXTURE["script_id"], ComicPage.page_no == values["stale_page_no"]))
            page.visual_description = (page.visual_description or "") + " Visible E2E revision."
        if values.get("change_tool"):
            preset = ComicRepository(db).get_image_generation_tool_preset(FIXTURE["tool_id"])
            preset.workflow = {"invalid-current-tool": {"inputs": {}}}
            preset.bindings = {"bindings": []}
        if values.get("restore_tool"):
            preset = ComicRepository(db).get_image_generation_tool_preset(FIXTURE["tool_id"])
            for key, value in ORIGINAL_TOOL.items():
                setattr(preset, key, deepcopy(value))
        if "missing_references" in values:
            for asset in db.scalars(select(VisualAsset)):
                asset.status = ApprovalStatus.DRAFT if values["missing_references"] else ApprovalStatus.APPROVED
        if values.get("corrupt_original"):
            asset = db.scalar(select(VisualAsset).where(VisualAsset.entity_type == VisualEntityType.CHARACTER))
            get_object_store().put(asset.stored_object.key, b"changed original", content_type="image/png")
        if values.get("restore_original"):
            store = get_object_store()
            for object_key, content in ORIGINAL_BYTES.items():
                store.put(object_key, content, content_type="image/png")
        db.commit()
    return {"ok": True}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=args.port, lifespan="off", log_level="warning")
