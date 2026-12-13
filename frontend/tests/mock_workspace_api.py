"""工作台人工验收 mock：仅使用内存数据，不读取真实数据库，不调用生图或 LLM。"""

import argparse
import base64
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

NOW = "2026-10-01T09:00:00Z"
STAMP = dict(created_at=NOW, updated_at=NOW)
PROJECTS = [dict(id=1, title="雾港故事 · 验收项目 A", **STAMP),
            dict(id=2, title="新故事 · 空项目 B", **STAMP)]
CHARACTER = dict(id=11, outline_version_id=21, character_key="hero", name="林夏",
                 visual_type="stylized_human", role="修理师", background="海港旧城区",
                 appearance="短发，明亮眼睛",
                 negative_constraints="保持人物年龄", default_hairstyle="黑色短发",
                 default_clothing="蓝色工作服", default_accessories="工具包",
                 default_color_palette="蓝色、橙色", **STAMP)
OUTLINE = dict(version_id=21, version_no=1, outline="# 雾港故事\n林夏寻找失踪父亲留下的机械钥匙。",
               status="active", confirmed_at=NOW, characters=[CHARACTER], created_at=NOW)
TASK = dict(id=101, project_id=1, outline_version_id=21, status="succeeded", mode="batch",
            total_pages=2, target_page_no=None, user_requirement=None, section_plan=None,
            error_code=None, error_message=None, **STAMP)
SCRIPT_TASKS = [TASK]
SCENE = dict(id=301, task_id=101, scene_key="harbor", name="雾港维修店", location_type="室内",
             time_of_day="清晨", lighting="暖灯", weather="薄雾", environment_details="旧机器与工具架",
             color_palette="暖橙、灰蓝", negative_constraints="无现代霓虹",
             selected_visual_version_id=501, reference_subject_id=51, **STAMP)
SCRIPT_SCENES = [SCENE]
SCRIPT_SECTIONS = [dict(id=201, task_id=101, section_no=1, page_start=1, page_end=2,
                        title="机器的秘密", description="林夏发现线索", status="completed",
                        error_message=None, pages=[], **STAMP)]
SCRIPT_CHARACTER = dict(id=401, task_id=101, section_id=201, section_no=1,
                        outline_character_id=11, outfit_variant_id=601, character_key="hero",
                        name="林夏", section_role="主角", current_hairstyle="黑色短发",
                        current_clothing="蓝色工作服", current_accessories="工具包", current_state="健康",
                        emotion="好奇", temporary_changes="",
                        negative_constraints="人物年龄不变", outline_character=CHARACTER, **STAMP)
SCRIPT_CHARACTERS = [SCRIPT_CHARACTER]
MOCK_PAGE2_ANNOTATIONS = [
    dict(
        rule_id="single_moment",
        rule_name="单一瞬间",
        reason="人物动作同时包含放下扳手、转身和拉开抽屉三个先后动作，超出单一瞬间画面范围。",
        source_path="/pages/2/character_action",
        target_field="character_action",
        quote="放下扳手后转身拉开抽屉检查齿轮",
        revision_suggestions=["将动作收敛为手握扳手弯腰检查桌面上齿轮的单一瞬间"],
        evidence=[
            dict(
                source_path="/pages/2/character_action",
                quote="放下扳手后转身拉开抽屉检查齿轮",
            )
        ],
    ),
    dict(
        rule_id="scene_conditions",
        rule_name="页面条件一致",
        reason="环境条件天气填写为“薄雾”，但画面正文描写了室外倾盆暴雨打湿窗玻璃。",
        source_path="/pages/2/scene_conditions/weather",
        target_field="scene_conditions.weather",
        quote="薄雾",
        revision_suggestions=["将天气条件改为“暴雨”，或将画面窗外天气统一改为清晨薄雾"],
        evidence=[
            dict(
                source_path="/pages/2/scene_conditions/weather",
                quote="薄雾",
            )
        ],
    ),
]
PAGES = [
    dict(
        id=1001,
        project_id=1,
        task_id=101,
        section_id=201,
        section_no=1,
        scene_id=301,
        scene_key="harbor",
        scene_name="雾港维修店",
        reference_subject_id=51,
        reference_subject_name="雾港维修店",
        character_keys=["hero"],
        character_bindings=[
            dict(id=401, name="林夏", outline_character_id=11, outfit_variant_id=601)
        ],
        scene_conditions=dict(time_of_day="清晨", weather="薄雾", lighting="暖灯", atmosphere="静谧"),
        page_no=1,
        summary="第 1 页：林夏在雾港维修店发现旧机器发出微弱的节律声",
        characters="林夏",
        clothing="蓝色工作服",
        scene="雾港维修店工作台前",
        composition="中景平视，暖灯从上方照亮机械外壳",
        character_action="俯身贴近外壳倾听机械运转声",
        dialogue="这声音是谁留下的？",
        status="spec_ready",
        script_source="generated",
        script_review_status="passed",
        script_review_error=None,
        script_review_annotations=[],
        **STAMP,
    ),
    dict(
        id=1002,
        project_id=1,
        task_id=101,
        section_id=201,
        section_no=1,
        scene_id=301,
        scene_key="harbor",
        scene_name="雾港维修店",
        reference_subject_id=51,
        reference_subject_name="雾港维修店",
        character_keys=["hero"],
        character_bindings=[
            dict(id=401, name="林夏", outline_character_id=11, outfit_variant_id=601)
        ],
        scene_conditions=dict(time_of_day="清晨", weather="薄雾", lighting="暖灯", atmosphere="紧张"),
        page_no=2,
        summary="第 2 页：林夏检查工作台上的黄铜齿轮，注意到窗外暴雨敲打圆窗",
        characters="林夏",
        clothing="蓝色工作服，工具包挂在腰侧",
        scene="雾港维修店圆窗与木制工作台，窗外倾盆暴雨",
        composition="斜侧中近景，前景为黄铜齿轮与圆窗雨痕",
        character_action="放下扳手后转身拉开抽屉检查齿轮",
        dialogue="齿轮刻度里刻着父亲的缩写。",
        status="spec_ready",
        script_source="manual",
        script_review_status="failed",
        script_review_error="第 2 页：存在先后动作链；天气条件与画面矛盾；修改意见：将动作收敛为单一瞬间；统一天气条件与画面描述",
        script_review_annotations=list(MOCK_PAGE2_ANNOTATIONS),
        **STAMP,
    ),
]
OUTFITS = [dict(id=601, project_id=1, outline_character_id=11, key="work-outfit", version=1,
                name="维修工作服", garment_components=["蓝色外套", "长裤"], layer_order=["内衫", "外套"],
                colors=["蓝色"], materials=["棉布"], patterns=["无图案"], accessories=["工具包"],
                trigger_tokens=["blue workwear"], negative_constraints="不要改为裙装", status="draft",
                approved_at=None, **STAMP)]
SCENE_VERSIONS = [dict(id=501, project_id=1, script_scene_id=301, version=1, landmarks=["圆窗", "工作台"],
                      spatial_relations={"圆窗": "在工作台左侧"}, camera_presets=["平视中景"],
                      object_states={}, color_palette=["暖橙", "灰蓝"],
                      lighting_state={}, status="draft", approved_at=None, **STAMP)]
ASSETS = []
SUBJECTS = [dict(id=51, project_id=1, entity_type="scene", key="harbor", name="雾港维修店",
                 description="圆窗、旧机器与木制工作台", negative_constraints="不要现代霓虹", **STAMP),
            dict(id=52, project_id=1, entity_type="prop", key="mechanical-key", name="机械钥匙",
                 description="黄铜齿轮形钥匙", negative_constraints="保持齿轮数量", **STAMP)]
VISUAL_PROFILES = {}


def visual_profiles(project_id, data):
    category = data["entity_type"]
    identities = [("character", data["entity_id"])] if category == "character" else [("scene_subject" if category == "scene" else "prop_subject", data["reference_subject_id"])]
    if data.get("outfit_variant_id"): identities.append(("outfit", data["outfit_variant_id"]))
    if category == "scene" and data.get("entity_id"): identities.append(("scene_version", data["entity_id"]))
    profiles = []
    for kind, owner_id in identities:
        key = (project_id, kind, owner_id)
        if key not in VISUAL_PROFILES or data.get("refresh_visual_profiles"):
            previous = VISUAL_PROFILES.get(key)
            roles = ["identity_face", "identity_full_body", "identity_side", "identity_back"] if kind in ("character", "outfit") else ["prop_reference" if kind == "prop_subject" else "scene_master"]
            texts = dict(character="Black hair.", outfit="Blue workwear.", scene_subject="Brick walls and a round window.", scene_version="Warm lamps at night.", prop_subject="A closed bronze watch case.")
            alternatives = [dict(natural=texts[kind], tags=[texts[kind].strip(".").lower()])]
            if kind == "character": alternatives.append(dict(natural="Cool brown hair.", tags=["cool brown hair"]))
            facts = [dict(kind="head" if kind == "character" else "clothing" if kind == "outfit" else "environment" if kind.startswith("scene") else "shape",
                attribute="hair_color" if kind == "character" else kind, polarity="required", must_keep=True,
                source_field="default_hairstyle" if kind == "character" else "description", source_excerpt="黑或冷褐发" if kind == "character" else texts[kind],
                views=roles if kind != "outfit" else roles[1:], options=alternatives, selected=0, default_index=0,
                default_is_explicit=False, selection_reason="No explicit default; use the first candidate.")]
            VISUAL_PROFILES[key] = dict(id=previous["id"] if previous else 7000+len(VISUAL_PROFILES), project_id=project_id,
                kind=kind, owner_id=owner_id, revision=previous["revision"]+1 if previous else 1, source_hash="a"*64,
                format_version=1, data=dict(human=kind == "character", facts=facts))
        profiles.append(VISUAL_PROFILES[key])
    return profiles


REFERENCE_TASKS = []
CONSISTENCY_TASKS = []
JOBS = []
JOB_EVENTS = {}
JOB_LOCK = threading.RLock()
ACTIVE_JOB_STATUSES = {"queued", "running"}
TERMINAL_JOB_STATUSES = {"succeeded", "failed", "suspended"}
REFERENCE_ROLES = {"character": ["identity_face", "identity_full_body", "identity_side", "identity_back"],
                   "scene": ["scene_master"], "prop": ["prop_reference"]}
REF_TASK = dict(id=801, project_id=1, outline_character_id=11, character_name="林夏", tool_preset_id=1,
                tool_name="模拟生图工具", status="succeeded", candidate_count=1,
                prompt_type="natural_language", prompts={}, progress={"completed": 3, "failed": 0, "total": 3},
                approved_candidate_index=None, error_code=None,
                finished_at=NOW, candidates=[], **STAMP)
REFERENCE_TASKS.append(dict(REF_TASK, entity_type="character", entity_id=11, entity_key="hero", reference_subject_id=None,
                           outfit_variant_id=None, selected_roles=REFERENCE_ROLES["character"][:3], source_asset_ids=[], subject_name="林夏"))
TOOL = dict(id=1, name="模拟生图工具", provider="openai_images_compatible", prompt_type="natural_language",
            description="验收用，不会向外部发送请求", is_default=True, capabilities={"features": ["txt2img", "seed"]},
            bindings={}, api_base_url="http://mock.invalid", endpoint_path="/images/generations",
            api_key=None, model="mock", size="1024x1024", response_format="b64_json",
            comfy_base_url=None, workflow_json=None,
            seed_field_name=None, negative_prompt_field_name=None, extra_body_json=None, **STAMP)
BATCH = dict(id=901, project_id=1, page_id=None, script_task_id=101, tool_preset_id=1, parent_task_id=None,
             task_kind="batch", seed_strategy="shared_candidate", candidate_count=1,
             comfy_prompt_id=None, status="succeeded", batch_size=1, error_code=None, error_message=None, **STAMP)
BATCHES = [BATCH]
COMPILATION = dict(id=1001, task_id=101, source_hash="mock", status="succeeded",
                   total_pages=2, completed_pages=2, total_specs=6, completed_specs=6,
                   failed_pages=[], error_code=None, error_message=None, **STAMP)
COMPILATIONS = [COMPILATION]
PRESETS = [dict(id=i, name=name, kind=kind, content="模拟规划规则", tag_content="bad anatomy",
                natural_language_content="避免人物数量错误", description="验收配置", is_default=True, **STAMP)
           for i, name, kind in [(1, "画面规划规则", "shot_planner_system_prompt"), (2, "避免内容", "negative_prompt")]]
# 内存图片是普通测试图；上传仅核对 multipart 的人物归属和用途，不保存到生产 outputs。
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1kAAAAASUVORK5CYII=")


def planned_references():
    """仅展示本页人物和明确绑定的场景，避免模拟页面把无关新条目当作实际选图。"""
    approved = [asset for asset in ASSETS if asset["project_id"] == 1 and asset["status"] == "approved"]
    selected = []
    faces = [asset for asset in approved if asset["entity_type"] == "character" and asset.get("entity_id") == 11 and asset["role"] == "identity_face"]
    if faces:
        selected.append((faces[0], CHARACTER, "identity", "reference.selection.view_match"))
    subject = next((item for item in SUBJECTS if item["id"] == SCENE["reference_subject_id"]), None)
    scene_assets = [asset for asset in approved if asset["entity_type"] == "scene" and asset.get("reference_subject_id") == SCENE["reference_subject_id"] and asset.get("entity_id") in (None, SCENE["selected_visual_version_id"])]
    if scene_assets and subject:
        asset = next((item for item in scene_assets if item.get("entity_id") == SCENE["selected_visual_version_id"]), scene_assets[0])
        selected.append((asset, subject, "scene", "reference.selection.scene_version" if asset.get("entity_id") else "reference.selection.scene_subject"))
    return {"schema_version": 1, "items": [dict(asset, asset_id=asset["id"], order=index,
        owner={"category": asset["entity_type"], "id": owner["id"], "key": owner.get("character_key") or owner["key"], "name": owner["name"]},
        purpose=purpose, reason="Use the confirmed reference for this page", reason_code=reason_code, is_primary=True)
        for index, (asset, owner, purpose, reason_code) in enumerate(selected, 1)], "omitted": [], "fallbacks": []}


def mock_comic_image(page_id, selected_image_id=None):
    image_id = page_id + 9000
    return dict(id=image_id, page_id=page_id, generation_run_id=1901, artifact_index=1,
        object_id=1200, object_url="/api/objects/1200/content", seed=1,
        workflow_name=TOOL["name"], prompt="模拟结果", negative_prompt="", score=None, sha256="mock",
        width=1, height=1, is_selected=(selected_image_id == image_id), created_at=NOW)


SELECTED_IMAGE_BY_PAGE = {}
GENERATED_PAGE_IDS = set()


def build_generation_page_payload(p, *, planned_items, ref_items):
    selected_image_id = SELECTED_IMAGE_BY_PAGE.get(p["id"])
    has_images = bool(planned_items) or selected_image_id is not None or p["id"] in GENERATED_PAGE_IDS
    return dict(
        page_id=p["id"],
        page_no=p["page_no"],
        prompt_type="natural_language",
        positive_prompt="林夏检查机器",
        status="image_selected" if selected_image_id is not None else "spec_ready",
        selected_image_id=selected_image_id,
        latest_spec_id=2000,
        spec_stale=False,
        spec_warnings=[],
        completed_candidates=1 if has_images else 0,
        images=[mock_comic_image(p["id"], selected_image_id)] if has_images else [],
        script_summary=p.get("summary"),
        script_character_action=p.get("character_action"),
        script_dialogue=p.get("dialogue"),
        reference_images=ref_items,
    )


def set_reference_asset_status(asset, status):
    """离线模拟同用途同范围互斥确认；原图与转存关联保留以支持重新确认。"""
    def same_slot(peer):
        if any(peer.get(key) != asset.get(key) for key in ("project_id", "entity_type", "role", "entity_id")):
            return False
        if asset["entity_type"] == "character":
            return asset["role"] == "identity_face" or peer.get("outfit_variant_id") == asset.get("outfit_variant_id")
        return peer.get("reference_subject_id") == asset.get("reference_subject_id")
    if status == "approved":
        for peer in ASSETS:
            if peer["id"] != asset["id"] and peer["status"] == "approved" and same_slot(peer):
                peer.update(status="draft", approved_at=None)
    asset.update(status=status, approved_at=NOW if status == "approved" else None)
    by_id = {item["id"]: item for item in ASSETS}
    for task in REFERENCE_TASKS:
        for candidate in task["candidates"]:
            for run in candidate["roles"].values():
                for image in run["images"]:
                    target = by_id.get(image.get("promoted_asset_id"))
                    image["promoted_asset_status"] = target["status"] if target else None
                run["review_status"] = "approved" if any(image["promoted_asset_status"] == "approved" for image in run["images"]) else "draft"


def append_mock_job_event(job_id, event_type, data):
    with JOB_LOCK:
        events = JOB_EVENTS.setdefault(job_id, [])
        event = dict(seq=len(events) + 1, type=event_type, data=data)
        events.append(event)
        return event


def create_mock_job(*, kind, lane, project_id, target_type, target_id, status="succeeded", events=None):
    with JOB_LOCK:
        job_id = 5000 + len(JOBS) + 1
        job = dict(
            id=job_id,
            kind=kind,
            lane=lane,
            project_id=project_id,
            target_type=target_type,
            target_id=target_id,
            status=status,
            cancel_requested=False,
            error_code=None,
            error_params={},
            attempt=1 if status != "queued" else 0,
            started_at=NOW if status != "queued" else None,
            finished_at=NOW if status in TERMINAL_JOB_STATUSES else None,
            **STAMP,
        )
        JOBS.insert(0, job)
        JOB_EVENTS[job_id] = []
        for event_type, payload in (events or []):
            append_mock_job_event(job_id, event_type, payload)
        return job


def _reference_run_image(run):
    image_id = run["id"]
    return dict(
        id=image_id,
        artifact_index=1,
        object_id=image_id,
        object_url=f"/api/objects/{image_id}/content",
        sha256="mock",
        width=1,
        height=1,
        promoted_asset_id=None,
    )


def _complete_reference_runs_now(task):
    total = 0
    for candidate in task["candidates"]:
        for run in candidate["roles"].values():
            total += 1
            if run["status"] != "succeeded" or not run["images"]:
                image = _reference_run_image(run)
                run["status"] = "succeeded"
                run["images"] = [image]
                run["primary_image"] = image
                run["finished_at"] = NOW
        candidate["status"] = "succeeded"
    task["status"] = "succeeded"
    task["finished_at"] = NOW
    task["progress"] = dict(completed=total, failed=0, total=total)


def _start_reference_job(task, *, job_delay=0.0):
    task_id = task["id"]
    if job_delay <= 0:
        with JOB_LOCK:
            _complete_reference_runs_now(task)
            progress_snapshot = dict(task["progress"])
        job = create_mock_job(
            kind="reference_generation",
            lane="render",
            project_id=task["project_id"],
            target_type="reference_generation_task",
            target_id=task_id,
            status="succeeded",
            events=[
                ("status", {"status": "running", "attempt": 1}),
                ("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": task_id, "progress": progress_snapshot}}),
            ],
        )
        return job

    with JOB_LOCK:
        task["status"] = "pending"
        pending_runs = []
        completed_initial = 0
        total = 0
        for candidate in task["candidates"]:
            for role, run in candidate["roles"].items():
                total += 1
                if run["status"] == "succeeded" and run["images"]:
                    completed_initial += 1
                else:
                    pending_runs.append((candidate["candidate_index"], role, run, _reference_run_image(run)))
        task["progress"] = dict(completed=completed_initial, failed=0, total=total)

    job = create_mock_job(
        kind="reference_generation",
        lane="render",
        project_id=task["project_id"],
        target_type="reference_generation_task",
        target_id=task_id,
        status="queued",
    )

    def _run_reference_job():
        time.sleep(job_delay)
        with JOB_LOCK:
            if job["status"] != "queued" or job["cancel_requested"]:
                return
            job["status"] = "running"
            job["attempt"] = 1
            job["started_at"] = NOW
            task["status"] = "running"
            append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
        completed = completed_initial
        for candidate_index, role, run, image in pending_runs:
            with JOB_LOCK:
                if job["cancel_requested"]:
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    task["status"] = "suspended"
                    append_mock_job_event(job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}})
                    return
            time.sleep(job_delay)
            with JOB_LOCK:
                run["status"] = "succeeded"
                run["images"] = [image]
                run["primary_image"] = image
                run["finished_at"] = NOW
                completed += 1
                task["progress"] = dict(completed=completed, failed=0, total=total)
                append_mock_job_event(
                    job["id"],
                    "progress",
                    {
                        "task_id": task_id,
                        "run_id": run["id"],
                        "candidate_index": candidate_index,
                        "role": role,
                        "error_code": None,
                        "progress": dict(task["progress"]),
                    },
                )
        with JOB_LOCK:
            for candidate in task["candidates"]:
                candidate["status"] = "succeeded"
            task["status"] = "succeeded"
            task["finished_at"] = NOW
            job["status"] = "succeeded"
            job["finished_at"] = NOW
            append_mock_job_event(
                job["id"],
                "status",
                {
                    "status": "succeeded",
                    "error_code": None,
                    "error_params": {},
                    "result": {"task_id": task_id, "progress": dict(task["progress"])},
                },
            )

    threading.Thread(target=_run_reference_job, daemon=True).start()
    return job


def create_reference_mock_task(project_id, data, *, job_delay=0.0):
    """单张和批量验收共用内存候选，返回与真实后端一致的 (task, job) 二元组。"""
    subject = next((item for item in SUBJECTS if item["id"] == data.get("reference_subject_id")), None)
    name = subject["name"] if subject else CHARACTER["name"]
    sources = data.get("source_asset_ids", []) if data.get("source_mode") == "manual" else []
    with JOB_LOCK:
        task_id = 1800 + len(REFERENCE_TASKS)
        candidates = []
        for index in range(1, data["candidate_count"] + 1):
            roles = {}
            for offset, role in enumerate(data["roles"]):
                image_id = task_id * 100 + index * 10 + offset
                image = dict(id=image_id, artifact_index=1, object_id=image_id, object_url=f"/api/objects/{image_id}/content",
                             sha256="mock", width=1, height=1, promoted_asset_id=None)
                run_status = "pending" if job_delay > 0 else "succeeded"
                roles[role] = dict(id=image_id, candidate_index=index, role=role, seed=index, provider="openai_images_compatible",
                                   prompt_type="natural_language", positive_prompt=data["prompts"][role]["positive"], negative_prompt=data["prompts"][role]["negative"],
                                   status=run_status, review_status="draft", seed_applied=False, external_request_id="mock", degradations=[], error_code=None,
                                   images=[] if job_delay > 0 else [image], primary_image=None if job_delay > 0 else image, finished_at=None if job_delay > 0 else NOW, **STAMP)
            candidates.append(dict(candidate_index=index, seed=index, status="pending" if job_delay > 0 else "succeeded", roles=roles))
        total = len(data["roles"]) * data["candidate_count"]
        initial_status = "pending" if job_delay > 0 else "succeeded"
        task = dict(id=task_id, project_id=project_id, entity_type=data["entity_type"], entity_id=data.get("entity_id"),
                    entity_key=subject["key"] if subject else "hero", reference_subject_id=data.get("reference_subject_id"),
                    outfit_variant_id=data.get("outfit_variant_id"), outline_character_id=data.get("entity_id") if data["entity_type"] == "character" else None,
                    subject_name=name, tool_preset_id=1, tool_name=TOOL["name"], status=initial_status, candidate_count=data["candidate_count"],
                    selected_roles=data["roles"], source_asset_ids=sources, prompt_type="natural_language", prompts=data["prompts"],
                    progress=dict(completed=0 if job_delay > 0 else total, failed=0, total=total), error_code=None, candidates=candidates, **STAMP)
        REFERENCE_TASKS.insert(0, task)
    job = _start_reference_job(task, job_delay=job_delay)
    return task, job


def create_consistency_mock_task(batch_task_id, *, job_delay=0.0):
    task_id = 2600 + len(CONSISTENCY_TASKS) + 1
    initial_status = "pending" if job_delay > 0 else "succeeded"
    track = dict(
        id=task_id * 10 + 1,
        evaluation_task_id=task_id,
        candidate_index=1,
        status="pending" if job_delay > 0 else "passed",
        passed=job_delay <= 0,
        image_ids={"1001": 10001, "1002": 10002},
        metrics={"cids_cross": 0.82, "cids_self": 0.85, "csd_cross": 0.78, "csd_self": 0.8, "occm": 95.0, "copy_paste": 0.12} if job_delay <= 0 else {},
        details={},
        error_code=None,
        error_message=None,
        adopted_at=None,
        **STAMP,
    )
    task = dict(
        id=task_id,
        batch_task_id=batch_task_id,
        script_task_id=BATCH["script_task_id"],
        status=initial_status,
        source_hash="mock",
        thresholds=dict(cids_cross_min=0.5, cids_self_min=0.5, csd_cross_min=0.5, csd_self_min=0.5, occm_min=0.5, copy_paste_max=0.5),
        metric_version="mock",
        progress={"phase": "completed", "completed_tracks": 1, "total_tracks": 1} if job_delay <= 0 else {"phase": "waiting_comfyui", "completed": 0},
        error_code=None,
        error_message=None,
        finished_at=NOW if job_delay <= 0 else None,
        tracks=[track],
        **STAMP,
    )
    CONSISTENCY_TASKS.insert(0, task)
    job = create_mock_job(
        kind="consistency_evaluation",
        lane="eval",
        project_id=BATCH["project_id"],
        target_type="consistency_evaluation_task",
        target_id=task_id,
        status="queued" if job_delay > 0 else "succeeded",
        events=[] if job_delay > 0 else [
            ("status", {"status": "running", "attempt": 1}),
            ("progress", {"task_id": task_id, "phase": "vistorybench", "completed": 1, "total": 1}),
            ("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": task_id, "progress": task["progress"]}}),
        ],
    )
    if job_delay > 0:
        def _run_eval_job():
            time.sleep(job_delay)
            with JOB_LOCK:
                if job["status"] != "queued" or job["cancel_requested"]:
                    return
                job["status"] = "running"
                job["attempt"] = 1
                job["started_at"] = NOW
                task["status"] = "waiting_resource"
                append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
                append_mock_job_event(job["id"], "progress", {"task_id": task_id, "phase": "waiting_comfyui", "completed": 0})
            time.sleep(job_delay)
            with JOB_LOCK:
                if job["cancel_requested"]:
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    task["status"] = "suspended"
                    task["progress"] = {"phase": "suspended"}
                    append_mock_job_event(job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}})
                    return
                task["status"] = "running"
                task["progress"] = {"phase": "vistorybench", "completed": 0, "total": 1}
                append_mock_job_event(job["id"], "progress", {"task_id": task_id, **task["progress"]})
            time.sleep(job_delay)
            with JOB_LOCK:
                if job["cancel_requested"]:
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    task["status"] = "suspended"
                    task["progress"] = {"phase": "suspended"}
                    append_mock_job_event(job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}})
                    return
                track["status"] = "passed"
                track["passed"] = True
                track["metrics"] = {"cids_cross": 0.82, "cids_self": 0.85, "csd_cross": 0.78, "csd_self": 0.8, "occm": 95.0, "copy_paste": 0.12}
                task["status"] = "succeeded"
                task["finished_at"] = NOW
                task["progress"] = {"phase": "completed", "completed_tracks": 1, "total_tracks": 1}
                job["status"] = "succeeded"
                job["finished_at"] = NOW
                append_mock_job_event(job["id"], "progress", {"task_id": task_id, **task["progress"]})
                append_mock_job_event(job["id"], "status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": task_id, "progress": dict(task["progress"])}})

        threading.Thread(target=_run_eval_job, daemon=True).start()
    return task, job


def create_image_spec_compile_mock_task(task_id, *, job_delay=0.0):
    with JOB_LOCK:
        comp_id = 1001 + len(COMPILATIONS)
        total_pages = len(PAGES)
        total_specs = total_pages * 3
        comp = dict(
            id=comp_id,
            task_id=task_id,
            source_hash="mock",
            status="pending" if job_delay > 0 else "succeeded",
            total_pages=total_pages,
            completed_pages=0 if job_delay > 0 else total_pages,
            total_specs=total_specs,
            completed_specs=0 if job_delay > 0 else total_specs,
            failed_pages=[],
            error_code=None,
            error_message=None,
            **STAMP,
        )
        COMPILATIONS.insert(0, comp)
        comp_snapshot = json.loads(json.dumps(comp))
    if job_delay <= 0:
        job = create_mock_job(
            kind="image_spec_compile",
            lane="llm",
            project_id=1,
            target_type="image_spec_compilation",
            target_id=comp_id,
            status="succeeded",
            events=[
                ("status", {"status": "running", "attempt": 1}),
                ("progress", {"kind": "start", "task_id": task_id, "compilation_id": comp_id, "total_pages": total_pages, "completed_pages": 0, "completed": 0, "total": total_specs, "completed_specs": 0, "total_specs": total_specs, "failed_pages": []}),
                ("progress", {"kind": "page_done", "task_id": task_id, "compilation_id": comp_id, "total_pages": total_pages, "completed_pages": total_pages, "completed": total_specs, "total": total_specs, "completed_specs": total_specs, "total_specs": total_specs, "failed_pages": []}),
                ("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"compilation_id": comp_id, "task_id": task_id, "progress": {"completed": total_specs, "total": total_specs, "completed_specs": total_specs, "total_specs": total_specs, "completed_pages": total_pages, "total_pages": total_pages, "failed_pages": []}}}),
            ],
        )
        with JOB_LOCK:
            job_snapshot = dict(job)
    else:
        job = create_mock_job(
            kind="image_spec_compile",
            lane="llm",
            project_id=1,
            target_type="image_spec_compilation",
            target_id=comp_id,
            status="queued",
            events=[],
        )
        with JOB_LOCK:
            job_snapshot = dict(job)

        def _run_compile():
            time.sleep(min(0.15, job_delay / 3))
            with JOB_LOCK:
                if job["status"] != "queued":
                    return
                job["status"] = "running"
                job["attempt"] = 1
                job["started_at"] = NOW
                comp["status"] = "running"
                append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
                append_mock_job_event(job["id"], "progress", {"kind": "start", "task_id": task_id, "compilation_id": comp_id, "total_pages": total_pages, "completed_pages": 0, "completed": 0, "total": total_specs, "completed_specs": 0, "total_specs": total_specs, "failed_pages": []})
            time.sleep(job_delay)
            with JOB_LOCK:
                if job["cancel_requested"]:
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    comp["status"] = "suspended"
                    append_mock_job_event(job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}})
                    return
                comp["status"] = "succeeded"
                comp["completed_pages"] = total_pages
                comp["completed_specs"] = total_specs
                job["status"] = "succeeded"
                job["finished_at"] = NOW
                append_mock_job_event(job["id"], "progress", {"kind": "page_done", "task_id": task_id, "compilation_id": comp_id, "total_pages": total_pages, "completed_pages": total_pages, "completed": total_specs, "total": total_specs, "completed_specs": total_specs, "total_specs": total_specs, "failed_pages": []})
                append_mock_job_event(job["id"], "status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"compilation_id": comp_id, "task_id": task_id, "progress": {"completed": total_specs, "total": total_specs, "completed_specs": total_specs, "total_specs": total_specs, "completed_pages": total_pages, "total_pages": total_pages, "failed_pages": []}}})

        threading.Thread(target=_run_compile, daemon=True).start()
    return comp_snapshot, job_snapshot


def create_image_generation_mock_task(*, script_task_id, payload, existing_batch=None, page_id=None, job_delay=0.0):
    requested_page_ids = payload.get("page_ids")
    if page_id is not None:
        selected_page_ids = {page_id}
    elif isinstance(requested_page_ids, list) and requested_page_ids:
        selected_page_ids = {int(pid) for pid in requested_page_ids}
    else:
        selected_page_ids = None
    with JOB_LOCK:
        target_pages = [p for p in PAGES if selected_page_ids is None or p["id"] in selected_page_ids]
        if existing_batch is not None:
            batch = existing_batch
            candidates = max(1, int(batch.get("candidate_count", 1)))
            batch["status"] = "pending" if job_delay > 0 else "succeeded"
        else:
            batch_id = 901 + len(BATCHES)
            candidates = max(1, int(payload.get("candidates_per_page", 1)))
            total_cand = len(target_pages) * candidates
            batch = dict(
                id=batch_id,
                project_id=1,
                page_id=page_id if page_id is not None else (target_pages[0]["id"] if len(target_pages) == 1 else None),
                script_task_id=script_task_id,
                tool_preset_id=int(payload.get("tool_preset_id", 1)),
                parent_task_id=None,
                task_kind="batch",
                seed_strategy=payload.get("seed_strategy", "per_page"),
                candidate_count=candidates,
                comfy_prompt_id=None,
                status="pending" if job_delay > 0 else "succeeded",
                batch_size=total_cand,
                error_code=None,
                error_message=None,
                progress={"completed_candidates": 0 if job_delay > 0 else total_cand, "images_count": 0 if job_delay > 0 else total_cand, "latest_image_id": None, "active_runs": 1 if job_delay > 0 else 0},
                **STAMP,
            )
            BATCHES.insert(0, batch)
        batch_id = batch["id"]
        total_pages = len(target_pages)
        total_candidates = max(batch["batch_size"], total_pages * candidates)
        batch_snapshot = json.loads(json.dumps(batch))
    if job_delay <= 0:
        events = [
            ("status", {"status": "running", "attempt": 1}),
            ("progress", {"stage": "start", "task_id": batch_id, "script_task_id": script_task_id, "total": total_pages, "completed": 0, "succeeded": 0, "failed": 0, "batch_size": total_candidates, "total_candidates": total_candidates, "completed_candidates": 0}),
        ]
        completed_cand = 0
        for idx, page in enumerate(target_pages, start=1):
            GENERATED_PAGE_IDS.add(page["id"])
            for _cand in range(candidates):
                completed_cand += 1
                img = mock_comic_image(page["id"])
                events.append(("progress", {"stage": "image", "task_id": batch_id, "script_task_id": script_task_id, "page_id": page["id"], "page_no": page["page_no"], "image": img, "completed": idx - 1, "succeeded": idx - 1, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}))
            events.append(("progress", {"stage": "page_done", "task_id": batch_id, "script_task_id": script_task_id, "page_id": page["id"], "page_no": page["page_no"], "completed": idx, "succeeded": idx, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}))
        events.append(("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": batch_id, "script_task_id": script_task_id, "total": total_pages, "succeeded": total_pages, "failed": 0, "progress": {"completed": total_pages, "succeeded": total_pages, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}}}))
        job = create_mock_job(
            kind="image_generation",
            lane="render",
            project_id=1,
            target_type="generation_task",
            target_id=batch_id,
            status="succeeded",
            events=events,
        )
        with JOB_LOCK:
            job_snapshot = dict(job)
    else:
        job = create_mock_job(
            kind="image_generation",
            lane="render",
            project_id=1,
            target_type="generation_task",
            target_id=batch_id,
            status="queued",
            events=[],
        )
        with JOB_LOCK:
            job_snapshot = dict(job)

        def _run_gen():
            time.sleep(min(0.15, job_delay / 3))
            with JOB_LOCK:
                if job["status"] != "queued":
                    return
                job["status"] = "running"
                job["attempt"] = 1
                job["started_at"] = NOW
                batch["status"] = "running"
                append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
                append_mock_job_event(job["id"], "progress", {"stage": "start", "task_id": batch_id, "script_task_id": script_task_id, "total": total_pages, "completed": 0, "succeeded": 0, "failed": 0, "batch_size": total_candidates, "total_candidates": total_candidates, "completed_candidates": 0})
            time.sleep(job_delay)
            with JOB_LOCK:
                if job["cancel_requested"]:
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    batch["status"] = "suspended"
                    append_mock_job_event(job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}})
                    return
                batch["status"] = "succeeded"
                completed_cand = 0
                last_img_id = None
                for idx, page in enumerate(target_pages, start=1):
                    GENERATED_PAGE_IDS.add(page["id"])
                    for _cand in range(candidates):
                        completed_cand += 1
                        img = mock_comic_image(page["id"])
                        last_img_id = img["id"]
                        append_mock_job_event(job["id"], "progress", {"stage": "image", "task_id": batch_id, "script_task_id": script_task_id, "page_id": page["id"], "page_no": page["page_no"], "image": img, "completed": idx - 1, "succeeded": idx - 1, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates})
                    append_mock_job_event(job["id"], "progress", {"stage": "page_done", "task_id": batch_id, "script_task_id": script_task_id, "page_id": page["id"], "page_no": page["page_no"], "completed": idx, "succeeded": idx, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates})
                batch["progress"] = {"completed_candidates": completed_cand, "images_count": completed_cand, "latest_image_id": last_img_id, "active_runs": 0}
                job["status"] = "succeeded"
                job["finished_at"] = NOW
                append_mock_job_event(job["id"], "status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": batch_id, "script_task_id": script_task_id, "total": total_pages, "succeeded": total_pages, "failed": 0, "progress": {"completed": total_pages, "succeeded": total_pages, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}}})

        threading.Thread(target=_run_gen, daemon=True).start()
    return batch_snapshot, job_snapshot


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send(self, data, status=200):
        content = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def prepare_reference_preview(self, project_id, data):
        """模拟后端线程中的摘要准备，保持真实批量 SSE 协议。"""
        time.sleep(getattr(self.server, "prompt_delay", 0))
        if data["entity_type"] == "prop" and getattr(self.server, "fail_prop_once", False):
            self.server.fail_prop_once = False
            raise ValueError("mock extraction failure")
        profiles = visual_profiles(project_id, data)
        prompts = {role: dict(positive="One " + role.replace("_", " ") + " reference. " + " ".join(
            fact["options"][fact["selected"]]["natural"] for profile in profiles for fact in profile["data"]["facts"] if role in fact["views"]),
            negative="Additional subjects, collage, captions") for role in data["roles"]}
        sources = data.get("source_asset_ids", []) if data.get("source_mode") == "manual" else []
        return dict(prompt_type="natural_language", prompts=prompts, source_asset_ids=sources, visual_profiles=profiles)

    def start_reference_prompt_batch_job(self, project_id, items):
        """把参考图批量提示词准备模拟为 llm 通道后台 Job，返回 202 { job } 并通过 /api/jobs/{id}/events 推送。"""
        with JOB_LOCK:
            has_active = any(
                item["target_type"] == "comic_project"
                and item["target_id"] == project_id
                and item["status"] in ACTIVE_JOB_STATUSES
                for item in JOBS
            )
        if has_active:
            return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)

        prompt_delay = getattr(self.server, "prompt_delay", 0.0)
        job_delay = getattr(self.server, "job_delay", 0.0)
        effective_delay = max(prompt_delay, job_delay)

        if effective_delay <= 0:
            completed = failed = 0
            events = [
                ("status", {"status": "running", "attempt": 1}),
                ("progress", {"kind": "accepted", "project_id": project_id, "total": len(items), "completed": 0, "failed": 0, "concurrency": 5}),
            ]
            first_error = None
            for index, item in enumerate(items):
                events.append(("progress", {"kind": "item", "project_id": project_id, "index": index, "status": "running", "completed": completed, "failed": failed, "total": len(items)}))
                try:
                    preview = self.prepare_reference_preview(project_id, item)
                    completed += 1
                    events.append(("progress", {"kind": "item", "project_id": project_id, "index": index, "status": "succeeded", "preview": preview, "completed": completed, "failed": failed, "total": len(items)}))
                except ValueError:
                    failed += 1
                    first_error = first_error or "reference.profile_extraction_failed"
                    events.append(("progress", {"kind": "item", "project_id": project_id, "index": index, "status": "failed", "error_code": "reference.profile_extraction_failed", "error_params": {}, "completed": completed, "failed": failed, "total": len(items)}))
            final_status = "failed" if failed > 0 else "succeeded"
            summary = {"project_id": project_id, "total": len(items), "completed": completed, "failed": failed, "progress": {"completed": completed, "failed": failed, "total": len(items)}}
            if failed > 0:
                events.append(("error", {"error_code": first_error, "error_params": {}}))
            events.append(("status", {"status": final_status, "error_code": first_error, "error_params": {}, "result": summary}))
            job = create_mock_job(
                kind="reference_prompt_batch",
                lane="llm",
                project_id=project_id,
                target_type="comic_project",
                target_id=project_id,
                status=final_status,
                events=events,
            )
            if first_error:
                job["error_code"] = first_error
            return self.send({"job": dict(job)}, 202)

        job = create_mock_job(
            kind="reference_prompt_batch",
            lane="llm",
            project_id=project_id,
            target_type="comic_project",
            target_id=project_id,
            status="queued",
        )
        server_ref = self.server

        def _run_batch():
            time.sleep(min(effective_delay, 0.05))
            with JOB_LOCK:
                if job["status"] != "queued" or job["cancel_requested"]:
                    return
                job["status"] = "running"
                job["attempt"] = 1
                job["started_at"] = NOW
                append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
                append_mock_job_event(job["id"], "progress", {"kind": "accepted", "project_id": project_id, "total": len(items), "completed": 0, "failed": 0, "concurrency": 5})
            completed = failed = 0
            first_error = None
            for index, item in enumerate(items):
                with JOB_LOCK:
                    if job["cancel_requested"]:
                        summary = {"project_id": project_id, "total": len(items), "completed": completed, "failed": failed, "progress": {"completed": completed, "failed": failed, "total": len(items)}}
                        job["status"] = "suspended"
                        job["finished_at"] = NOW
                        append_mock_job_event(job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}, "result": summary})
                        return
                    append_mock_job_event(job["id"], "progress", {"kind": "item", "project_id": project_id, "index": index, "status": "running", "completed": completed, "failed": failed, "total": len(items)})
                time.sleep(effective_delay)
                try:
                    if item["entity_type"] == "prop" and getattr(server_ref, "fail_prop_once", False):
                        server_ref.fail_prop_once = False
                        raise ValueError("mock extraction failure")
                    profiles = visual_profiles(project_id, item)
                    prompts = {role: dict(positive="One " + role.replace("_", " ") + " reference. " + " ".join(
                        fact["options"][fact["selected"]]["natural"] for profile in profiles for fact in profile["data"]["facts"] if role in fact["views"]),
                        negative="Additional subjects, collage, captions") for role in item["roles"]}
                    sources = item.get("source_asset_ids", []) if item.get("source_mode") == "manual" else []
                    preview = dict(prompt_type="natural_language", prompts=prompts, source_asset_ids=sources, visual_profiles=profiles)
                    with JOB_LOCK:
                        completed += 1
                        append_mock_job_event(job["id"], "progress", {"kind": "item", "project_id": project_id, "index": index, "status": "succeeded", "preview": preview, "completed": completed, "failed": failed, "total": len(items)})
                except ValueError:
                    with JOB_LOCK:
                        failed += 1
                        first_error = first_error or "reference.profile_extraction_failed"
                        append_mock_job_event(job["id"], "progress", {"kind": "item", "project_id": project_id, "index": index, "status": "failed", "error_code": "reference.profile_extraction_failed", "error_params": {}, "completed": completed, "failed": failed, "total": len(items)})
            with JOB_LOCK:
                final_status = "failed" if failed > 0 else "succeeded"
                summary = {"project_id": project_id, "total": len(items), "completed": completed, "failed": failed, "progress": {"completed": completed, "failed": failed, "total": len(items)}}
                job["status"] = final_status
                job["error_code"] = first_error
                job["finished_at"] = NOW
                if failed > 0:
                    append_mock_job_event(job["id"], "error", {"error_code": first_error, "error_params": {}})
                append_mock_job_event(job["id"], "status", {"status": final_status, "error_code": first_error, "error_params": {}, "result": summary})

        threading.Thread(target=_run_batch, daemon=True).start()
        return self.send({"job": dict(job)}, 202)

    def stream_outline_chat(self, data):
        """模拟交互式逐 token 大纲对话，并在结束后提交 outline_snapshot 后台 Job。"""
        thread_id = str(data.get("thread_id", "mock-1"))
        message = str(data.get("message", ""))
        match = re.search(r"(\d+)$", thread_id)
        pid = int(match[1]) if match else 1
        session_id = pid
        with JOB_LOCK:
            has_active = any(
                item["target_type"] == "conversation_session"
                and item["target_id"] == session_id
                and item["status"] in ACTIVE_JOB_STATUSES
                for item in JOBS
            )
        if has_active:
            return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)

        updated_version = dict(
            OUTLINE,
            version_id=OUTLINE["version_id"] + 1,
            version_no=OUTLINE["version_no"] + 1,
            outline=f"{OUTLINE['outline']}\n\n补充：{message}",
            confirmed_at=None,
        )
        job_delay = getattr(self.server, "job_delay", 0.0)
        if job_delay <= 0:
            snapshot_job = create_mock_job(
                kind="outline_snapshot",
                lane="llm",
                project_id=pid,
                target_type="conversation_session",
                target_id=session_id,
                status="succeeded",
                events=[
                    ("status", {"status": "running", "attempt": 1}),
                    ("progress", {"kind": "extracting_characters", "session_id": session_id, "project_id": pid, "thread_id": thread_id}),
                    ("progress", {"kind": "outline_saved", "session_id": session_id, "project_id": pid, "thread_id": thread_id, "outline": updated_version}),
                    ("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"session_id": session_id, "project_id": pid, "thread_id": thread_id, "version_id": updated_version["version_id"], "outline": updated_version}}),
                ],
            )
        else:
            snapshot_job = create_mock_job(
                kind="outline_snapshot",
                lane="llm",
                project_id=pid,
                target_type="conversation_session",
                target_id=session_id,
                status="queued",
            )

            def _run_snapshot():
                time.sleep(job_delay)
                with JOB_LOCK:
                    if snapshot_job["status"] != "queued" or snapshot_job["cancel_requested"]:
                        return
                    snapshot_job["status"] = "running"
                    snapshot_job["attempt"] = 1
                    snapshot_job["started_at"] = NOW
                    append_mock_job_event(snapshot_job["id"], "status", {"status": "running", "attempt": 1})
                    append_mock_job_event(snapshot_job["id"], "progress", {"kind": "extracting_characters", "session_id": session_id, "project_id": pid, "thread_id": thread_id})
                time.sleep(job_delay)
                with JOB_LOCK:
                    if snapshot_job["cancel_requested"]:
                        snapshot_job["status"] = "suspended"
                        snapshot_job["finished_at"] = NOW
                        append_mock_job_event(snapshot_job["id"], "status", {"status": "suspended", "error_code": None, "error_params": {}})
                        return
                    snapshot_job["status"] = "succeeded"
                    snapshot_job["finished_at"] = NOW
                    append_mock_job_event(snapshot_job["id"], "progress", {"kind": "outline_saved", "session_id": session_id, "project_id": pid, "thread_id": thread_id, "outline": updated_version})
                    append_mock_job_event(snapshot_job["id"], "status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"session_id": session_id, "project_id": pid, "thread_id": thread_id, "version_id": updated_version["version_id"], "outline": updated_version}})

            threading.Thread(target=_run_snapshot, daemon=True).start()

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.end_headers()
        for event_name, payload in [
            ("token", {"text": f"已收到：{message}"}),
            ("snapshot_job", {"job": dict(snapshot_job)}),
            ("done", {"thread_id": thread_id, "snapshot_job": dict(snapshot_job)}),
        ]:
            self.wfile.write(f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()

    def stream_job_events(self, job_id, last_event_id):
        with JOB_LOCK:
            job = next((item for item in JOBS if item["id"] == job_id), None)
        if job is None:
            return self.send({"detail": {"code": "job.not_found", "message": "BackgroundJob not found"}}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        last_seq = max(0, last_event_id)
        try:
            while True:
                with JOB_LOCK:
                    events = [ev for ev in JOB_EVENTS.get(job_id, []) if ev["seq"] > last_seq]
                    snapshot = dict(job)
                for ev in events:
                    frame = f"id: {ev['seq']}\nevent: {ev['type']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"
                    self.wfile.write(frame.encode())
                    self.wfile.flush()
                    last_seq = ev["seq"]
                if snapshot["status"] in TERMINAL_JOB_STATUSES:
                    done_frame = f"id: {last_seq}\nevent: done\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
                    self.wfile.write(done_frame.encode())
                    self.wfile.flush()
                    return
                time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query_map = {key: values[0] for key, values in parse_qs(parsed.query).items() if values}
        if path == "/api/jobs":
            with JOB_LOCK:
                items = [dict(item) for item in JOBS]
            if "project_id" in query_map:
                items = [item for item in items if item["project_id"] == int(query_map["project_id"])]
            if "target_type" in query_map:
                items = [item for item in items if item["target_type"] == query_map["target_type"]]
            if "target_id" in query_map:
                items = [item for item in items if item["target_id"] == int(query_map["target_id"])]
            if "kind" in query_map:
                items = [item for item in items if item["kind"] == query_map["kind"]]
            if "active" in query_map:
                want_active = query_map["active"].lower() in ("1", "true", "yes")
                allowed = ACTIVE_JOB_STATUSES if want_active else TERMINAL_JOB_STATUSES
                items = [item for item in items if item["status"] in allowed]
            limit = int(query_map.get("limit", "200"))
            return self.send({"items": items[:limit]})
        if match := re.fullmatch(r"/api/jobs/(\d+)", path):
            with JOB_LOCK:
                job = next((dict(item) for item in JOBS if item["id"] == int(match[1])), None)
            if job is None:
                return self.send({"detail": {"code": "job.not_found", "message": "BackgroundJob not found"}}, 404)
            return self.send(job)
        if match := re.fullmatch(r"/api/jobs/(\d+)/events", path):
            header_last = self.headers.get("Last-Event-ID")
            raw_last = header_last if header_last is not None and header_last.strip() else query_map.get("last_event_id", "0")
            try:
                last_seq = int(raw_last)
            except ValueError:
                return self.send({"detail": {"code": "common.validation_error", "message": "Invalid last_event_id"}}, 422)
            if last_seq < 0:
                return self.send({"detail": {"code": "common.validation_error", "message": "Negative last_event_id"}}, 422)
            return self.stream_job_events(int(match[1]), last_seq)
        if path == "/api/references/catalog":
            return self.send({"categories": [dict(entity_type=kind, roles=[dict(role=role, label_key=f"visualSettings.roleLabels.{role}") for role in roles])
                                             for kind, roles in REFERENCE_ROLES.items()]})
        if match := re.fullmatch(r"/api/references/projects/(\d+)/subjects", path):
            return self.send({"items": [item for item in SUBJECTS if item["project_id"] == int(match[1])]})
        if match := re.fullmatch(r"/api/references/projects/(\d+)/generation-tasks", path):
            query_params = dict(part.split("=", 1) for part in urlparse(self.path).query.split("&") if "=" in part)
            items = [item for item in REFERENCE_TASKS if item["project_id"] == int(match[1])]
            if query_params.get("entity_type") == "character" and query_params.get("entity_id") == "11":
                items = items or [REF_TASK]
            return self.send({"items": items})
        if match := re.fullmatch(r"/api/references/generation-tasks/(\d+)", path):
            task = next((item for item in REFERENCE_TASKS if item["id"] == int(match[1])), None)
            if task: return self.send(task)
            if match[1] == "801":
                return self.send(dict(REF_TASK, entity_type="character", entity_id=11, entity_key="hero", reference_subject_id=None,
                                      outfit_variant_id=None, selected_roles=REFERENCE_ROLES["character"][:3], source_asset_ids=[], subject_name="林夏"))
        if path == "/api/projects": return self.send({"items": PROJECTS})
        if path == "/api/image-generation/tools": return self.send({"items": [TOOL]})
        if path == "/api/image-specs/presets": return self.send(PRESETS)
        if path == "/api/settings/app": return self.send({"script_section_max_concurrency": 2})
        if path == "/api/settings/llm":
            if getattr(self.server, "no_llm", False):
                return self.send({"items": [], "active_config_id": None})
            return self.send(
                {
                    "active_config_id": 1,
                    "items": [
                        dict(
                            id=1,
                            name="Mock Local LLM",
                            provider="ollama",
                            base_url="http://127.0.0.1:11434",
                            model_names=["mock-local-llm"],
                            default_model="mock-local-llm",
                            api_key=None,
                            api_key_set=False,
                            is_active=True,
                            **STAMP,
                        )
                    ],
                }
            )
        if path == "/api/settings/llm/providers":
            return self.send(
                [
                    dict(value="ollama", label="Ollama", requires_base_url=False, model_prefixes=[]),
                    dict(value="openai_compatible", label="OpenAI Compatible", requires_base_url=True, model_prefixes=[]),
                    dict(value="deepseek", label="DeepSeek", requires_base_url=False, model_prefixes=[]),
                ]
            )
        if path == "/api/settings/jev":
            return self.send(
                dict(
                    base_url="https://api.jev.example",
                    model="jev-mock-v1",
                    api_key=None,
                    api_key_set=False,
                    script_supervisor_enabled=False,
                    pass_threshold=0.98,
                    updated_at=NOW,
                )
            )
        if path == "/api/settings/system-prompts":
            return self.send(
                [
                    dict(
                        key="outline_conversation",
                        content="默认大纲对话系统提示词（模拟验收用）。",
                        default_content="默认大纲对话系统提示词（模拟验收用）。",
                        is_overridden=False,
                        default_files=["backend/prompts/outline_conversation_prompt.md"],
                    ),
                    dict(
                        key="script_writer",
                        content="默认分页脚本撰写系统提示词（模拟验收用）。",
                        default_content="默认分页脚本撰写系统提示词（模拟验收用）。",
                        is_overridden=False,
                        default_files=["backend/prompts/script_writer_prompt.md"],
                    ),
                    dict(
                        key="reference_visual_extraction",
                        content="默认参考图视觉摘要提炼系统提示词（模拟验收用）。",
                        default_content="默认参考图视觉摘要提炼系统提示词（模拟验收用）。",
                        is_overridden=False,
                        default_files=["reference_visual_extraction_prompt.md"],
                    ),
                ]
            )
        if re.fullmatch(r"/api/settings/llm/configs/\d+/system-prompts", path):
            return self.send(
                [
                    dict(
                        key="mock-local-llm",
                        content="",
                        default_content="",
                        is_overridden=False,
                        default_files=[],
                    )
                ]
            )
        if path == "/api/settings/script-review-rules":
            default_rule = dict(
                id="single_moment",
                name="单一瞬间",
                criterion="每页只表现同一空间的单个定格瞬间，不描写先后动作链。",
                allowed_examples="角色伸手推开门并看向门外。",
                blocked_examples="角色先坐下喝茶，随后站起身走出门外。",
                enabled=True,
                jev_context_sources=["page_conditions", "bound_scene"],
            )
            return self.send(
                dict(
                    rules=[default_rule],
                    defaults=[default_rule],
                    context_options=[
                        "outline",
                        "section_plan",
                        "page_plan",
                        "bound_scene",
                        "bound_character_baselines",
                        "bound_characters",
                        "page_conditions",
                        "section_scenes",
                        "section_characters",
                        "outline_characters",
                    ],
                    updated_at=NOW,
                )
            )
        if path == "/api/settings/consistency-evaluation":
            return self.send(dict(cids_cross_min=.5, cids_self_min=.5, csd_cross_min=.5, csd_self_min=.5, occm_min=.5, copy_paste_max=.5,
                metric_version="mock", runtime=dict(ready=False, python_executable="mock-python", source_root="mock-source", pretrain_root="mock-weights",
                    missing_modules=[], missing_source_files=[], missing_weights=[], invalid_source_files=[], invalid_weights=[],
                    onnx_cuda_available=False, arcface_provider="cpu", torch_version=None, cuda_available=False, cuda_device=None, detail=None, metric_version="mock")))
        if re.fullmatch(r"/api/objects/\d+/content", path):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.send_header("Content-Length", str(len(PNG)))
            self.end_headers()
            return self.wfile.write(PNG)
        if match := re.fullmatch(r"/api/projects/(\d+)/script-tasks", path):
            pid = int(match[1])
            return self.send([item for item in SCRIPT_TASKS if item["project_id"] == pid])
        if match := re.fullmatch(r"/api/projects/(\d+)/pages", path):
            return self.send({"items": PAGES if match[1] == "1" else []})
        if match := re.fullmatch(r"/api/scripts/tasks/(\d+)", path):
            found = next((item for item in SCRIPT_TASKS if item["id"] == int(match[1])), None)
            if found is not None:
                return self.send(found)
            return self.send({"detail": {"code": "script.task_not_found", "message": "Script task not found"}}, 404)
        if match := re.fullmatch(r"/api/scripts/tasks/(\d+)/(pages|sections|characters|scenes)", path):
            tid = int(match[1])
            with JOB_LOCK:
                task_pages = sorted([dict(p) for p in PAGES if p["task_id"] == tid], key=lambda item: item["page_no"])
                task_sections = [
                    {**s, "pages": [p for p in task_pages if p["section_id"] == s["id"]]}
                    for s in sorted(
                        (item for item in SCRIPT_SECTIONS if item["task_id"] == tid),
                        key=lambda item: item["section_no"],
                    )
                ]
                task_characters = [dict(c) for c in SCRIPT_CHARACTERS if c["task_id"] == tid]
                task_scenes = [dict(s) for s in SCRIPT_SCENES if s["task_id"] == tid]
            data = {"pages": task_pages, "sections": task_sections, "characters": task_characters, "scenes": task_scenes}
            return self.send({"items": data[match[2]]})
        if match := re.fullmatch(r"/api/visual-settings/projects/(\d+)/(outfits|scene-versions|assets)", path):
            data = {"outfits": OUTFITS, "scene-versions": SCENE_VERSIONS, "assets": ASSETS}
            if match[2] == "assets": return self.send([asset for asset in ASSETS if asset["project_id"] == int(match[1])])
            return self.send(data[match[2]] if match[1] == "1" else [])
        if match := re.fullmatch(r"/api/references/projects/(\d+)/characters", path):
            return self.send({"items": [CHARACTER] if match[1] == "1" else []})
        if path == "/api/references/outline-versions/21/characters": return self.send({"items": [CHARACTER]})
        if match := re.fullmatch(r"/api/image-specs/compilations/(\d+)", path):
            comp = next((item for item in COMPILATIONS if item["id"] == int(match[1])), None)
            if comp is not None:
                return self.send(comp)
            return self.send({"detail": {"code": "image_spec.compilation_not_found", "message": "Compilation not found"}}, 404)
        if match := re.fullmatch(r"/api/image-specs/script-tasks/(\d+)(/(compilations))?", path):
            if match[3] == "compilations": return self.send(COMPILATIONS)
            return self.send([dict(id=2000+idx*3+i, page_id=page["id"], page_no=page["page_no"],
                                   shot_plan_id=1, prompt_type=prompt_type, spec={"reference_plan": planned_references()},
                                   positive_prompt="林夏在维修店检查机器，水彩漫画", negative_prompt="避免错误人物数量",
                                   required_capabilities=["txt2img"], warnings=[], source_hash="mock", spec_hash="mock",
                                   compiler_key="mock", compiler_version="mock", created_at=NOW)
                              for idx, page in enumerate(PAGES) for i, prompt_type in enumerate(["tag", "natural_language", "hybrid"])])
        if match := re.fullmatch(r"/api/image-generation/batches/(\d+)", path):
            batch = next((item for item in BATCHES if item["id"] == int(match[1])), None)
            if batch is not None:
                return self.send(batch)
            return self.send({"detail": {"code": "image_generation.batch_not_found", "message": "Generation batch not found"}}, 404)
        if match := re.fullmatch(r"/api/image-generation/script-tasks/(\d+)/(batches|pages)", path):
            if match[2] == "batches": return self.send({"items": BATCHES})
            planned_items = planned_references()["items"]
            default_refs = [
                dict(object_id=1201, object_url="/api/objects/1201/content", label="林夏", role="identity_face", slot_label="<image1>"),
                dict(object_id=1202, object_url="/api/objects/1202/content", label="雾港维修店", role="scene_master", slot_label="<image2>"),
            ]
            ref_items = [
                dict(
                    object_id=item.get("object_id"),
                    object_url=item.get("object_url") or f"/api/objects/{item['object_id']}/content",
                    label=(item.get("owner") or {}).get("name") or (item.get("owner") or {}).get("key") or "参考图",
                    role=item.get("role"),
                    slot_label=f"<image{idx}>" if len(planned_items) > 1 else f"#{idx}",
                )
                for idx, item in enumerate(planned_items, start=1)
                if item.get("object_id") or item.get("object_url")
            ] or default_refs
            return self.send({"items": [
                build_generation_page_payload(p, planned_items=planned_items, ref_items=ref_items)
                for p in PAGES
            ]})
        if path == "/api/image-generation/runs/1901":
            # 模拟工具是纯文字接口，计划图不会谎称已发送；运行明确展示省略原因。
            inputs = {"schema_version": 1, "order_known": True, "capacity": 0, "items": [],
                      "omitted": [dict(item, reason_code="reference.capacity_exceeded") for item in planned_references()["items"]]}
            return self.send(dict(id=1901, generation_task_id=901, batch_task_id=901, page_id=1001,
                image_spec_id=2000, tool_preset_id=1, provider=TOOL["provider"], prompt_type=TOOL["prompt_type"],
                candidate_index=1, seed=1, seed_applied=False, seed_strategy="per_page",
                status="succeeded", external_request_id="mock-only", workflow=None, workflow_hash=None, bindings={},
                resolved_assets=[], degradations=[], applied_spec={"reference_inputs": inputs,
                "prompt": {"positive": "模拟文字提示词；该工具未发送参考图片", "negative": ""}},
                error_code=None, error_message=None, finished_at=NOW, **STAMP))
        if path.endswith("/readiness"):
            return self.send({"ready": False, "batch_task_id": 901, "metric_version": "mock",
                              "errors": [], "warnings": [], "runtime": None, "track_count": 0,
                              "incomplete_tracks": [], "source_hash": "mock", "reference_baseline": None})
        if match := re.fullmatch(r"/api/consistency-evaluations/batches/(\d+)/tasks", path):
            batch_id = int(match[1])
            return self.send({"items": [item for item in CONSISTENCY_TASKS if item["batch_task_id"] == batch_id]})
        if match := re.fullmatch(r"/api/consistency-evaluations/tasks/(\d+)", path):
            task = next((item for item in CONSISTENCY_TASKS if item["id"] == int(match[1])), None)
            if task is not None:
                return self.send(task)
            return self.send({"detail": {"code": "consistency.task_not_found", "message": "Consistency task not found"}}, 404)
        return self.send({"code": "common.not_found", "message": "Mock endpoint not configured"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if path.endswith("/assets/upload"):
            mime = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
            fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                      for part in mime.iter_parts()}
            project_id = int(path.split("/")[4])
            asset_id = 1200+len(ASSETS)
            asset = dict(id=asset_id, project_id=project_id, entity_type=fields["entity_type"].decode(),
                         entity_id=int(fields["entity_id"]) if fields.get("entity_id") else None, entity_key=None,
                         reference_subject_id=int(fields["reference_subject_id"]) if fields.get("reference_subject_id") else None,
                         outfit_variant_id=int(fields["outfit_variant_id"]) if fields.get("outfit_variant_id") else None, role=fields["role"].decode(),
                         storage_kind="local_file", object_id=asset_id, object_url=f"/api/objects/{asset_id}/content", renderer_locator=None, mime_type="image/png",
                         sha256="mock", width=1, height=1, version=1, status="draft", source="upload",
                         source_image_id=None, crop_metadata={}, mask_asset_id=None, approved_at=None, **STAMP)
            ASSETS.insert(0, asset)
            return self.send(asset)
        data = json.loads(raw or "{}")
        if match := re.fullmatch(r"/api/jobs/(\d+)/suspend", path):
            job_id = int(match[1])
            with JOB_LOCK:
                job = next((item for item in JOBS if item["id"] == job_id), None)
                if job is None:
                    return self.send({"detail": {"code": "job.not_found", "message": "BackgroundJob not found"}}, 404)
                if job["status"] in TERMINAL_JOB_STATUSES:
                    return self.send({"detail": {"code": "job.state_invalid", "message": "Job is already terminal"}}, 409)
                job["cancel_requested"] = True
                if job["status"] == "queued":
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    if job["target_type"] == "reference_generation_task":
                        ref_task = next((item for item in REFERENCE_TASKS if item["id"] == job["target_id"]), None)
                        if ref_task: ref_task["status"] = "suspended"
                    elif job["target_type"] == "consistency_evaluation_task":
                        eval_task = next((item for item in CONSISTENCY_TASKS if item["id"] == job["target_id"]), None)
                        if eval_task:
                            eval_task["status"] = "suspended"
                            eval_task["progress"] = {"phase": "suspended"}
                    elif job["target_type"] == "image_spec_compilation":
                        comp = next((item for item in COMPILATIONS if item["id"] == job["target_id"]), None)
                        if comp: comp["status"] = "suspended"
                    elif job["target_type"] == "generation_task":
                        batch = next((item for item in BATCHES if item["id"] == job["target_id"]), None)
                        if batch: batch["status"] = "suspended"
                    elif job["target_type"] == "script_generation_task" and job["kind"] == "script_generation":
                        stask = next((item for item in SCRIPT_TASKS if item["id"] == job["target_id"]), None)
                        if stask: stask["status"] = "suspended"
                    append_mock_job_event(job_id, "status", {"status": "suspended"})
                snapshot = dict(job)
            return self.send(snapshot)
        if path in {"/api/scripts/batch", "/api/scripts/pages/generate"}:
            project_id = int(data.get("project_id", 1))
            total_pages = int(data.get("total_pages", 2))
            is_single = path == "/api/scripts/pages/generate"
            target_page_no = int(data.get("page_no", 1)) if is_single else None
            job_delay = getattr(self.server, "job_delay", 0.0)
            with JOB_LOCK:
                task_id = max((item["id"] for item in SCRIPT_TASKS), default=100) + 1
                stask = dict(
                    id=task_id, project_id=project_id,
                    outline_version_id=data.get("outline_version_id", 21),
                    status="pending", mode="single" if is_single else "batch",
                    total_pages=total_pages, target_page_no=target_page_no,
                    user_requirement=data.get("user_requirement"),
                    section_plan=None, error_code=None, error_message=None, **STAMP,
                )
                SCRIPT_TASKS.insert(0, stask)
                job = create_mock_job(
                    kind="script_generation", lane="llm", project_id=project_id,
                    target_type="script_generation_task", target_id=task_id,
                    status="queued" if job_delay > 0 else "running",
                )
                task_snap = dict(stask)
                job_snap = dict(job)
            def _run_script_gen():
                if job_delay > 0:
                    time.sleep(job_delay)
                with JOB_LOCK:
                    if job["status"] in TERMINAL_JOB_STATUSES:
                        return
                    if job["cancel_requested"]:
                        stask["status"] = "suspended"
                        job["status"] = "suspended"
                        job["finished_at"] = NOW
                        append_mock_job_event(job["id"], "status", {"status": "suspended"})
                        return
                    job["status"] = "running"
                    stask["status"] = "running"
                    append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
                    expected = [target_page_no] if is_single else list(range(1, total_pages + 1))
                    sec = dict(id=200 + task_id, task_id=task_id, section_no=1,
                               page_start=min(expected), page_end=max(expected),
                               title="自动分段", description="模拟脚本生成",
                               status="generating", error_message=None, pages=[], **STAMP)
                    SCRIPT_SECTIONS.append(sec)
                    task_scene = dict(SCENE, id=300 + task_id, task_id=task_id)
                    SCRIPT_SCENES.append(task_scene)
                    task_char = dict(SCRIPT_CHARACTER, id=400 + task_id, task_id=task_id, section_id=sec["id"])
                    SCRIPT_CHARACTERS.append(task_char)
                    append_mock_job_event(job["id"], "progress", {
                        "kind": "section_plan", "task_id": task_id, "project_id": project_id,
                        "completed": 0, "failed": 0, "total": len(expected), "sections": [dict(sec)],
                    })
                    for idx, pno in enumerate(expected, start=1):
                        p = dict(id=task_id * 100 + pno, project_id=project_id, task_id=task_id,
                                 section_id=sec["id"], section_no=1, scene_id=task_scene["id"], scene_key="harbor",
                                 character_keys=["hero"], page_no=pno, summary=f"第 {pno} 页模拟脚本",
                                 characters="林夏", clothing="蓝色工作服", scene="雾港维修店",
                                 composition="中景", character_action="检查齿轮", dialogue="无",
                                 status="script_ready", script_source="generated",
                                 script_review_status="passed", script_review_error=None,
                                 script_review_annotations=[], **STAMP)
                        PAGES.append(p)
                        append_mock_job_event(job["id"], "progress", {
                            "kind": "page", "task_id": task_id, "project_id": project_id,
                            "completed": idx, "failed": 0, "total": len(expected),
                            "action": "created", "page_no": pno, "page": dict(p), "revision_note": "",
                        })
                    sec["status"] = "completed"
                    stask["status"] = "succeeded"
                    job["status"] = "succeeded"
                    job["finished_at"] = NOW
                    append_mock_job_event(job["id"], "progress", {
                        "kind": "section", "task_id": task_id, "project_id": project_id,
                        "completed": len(expected), "failed": 0, "total": len(expected),
                        "section": dict(sec),
                    })
                    append_mock_job_event(job["id"], "status", {
                        "status": "succeeded",
                        "result": {"task_id": task_id, "project_id": project_id,
                                   "progress": {"completed": len(expected), "failed": 0, "total": len(expected)}},
                    })
            if job_delay > 0:
                threading.Thread(target=_run_script_gen, daemon=True).start()
            else:
                _run_script_gen()
            return self.send({"job": job_snap, "task": task_snap}, 202)
        if match := re.fullmatch(r"/api/scripts/tasks/(\d+)/(continue|review)", path):
            task_id = int(match[1])
            action = match[2]
            job_delay = getattr(self.server, "job_delay", 0.0)
            with JOB_LOCK:
                stask = next((item for item in SCRIPT_TASKS if item["id"] == task_id), None)
                if stask is None:
                    return self.send({"detail": {"code": "script.task_not_found", "message": "Script task not found"}}, 404)
                has_active = any(
                    item["target_type"] == "script_generation_task"
                    and item["target_id"] == task_id
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
                if has_active:
                    return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)
                if action == "continue" and stask["status"] not in {"suspended", "failed"}:
                    return self.send({"detail": {"code": "script.task_state_invalid", "message": "Task cannot be continued"}}, 409)
                if action == "review" and stask["status"] != "succeeded":
                    return self.send({"detail": {"code": "script.task_not_succeeded", "message": "Task must be succeeded before review"}}, 409)
                requested_page_nos = data.get("page_nos") if action == "review" else None
                review_targets = []
                if action == "review":
                    task_pages = [p for p in PAGES if p["task_id"] == task_id and p.get("summary")]
                    if requested_page_nos is None:
                        review_targets = [p for p in task_pages if p["script_review_status"] != "passed"]
                    else:
                        requested_set = {int(n) for n in requested_page_nos}
                        review_targets = [p for p in task_pages if p["page_no"] in requested_set]
                        if {p["page_no"] for p in review_targets} != requested_set:
                            return self.send({"detail": {"code": "script.pages_not_found", "message": "Pages not found"}}, 404)
                    if not review_targets:
                        return self.send({"detail": {"code": "script.pages_review_not_needed", "message": "No pages need review"}}, 409)
                kind = "script_review" if action == "review" else "script_generation"
                if action == "continue":
                    stask["status"] = "pending"
                    stask["error_code"] = None
                job = create_mock_job(
                    kind=kind, lane="llm", project_id=stask["project_id"],
                    target_type="script_generation_task", target_id=task_id,
                    status="queued" if job_delay > 0 else "running",
                )
                task_snap = dict(stask)
                job_snap = dict(job)
            def _run_continue_or_review():
                if job_delay > 0:
                    time.sleep(job_delay)
                with JOB_LOCK:
                    if job["status"] in TERMINAL_JOB_STATUSES:
                        return
                    if job["cancel_requested"]:
                        if action == "continue":
                            stask["status"] = "suspended"
                        job["status"] = "suspended"
                        job["finished_at"] = NOW
                        append_mock_job_event(job["id"], "status", {"status": "suspended"})
                        return
                    job["status"] = "running"
                    append_mock_job_event(job["id"], "status", {"status": "running", "attempt": 1})
                    if action == "review":
                        total = len(review_targets)
                        append_mock_job_event(job["id"], "progress", {
                            "kind": "phase", "code": "script.review_existing.started",
                            "task_id": task_id, "project_id": stask["project_id"],
                            "completed": 0, "failed": 0, "total": total,
                            "count": total, "page_nos": [p["page_no"] for p in review_targets],
                        })
                        for idx, target in enumerate(review_targets, start=1):
                            target["script_review_status"] = "passed"
                            target["script_review_error"] = None
                            target["script_review_annotations"] = []
                            append_mock_job_event(job["id"], "progress", {
                                "kind": "page", "task_id": task_id, "project_id": stask["project_id"],
                                "completed": idx, "failed": 0, "total": total,
                                "action": "updated", "page_no": target["page_no"], "page": dict(target), "revision_note": "",
                            })
                        job["status"] = "succeeded"
                        job["finished_at"] = NOW
                        append_mock_job_event(job["id"], "status", {
                            "status": "succeeded",
                            "result": {"task_id": task_id, "project_id": stask["project_id"],
                                       "total": total, "passed": total, "failed": 0, "failed_page_nos": [],
                                       "progress": {"completed": total, "failed": 0, "total": total}},
                        })
                        return
                    stask["status"] = "running"
                    expected = [stask["target_page_no"]] if stask["mode"] == "single" else list(range(1, stask["total_pages"] + 1))
                    sec = next((s for s in SCRIPT_SECTIONS if s["task_id"] == task_id), None)
                    if sec is None:
                        sec = dict(id=200 + task_id, task_id=task_id, section_no=1,
                                   page_start=min(expected), page_end=max(expected),
                                   title="自动分段", description="模拟续跑分段",
                                   status="generating", error_message=None, pages=[], **STAMP)
                        SCRIPT_SECTIONS.append(sec)
                    scene_obj = next((s for s in SCRIPT_SCENES if s["task_id"] == task_id), None)
                    if scene_obj is None:
                        scene_obj = dict(SCENE, id=300 + task_id, task_id=task_id)
                        SCRIPT_SCENES.append(scene_obj)
                    for idx, pno in enumerate(expected, start=1):
                        existing = next((p for p in PAGES if p["task_id"] == task_id and p["page_no"] == pno), None)
                        if existing is not None and existing.get("script_source") == "manual" and existing.get("summary"):
                            # 人工编辑页只复审不重写正文与 script_source。
                            existing["script_review_status"] = "passed"
                            existing["script_review_error"] = None
                            existing["script_review_annotations"] = []
                            p = existing
                        elif existing is not None:
                            existing["summary"] = existing["summary"] or f"第 {pno} 页续跑脚本"
                            existing["script_source"] = "generated"
                            existing["script_review_status"] = "passed"
                            existing["script_review_error"] = None
                            existing["script_review_annotations"] = []
                            p = existing
                        else:
                            p = dict(id=task_id * 100 + pno, project_id=stask["project_id"], task_id=task_id,
                                     section_id=sec["id"], section_no=sec["section_no"], scene_id=scene_obj["id"],
                                     scene_key=scene_obj["scene_key"], character_keys=["hero"], page_no=pno,
                                     summary=f"第 {pno} 页续跑脚本", characters="林夏", clothing="蓝色工作服",
                                     scene="雾港维修店", composition="中景", character_action="检查齿轮", dialogue="无",
                                     status="script_ready", script_source="generated",
                                     script_review_status="passed", script_review_error=None,
                                     script_review_annotations=[], **STAMP)
                            PAGES.append(p)
                        append_mock_job_event(job["id"], "progress", {
                            "kind": "page", "task_id": task_id, "project_id": stask["project_id"],
                            "completed": idx, "failed": 0, "total": len(expected),
                            "action": "updated", "page_no": pno, "page": dict(p), "revision_note": "",
                        })
                    sec["status"] = "completed"
                    stask["status"] = "succeeded"
                    job["status"] = "succeeded"
                    job["finished_at"] = NOW
                    append_mock_job_event(job["id"], "status", {
                        "status": "succeeded",
                        "result": {"task_id": task_id, "project_id": stask["project_id"],
                                   "progress": {"completed": len(expected), "failed": 0, "total": len(expected)}},
                    })
            if job_delay > 0:
                threading.Thread(target=_run_continue_or_review, daemon=True).start()
            else:
                _run_continue_or_review()
            return self.send({"job": job_snap, "task": task_snap}, 202)
        if match := re.fullmatch(r"/api/projects/(\d+)/pages/scripts", path):
            pid = int(match[1])
            pno = int(data.get("page_no", 1))
            tid = data.get("task_id")
            with JOB_LOCK:
                active = any(
                    item["target_type"] == "script_generation_task"
                    and (tid is None or item["target_id"] == tid)
                    and item["project_id"] == pid
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
                if active:
                    return self.send({"detail": {"code": "script.edit_running", "message": "Active script job running"}}, 409)
                target = next((p for p in PAGES if p["project_id"] == pid and p["page_no"] == pno and (tid is None or p["task_id"] == tid)), None)
                if target is None:
                    sec = next((s for s in SCRIPT_SECTIONS if tid is None or s["task_id"] == tid), SCRIPT_SECTIONS[0] if SCRIPT_SECTIONS else None)
                    target = dict(
                        id=max((p["id"] for p in PAGES), default=1000) + 1,
                        project_id=pid, task_id=tid or (sec["task_id"] if sec else 101),
                        section_id=sec["id"] if sec else 201, section_no=sec["section_no"] if sec else 1,
                        scene_id=data.get("scene_id") or 301, scene_key="harbor", character_keys=["hero"],
                        page_no=pno, status="script_ready", script_source="manual",
                        script_review_status="unreviewed", script_review_error=None,
                        script_review_annotations=[], **STAMP,
                    )
                    PAGES.append(target)
                target.update({k: v for k, v in data.items() if k in {"summary", "characters", "clothing", "scene", "composition", "character_action", "dialogue", "scene_id", "scene_conditions"}})
                target["status"] = "script_ready"
                target["script_source"] = "manual"
                target["script_review_status"] = "unreviewed"
                target["script_review_error"] = None
                target["script_review_annotations"] = []
                return self.send(dict(target))
        if match := re.fullmatch(r"/api/references/projects/(\d+)/subjects", path):
            subject = dict(data, id=100+len(SUBJECTS), project_id=int(match[1]), key=data.get("key") or f"subject-{len(SUBJECTS)}", **STAMP)
            SUBJECTS.append(subject)
            return self.send(subject)
        if match := re.fullmatch(r"/api/references/projects/(\d+)/generation-tasks/batch", path):
            job_delay = getattr(self.server, "job_delay", 0.0)
            pairs = [create_reference_mock_task(int(match[1]), item, job_delay=job_delay) for item in data["items"]]
            return self.send({"items": [{"job": job, "task": task} for task, job in pairs]}, 202)
        if match := re.fullmatch(r"/api/references/projects/(\d+)/prompt-preview/batch", path):
            return self.start_reference_prompt_batch_job(int(match[1]), data["items"])
        if match := re.fullmatch(r"/api/references/projects/(\d+)/(prompt-preview|generation-tasks)", path):
            project_id = int(match[1])
            if match[2] == "prompt-preview":
                try:
                    return self.send(self.prepare_reference_preview(project_id, data))
                except ValueError:
                    return self.send({"detail": {"code": "reference.profile_extraction_failed", "message": "模拟提炼失败，请重试。"}}, 422)
            task, job = create_reference_mock_task(project_id, data, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": task}, 202)
        if match := re.fullmatch(r"/api/references/generation-tasks/(\d+)/continue", path):
            task_id = int(match[1])
            with JOB_LOCK:
                task = next((item for item in REFERENCE_TASKS if item["id"] == task_id), None)
                if task is None:
                    return self.send({"detail": {"code": "reference_generation.task_not_found", "message": "Reference task not found"}}, 404)
                has_active = any(
                    item["target_type"] == "reference_generation_task"
                    and item["target_id"] == task_id
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
            if has_active:
                return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)
            job = _start_reference_job(task, job_delay=getattr(self.server, "job_delay", 0.0))
            with JOB_LOCK:
                snapshot_task = json.loads(json.dumps(task))
                snapshot_job = dict(job)
            return self.send({"job": snapshot_job, "task": snapshot_task}, 202)
        if match := re.fullmatch(r"/api/consistency-evaluations/batches/(\d+)", path):
            task, job = create_consistency_mock_task(int(match[1]), job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": task}, 202)
        if match := re.fullmatch(r"/api/image-specs/script-tasks/(\d+)/compile", path):
            task_id = int(match[1])
            with JOB_LOCK:
                comp_task_by_id = {item["id"]: item["task_id"] for item in COMPILATIONS}
                has_active = any(
                    item["kind"] == "image_spec_compile"
                    and item["status"] in ACTIVE_JOB_STATUSES
                    and comp_task_by_id.get(item["target_id"]) == task_id
                    for item in JOBS
                )
            if has_active:
                return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)
            comp, job = create_image_spec_compile_mock_task(task_id, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": comp}, 202)
        if match := re.fullmatch(r"/api/image-generation/script-tasks/(\d+)/generate", path):
            batch, job = create_image_generation_mock_task(script_task_id=int(match[1]), payload=data, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": batch}, 202)
        if match := re.fullmatch(r"/api/image-generation/pages/(\d+)/images/(\d+)/select", path):
            page_id = int(match[1])
            image_id = int(match[2])
            page = next((item for item in PAGES if item["id"] == page_id), None)
            if page is None:
                return self.send({"detail": {"code": "image_generation.page_not_found", "message": "Page not found"}}, 404)
            SELECTED_IMAGE_BY_PAGE[page_id] = image_id
            planned_items = planned_references()["items"]
            default_refs = [
                dict(object_id=1201, object_url="/api/objects/1201/content", label="林夏", role="identity_face", slot_label="<image1>"),
                dict(object_id=1202, object_url="/api/objects/1202/content", label="雾港维修店", role="scene_master", slot_label="<image2>"),
            ]
            ref_items = [
                dict(
                    object_id=item.get("object_id"),
                    object_url=item.get("object_url") or f"/api/objects/{item['object_id']}/content",
                    label=(item.get("owner") or {}).get("name") or (item.get("owner") or {}).get("key") or "参考图",
                    role=item.get("role"),
                    slot_label=f"<image{idx}>" if len(planned_items) > 1 else f"#{idx}",
                )
                for idx, item in enumerate(planned_items, start=1)
                if item.get("object_id") or item.get("object_url")
            ] or default_refs
            return self.send(build_generation_page_payload(page, planned_items=planned_items, ref_items=ref_items))
        if match := re.fullmatch(r"/api/image-generation/pages/(\d+)/generate", path):
            batch, job = create_image_generation_mock_task(script_task_id=101, payload=data, page_id=int(match[1]), job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": batch}, 202)
        if match := re.fullmatch(r"/api/image-generation/batches/(\d+)/continue", path):
            batch_id = int(match[1])
            with JOB_LOCK:
                existing = next((item for item in BATCHES if item["id"] == batch_id), None)
                if existing is None:
                    return self.send({"detail": {"code": "image_generation.batch_not_found", "message": "Generation batch not found"}}, 404)
                if existing["status"] == "succeeded":
                    return self.send({"detail": {"code": "image_generation.no_batch_to_continue", "message": "Batch already succeeded"}}, 409)
                has_active = any(
                    item["target_type"] == "generation_task" and item["target_id"] == batch_id and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
            if has_active:
                return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)
            batch, job = create_image_generation_mock_task(script_task_id=existing["script_task_id"] or 101, payload=data, existing_batch=existing, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": batch}, 202)
        if match := re.fullmatch(r"/api/image-generation/script-tasks/(\d+)/continue", path):
            task_id = int(match[1])
            with JOB_LOCK:
                existing = next((item for item in BATCHES if item["script_task_id"] == task_id), None)
                if existing is None or existing["status"] == "succeeded":
                    return self.send({"detail": {"code": "image_generation.no_batch_to_continue", "message": "No batch to continue"}}, 409)
                has_active = any(
                    item["target_type"] == "generation_task" and item["target_id"] == existing["id"] and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
            if has_active:
                return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)
            batch, job = create_image_generation_mock_task(script_task_id=task_id, payload=data, existing_batch=existing, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": batch}, 202)
        if match := re.fullmatch(r"/api/references/images/(\d+)/approve", path):
            image_id = int(match[1])
            for task in REFERENCE_TASKS:
                for candidate in task["candidates"]:
                    for role, run in candidate["roles"].items():
                        image = next((item for item in run["images"] if item["id"] == image_id), None)
                        if image:
                            if image["promoted_asset_id"]:
                                asset = next(item for item in ASSETS if item["id"] == image["promoted_asset_id"])
                                set_reference_asset_status(asset, "approved")
                                return self.send(asset)
                            asset_id = 1200+len(ASSETS)
                            asset = dict(id=asset_id, project_id=task["project_id"], entity_type=task["entity_type"],
                                         entity_id=task["entity_id"], entity_key=task["entity_key"], reference_subject_id=task["reference_subject_id"],
                                         outfit_variant_id=task["outfit_variant_id"], role=role, storage_kind="local_file", object_id=asset_id, object_url=f"/api/objects/{asset_id}/content",
                                         renderer_locator=None, mime_type="image/png", sha256="mock", width=1, height=1, version=1,
                                         status="approved", source="generated", source_image_id=None, crop_metadata={}, mask_asset_id=None, approved_at=NOW, **STAMP)
                            image["promoted_asset_id"] = asset["id"]; ASSETS.insert(0, asset)
                            set_reference_asset_status(asset, "approved")
                            return self.send(asset)
        if path == "/api/outline/sessions/resolve":
            pid = data["project_id"]
            return self.send(dict(session_id=pid, project_id=pid, thread_id=f"mock-{pid}", purpose="outline",
                                  outline_versions=[OUTLINE] if pid == 1 else [], messages=[]))
        if path == "/api/outline/chat/stream":
            return self.stream_outline_chat(data)
        if match := re.fullmatch(r"/api/visual-settings/assets/(\d+)/status", path):
            asset = next(item for item in ASSETS if item["id"] == int(match[1]))
            set_reference_asset_status(asset, data["status"])
            return self.send(asset)
        if match := re.fullmatch(r"/api/visual-settings/configurations/(outfit|scene)/(\d+)/status", path):
            items = {"outfit": OUTFITS, "scene": SCENE_VERSIONS}[match[1]]
            item = next(item for item in items if item["id"] == int(match[2]))
            item.update(status=data["status"], approved_at=NOW)
            return self.send({"id": item["id"], "status": item["status"]})
        if match := re.fullmatch(r"/api/visual-settings/projects/(\d+)/(outfits|scene-versions)", path):
            items = {"outfits": OUTFITS, "scene-versions": SCENE_VERSIONS}[match[2]]
            item = dict(data, id=3000+len(items), project_id=int(match[1]), version=2,
                        status="draft", approved_at=None, **STAMP)
            items.insert(0, item)
            return self.send(item)
        # 参考图任务只返回内存模拟候选；其它未配置接口不会访问外部 Provider。
        return self.send({"code": "common.not_found", "message": "Generation is disabled in this mock"}, 404)

    def do_PUT(self):
        path = urlparse(self.path).path
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
        if match := re.fullmatch(r"/api/references/visual-profiles/(\d+)", path):
            item = next((profile for profile in VISUAL_PROFILES.values() if profile["id"] == int(match[1])), None)
            if item is None or item["revision"] != data["expected_revision"]:
                return self.send({"detail": {"code": "reference.profile_conflict", "message": "摘要已更新，请重新准备。"}}, 409)
            item.update(data=data["data"], revision=item["revision"]+1)
            return self.send(item)
        if match := re.fullmatch(r"/api/references/subjects/(\d+)", path):
            item = next(item for item in SUBJECTS if item["id"] == int(match[1])); item.update(data)
            return self.send(item)
        if match := re.fullmatch(r"/api/references/script-scenes/(\d+)/subject", path):
            SCENE["reference_subject_id"] = data["reference_subject_id"]
            return self.send(dict(id=int(match[1]), **data))
        if path.endswith("/outfit"):
            SCRIPT_CHARACTER["outfit_variant_id"] = data["outfit_variant_id"]
            return self.send({"id": 401, **data})
        if path.endswith("/visual-version"):
            SCENE["selected_visual_version_id"] = data["scene_visual_version_id"]
            return self.send({"id": 301, "selected_visual_version_id": data["scene_visual_version_id"]})
        if match := re.fullmatch(r"/api/projects/(\d+)/pages/(\d+)/script", path):
            pid, pno = int(match[1]), int(match[2])
            tid = data.get("task_id")
            with JOB_LOCK:
                active = any(
                    item["target_type"] == "script_generation_task"
                    and (tid is None or item["target_id"] == tid)
                    and item["project_id"] == pid
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
            if active:
                return self.send({"detail": {"code": "script.edit_running", "message": "Active script job running"}}, 409)
            target = next((p for p in PAGES if p["project_id"] == pid and p["page_no"] == pno and (tid is None or p["task_id"] == tid)), None)
            if target is not None:
                target.update({k: v for k, v in data.items() if k in {"summary", "characters", "clothing", "scene", "composition", "character_action", "dialogue", "scene_id", "scene_conditions"}})
                target["status"] = "script_ready"
                target["script_source"] = "manual"
                target["script_review_status"] = "unreviewed"
                target["script_review_error"] = None
                target["script_review_annotations"] = []
                return self.send(target)
        return self.send({"code": "common.not_found", "message": "Mock endpoint not configured"}, 404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if match := re.fullmatch(r"/api/scripts/tasks/(\d+)/sections", path):
            tid = int(match[1])
            with JOB_LOCK:
                active = any(
                    item["target_type"] == "script_generation_task"
                    and item["target_id"] == tid
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
                if active:
                    return self.send({"detail": {"code": "script.edit_running", "message": "Active script job running"}}, 409)
                SCRIPT_SECTIONS[:] = [s for s in SCRIPT_SECTIONS if s["task_id"] != tid]
                SCRIPT_SCENES[:] = [s for s in SCRIPT_SCENES if s["task_id"] != tid]
                SCRIPT_CHARACTERS[:] = [c for c in SCRIPT_CHARACTERS if c["task_id"] != tid]
                PAGES[:] = [p for p in PAGES if p["task_id"] != tid]
            return self.send({"items": []})
        if match := re.fullmatch(r"/api/projects/(\d+)/pages", path):
            pid = int(match[1])
            with JOB_LOCK:
                active = any(
                    item["target_type"] == "script_generation_task"
                    and item["project_id"] == pid
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
                if active:
                    return self.send({"detail": {"code": "script.edit_running", "message": "Active script job running"}}, 409)
                PAGES[:] = [p for p in PAGES if p["project_id"] != pid]
            return self.send({"items": []})
        if match := re.fullmatch(r"/api/projects/(\d+)/pages/(\d+)/script", path):
            pid, pno = int(match[1]), int(match[2])
            tid = int(qs["task_id"][0]) if qs.get("task_id") else None
            with JOB_LOCK:
                active = any(
                    item["target_type"] == "script_generation_task"
                    and (tid is None or item["target_id"] == tid)
                    and item["project_id"] == pid
                    and item["status"] in ACTIVE_JOB_STATUSES
                    for item in JOBS
                )
                if active:
                    return self.send({"detail": {"code": "script.edit_running", "message": "Active script job running"}}, 409)
                target = next((p for p in PAGES if p["project_id"] == pid and p["page_no"] == pno and (tid is None or p["task_id"] == tid)), None)
                if target is None:
                    return self.send({"detail": {"code": "script.page_not_found", "message": "Page not found"}}, 404)
                target.update(summary=None, characters=None, clothing=None, scene=None,
                              composition=None, character_action=None, dialogue=None,
                              scene_id=None, status="draft", script_source="generated",
                              script_review_status="unreviewed", script_review_error=None,
                              script_review_annotations=[])
                return self.send(dict(target))
        return self.send({"code": "common.not_found", "message": "Mock endpoint not configured"}, 404)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--prompt-delay", type=float, default=0, help="模拟 Prompt 请求耗时（秒）")
    parser.add_argument("--job-delay", type=float, default=0, help="模拟后台 Job 每个步骤耗时（秒）")
    parser.add_argument("--fail-first-prop-preview", action="store_true", help="模拟首个物品 Prompt 请求失败")
    parser.add_argument("--no-llm", action="store_true", help="模拟未配置任何可用 LLM")
    args = parser.parse_args()
    print(f"Mock workspace API: http://127.0.0.1:{args.port} (in-memory only)", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.prompt_delay = max(0, args.prompt_delay)
    server.job_delay = max(0, args.job_delay)
    server.fail_prop_once = args.fail_first_prop_preview
    server.no_llm = args.no_llm
    server.serve_forever()
