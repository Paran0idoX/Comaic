"""工作台人工验收 mock：仅使用内存数据，不读取真实数据库，不调用生图或 LLM。"""

import argparse
import base64
import json
import re
import threading
import time
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

NOW = "2026-10-01T09:00:00Z"
STAMP = dict(created_at=NOW, updated_at=NOW)
PROJECTS = [
    dict(id=1, title="雾港故事 · 验收项目 A", **STAMP),
    dict(id=2, title="新故事 · 空项目 B", **STAMP),
]
CHARACTER = dict(
    id=11,
    project_id=1,
    character_key="hero",
    name="林夏",
    visual_type="stylized_human",
    role="修理师",
    background="海港旧城区",
    appearance="短发，明亮眼睛",
    default_hairstyle="黑色短发",
    default_clothing="蓝色工作服",
    default_accessories="工具包",
    default_color_palette="蓝色、橙色",
    source="manual",
    status="active",
    **STAMP,
)
CHARACTERS = [CHARACTER]
OUTLINE = dict(
    version_id=21,
    project_id=1,
    version_no=1,
    outline="# 雾港故事\n林夏寻找失踪父亲留下的机械钥匙。",
    source="ai",
    status="confirmed",
    confirmed_at=NOW,
    **STAMP,
)
OUTLINE_VERSIONS = [OUTLINE]
CHARACTER_EXTRACTIONS = []

PROJECT_SCENE = dict(
    id=51,
    project_id=1,
    scene_key="harbor",
    name="雾港维修店",
    location_type="室内",
    environment_details="圆窗、旧机器与木制工作台",
    color_palette="暖橙、灰蓝",
    landmarks=["圆窗", "工作台"],
    spatial_relations={"圆窗": "在工作台左侧"},
    camera_presets=["平视中景"],
    source="manual",
    status="approved",
    approved_at=NOW,
    **STAMP,
)
PROJECT_SCENES = [PROJECT_SCENE]
PROJECT_PROP = dict(
    id=52,
    project_id=1,
    prop_key="mechanical-key",
    name="机械钥匙",
    description="黄铜齿轮形钥匙",
    status="approved",
    approved_at=NOW,
    **STAMP,
)
PROJECT_PROPS = [PROJECT_PROP]

SCRIPT = dict(
    id=101,
    project_id=1,
    outline_version_id=21,
    outline_version_no=1,
    title="雾港第一话",
    total_pages=2,
    user_requirement=None,
    plan_status="confirmed",
    plan_confirmed_at=NOW,
    section_count=1,
    ready_page_count=2,
    passed_page_count=1,
    last_output_language="zh",
    generated_image_count=0,
    selected_image_count=0,
    **STAMP,
)
SCRIPTS = [SCRIPT]

SCRIPT_SECTION_SCENE = dict(
    id=51,
    project_id=1,
    scene_key="harbor",
    name="雾港维修店",
    location_type="室内",
    environment_details="圆窗、旧机器与木制工作台",
    color_palette="暖橙、灰蓝",
    status="approved",
)
SCRIPT_CHARACTER = dict(
    id=401,
    script_id=101,
    section_id=201,
    section_no=1,
    character_id=11,
    outfit_variant_id=601,
    character_key="hero",
    name="林夏",
    section_role="主角",
    current_hairstyle="黑色短发",
    current_clothing="蓝色工作服",
    current_accessories="工具包",
    temporary_changes="",
    baseline_character=CHARACTER,
    **STAMP,
)
SCRIPT_CHARACTERS = [SCRIPT_CHARACTER]
SCRIPT_SECTIONS = [
    dict(
        id=201,
        script_id=101,
        section_no=1,
        page_start=1,
        page_end=2,
        title="机器的秘密",
        description="林夏发现线索",
        writing_status="completed",
        error_code=None,
        scenes=[SCRIPT_SECTION_SCENE],
        characters=[SCRIPT_CHARACTER],
        pages=[],
        **STAMP,
    )
]
MOCK_PAGE2_ANNOTATIONS = [
    dict(
        rule_id="single_moment",
        rule_name="单一瞬间",
        reason="人物动作同时包含放下扳手、转身和拉开抽屉三个先后动作，超出单一瞬间画面范围。",
        source_path="/pages/2/visual_description",
        target_field="visual_description",
        quote="放下扳手后转身拉开抽屉检查齿轮",
        revision_suggestions=["将动作收敛为手握扳手弯腰检查桌面上齿轮的单一瞬间"],
        evidence=[dict(source_path="/pages/2/visual_description", quote="放下扳手后转身拉开抽屉检查齿轮")],
    ),
    dict(
        rule_id="scene_conditions",
        rule_name="页面条件一致",
        reason="环境条件天气填写为“薄雾”，但画面正文描写了室外倾盆暴雨打湿窗玻璃。",
        source_path="/pages/2/scene_conditions/weather",
        target_field="scene_conditions.weather",
        quote="薄雾",
        revision_suggestions=["将天气条件改为“暴雨”，或将画面窗外天气统一改为清晨薄雾"],
        evidence=[dict(source_path="/pages/2/scene_conditions/weather", quote="薄雾")],
    ),
]
PAGES = [
    dict(
        id=1001,
        project_id=1,
        script_id=101,
        section_id=201,
        section_no=1,
        page_no=1,
        planned_scene_id=51,
        planned_scene_key="harbor",
        planned_scene_name="雾港维修店",
        plan_beat="林夏在维修店发现机械节律声",
        plan_version=1,
        plan_outdated=False,
        scene_id=51,
        scene_key="harbor",
        scene_name="雾港维修店",
        character_keys=["hero"],
        character_bindings=[dict(id=401, character_id=11, character_key="hero", name="林夏", outfit_variant_id=601)],
        scene_conditions=dict(time_of_day="清晨", weather="薄雾", lighting="暖灯", atmosphere="静谧"),
        visual_description="林夏身穿蓝色工作服在雾港维修店工作台前，俯身贴近外壳倾听旧机器微弱的节律声。",
        composition="中景平视，暖灯从上方照亮机械外壳",
        temporary_state="",
        dialogue="这声音是谁留下的？",
        status="spec_ready",
        script_source="generated",
        script_plan_version=1,
        script_review_status="passed",
        script_review_error=None,
        script_review_annotations=[],
        **STAMP,
    ),
    dict(
        id=1002,
        project_id=1,
        script_id=101,
        section_id=201,
        section_no=1,
        page_no=2,
        planned_scene_id=51,
        planned_scene_key="harbor",
        planned_scene_name="雾港维修店",
        plan_beat="林夏检查黄铜齿轮上的缩写",
        plan_version=1,
        plan_outdated=False,
        scene_id=51,
        scene_key="harbor",
        scene_name="雾港维修店",
        character_keys=["hero"],
        character_bindings=[dict(id=401, character_id=11, character_key="hero", name="林夏", outfit_variant_id=601)],
        scene_conditions=dict(time_of_day="清晨", weather="薄雾", lighting="暖灯", atmosphere="紧张"),
        visual_description="林夏身穿蓝色工作服在雾港维修店圆窗与木制工作台前，放下扳手后转身拉开抽屉检查黄铜齿轮，窗外倾盆暴雨敲打圆窗。",
        composition="斜侧中近景，前景为黄铜齿轮与圆窗雨痕",
        temporary_state="",
        dialogue="齿轮刻度里刻着父亲的缩写。",
        status="spec_ready",
        script_source="manual",
        script_plan_version=1,
        script_review_status="failed",
        script_review_error="第 2 页：存在先后动作链；天气条件与画面矛盾",
        script_review_annotations=list(MOCK_PAGE2_ANNOTATIONS),
        **STAMP,
    ),
]
OUTFITS = [
    dict(
        id=601,
        project_id=1,
        character_id=11,
        key="work-outfit",
        version=1,
        name="维修工作服",
        garment_components=["蓝色外套", "长裤"],
        layer_order=["内衫", "外套"],
        colors=["蓝色"],
        materials=["棉布"],
        patterns=["无图案"],
        accessories=["工具包"],
        trigger_tokens=["blue workwear"],
        status="draft",
        approved_at=None,
        **STAMP,
    )
]
ASSETS = []
SPEC_OVERRIDES = {}
MANUAL_SPECS = {}
REFERENCE_TASKS = []
CONSISTENCY_TASKS = []
JOBS = []
JOB_EVENTS = {}
JOB_LOCK = threading.RLock()
ACTIVE_JOB_STATUSES = {"queued", "running"}
TERMINAL_JOB_STATUSES = {"succeeded", "failed", "suspended"}
REFERENCE_ROLES = {
    "character": ["identity_face", "identity_full_body", "identity_side", "identity_back"],
    "scene": ["scene_master"],
    "prop": ["prop_reference"],
}
REF_TASK = dict(
    id=801,
    project_id=1,
    entity_type="character",
    character_id=11,
    scene_id=None,
    prop_id=None,
    outfit_variant_id=None,
    subject_name="林夏",
    tool_preset_id=1,
    tool_name="模拟生图工具",
    status="succeeded",
    candidate_count=1,
    selected_roles=REFERENCE_ROLES["character"][:3],
    source_asset_ids=[],
    prompt_type="natural_language",
    prompts={},
    progress={"completed": 3, "failed": 0, "total": 3},
    approved_candidate_index=None,
    error_code=None,
    finished_at=NOW,
    candidates=[],
    **STAMP,
)
REFERENCE_TASKS.append(dict(REF_TASK))
TOOL = dict(
    id=1,
    name="模拟生图工具",
    provider="openai_images_compatible",
    prompt_type="natural_language",
    description="验收用，不会向外部发送请求",
    is_default=True,
    capabilities={"features": ["txt2img", "seed"]},
    bindings={},
    api_base_url="http://mock.invalid",
    endpoint_path="/images/generations",
    api_key=None,
    model="mock",
    size="1024x1024",
    response_format="b64_json",
    comfy_base_url=None,
    workflow_json=None,
    seed_field_name=None,
    negative_prompt_field_name=None,
    extra_body_json=None,
    **STAMP,
)
BATCH = dict(
    id=901,
    project_id=1,
    page_id=None,
    script_id=101,
    tool_preset_id=1,
    parent_task_id=None,
    task_kind="batch",
    seed_strategy="shared_candidate",
    candidate_count=1,
    comfy_prompt_id=None,
    status="succeeded",
    batch_size=1,
    error_code=None,
    error_message=None,
    **STAMP,
)
BATCHES = [BATCH]
COMPILATION = dict(
    id=1001,
    script_id=101,
    source_hash="mock",
    status="succeeded",
    total_pages=2,
    completed_pages=2,
    total_specs=6,
    completed_specs=6,
    failed_pages=[],
    error_code=None,
    error_message=None,
    **STAMP,
)
COMPILATIONS = [COMPILATION]
PRESETS = [
    dict(
        id=i,
        name=name,
        kind=kind,
        content="模拟规划规则",
        tag_content="bad anatomy",
        natural_language_content="避免人物数量错误",
        description="验收配置",
        is_default=True,
        **STAMP,
    )
    for i, name, kind in [(1, "画面规划规则", "shot_planner_system_prompt"), (2, "避免内容", "negative_prompt")]
]
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1kAAAAASUVORK5CYII=")
SELECTED_IMAGE_BY_PAGE = {}
GENERATED_PAGE_IDS = set()


def _resolve_mock_negative_prompt(data):
    if data.get("negative_prompt") is not None:
        return str(data["negative_prompt"]).strip()
    preset_id = data.get("negative_prompt_preset_id")
    preset = next((p for p in PRESETS if p["id"] == preset_id and p["kind"] == "negative_prompt"), None)
    if preset is None:
        preset = next((p for p in PRESETS if p["kind"] == "negative_prompt" and p["is_default"]), None)
    return (preset.get("natural_language_content") or preset.get("tag_content") or "") if preset else ""


def planned_references():
    approved = [asset for asset in ASSETS if asset["project_id"] == 1 and asset["status"] == "approved"]
    selected = []
    faces = [a for a in approved if a["entity_type"] == "character" and a.get("character_id") == 11 and a["role"] == "identity_face"]
    if faces:
        selected.append((faces[0], CHARACTER, "identity", "reference.selection.view_match"))
    scene_assets = [a for a in approved if a["entity_type"] == "scene" and a.get("scene_id") == PROJECT_SCENE["id"]]
    if scene_assets:
        selected.append((scene_assets[0], PROJECT_SCENE, "scene", "reference.selection.scene"))
    return {
        "schema_version": 1,
        "items": [
            dict(
                asset,
                asset_id=asset["id"],
                order=index,
                owner={
                    "category": asset["entity_type"],
                    "id": owner["id"],
                    "key": owner.get("character_key") or owner.get("scene_key") or owner.get("prop_key"),
                    "name": owner["name"],
                },
                purpose=purpose,
                reason="Use the confirmed reference for this page",
                reason_code=reason_code,
                is_primary=True,
            )
            for index, (asset, owner, purpose, reason_code) in enumerate(selected, 1)
        ],
        "omitted": [],
        "fallbacks": [],
    }


def mock_comic_image(page_id, selected_image_id=None):
    image_id = page_id + 9000
    return dict(
        id=image_id,
        page_id=page_id,
        generation_run_id=1901,
        artifact_index=1,
        object_id=1200,
        object_url="/api/objects/1200/content",
        seed=1,
        workflow_name=TOOL["name"],
        prompt="模拟结果",
        negative_prompt="",
        score=None,
        sha256="mock",
        width=1,
        height=1,
        is_selected=(selected_image_id == image_id),
        created_at=NOW,
    )


def serialize_project(project):
    has_pending = any(
        item["project_id"] == project["id"] and item["status"] == "pending"
        for item in CHARACTER_EXTRACTIONS
    )
    return dict(project, has_pending_character_extraction=has_pending)


def serialize_outline_version(version):
    referenced = [
        {"id": script["id"], "title": script["title"]}
        for script in SCRIPTS
        if script.get("outline_version_id") == version["version_id"]
    ]
    return dict(version, referenced_scripts=referenced)


def serialize_script(script):
    script_pages = [p for p in PAGES if p["script_id"] == script["id"]]
    planned_items = planned_references()["items"]
    generated_count = sum(
        1
        for p in script_pages
        if bool(planned_items)
        or p["id"] in GENERATED_PAGE_IDS
        or SELECTED_IMAGE_BY_PAGE.get(p["id"]) is not None
    )
    selected_count = sum(1 for p in script_pages if SELECTED_IMAGE_BY_PAGE.get(p["id"]) is not None)
    passed_count = sum(1 for p in script_pages if p.get("script_review_status") == "passed")
    ready_count = sum(1 for p in script_pages if bool((p.get("visual_description") or "").strip()))
    return dict(
        script,
        section_count=sum(1 for s in SCRIPT_SECTIONS if s["script_id"] == script["id"]),
        ready_page_count=ready_count,
        passed_page_count=passed_count,
        last_output_language=script.get("last_output_language"),
        generated_image_count=generated_count,
        selected_image_count=selected_count,
    )


def _preview_script_plan_impact(script_id, data):
    existing_pages = [p for p in PAGES if p["script_id"] == script_id]
    existing_by_id = {p["id"]: p for p in existing_pages}
    existing_by_no = {p["page_no"]: p for p in existing_pages}
    planned_items = planned_references()["items"]
    matched_page_ids = set()
    outdated_page_nos = []
    stale_spec_page_nos = []
    dropped_character_bindings = []

    for section in data.get("sections") or []:
        section_char_ids = {int(c["character_id"]) for c in (section.get("characters") or []) if c.get("character_id")}
        for item in section.get("page_plans") or []:
            page_id = item.get("page_id")
            page_no = int(item.get("page_no", 0))
            matched = existing_by_id.get(page_id) if page_id is not None else existing_by_no.get(page_no)
            if matched is None:
                continue
            matched_page_ids.add(matched["id"])
            has_script = bool((matched.get("visual_description") or "").strip())
            beat_changed = (item.get("plan_beat") or "") != (matched.get("plan_beat") or "")
            scene_changed = item.get("planned_scene_id") != matched.get("planned_scene_id")
            if has_script and (beat_changed or scene_changed):
                outdated_page_nos.append(page_no)
                stale_spec_page_nos.append(page_no)
            if has_script:
                for binding in matched.get("character_bindings") or []:
                    cid = binding.get("character_id")
                    if cid is not None and cid not in section_char_ids:
                        dropped_character_bindings.append(
                            dict(page_no=page_no, character_id=cid, character_name=binding.get("name") or "")
                        )

    deleted_pages = []
    for page in existing_pages:
        if page["id"] in matched_page_ids:
            continue
        has_script = bool((page.get("visual_description") or "").strip())
        selected_id = SELECTED_IMAGE_BY_PAGE.get(page["id"])
        has_img = bool(planned_items) or selected_id is not None or page["id"] in GENERATED_PAGE_IDS
        deleted_pages.append(
            dict(
                page_id=page["id"],
                page_no=page["page_no"],
                has_script=has_script,
                image_count=1 if has_img else 0,
                has_selected_image=selected_id is not None,
            )
        )
    return dict(
        deleted_pages=deleted_pages,
        outdated_page_nos=sorted(set(outdated_page_nos)),
        stale_spec_page_nos=sorted(set(stale_spec_page_nos)),
        dropped_character_bindings=dropped_character_bindings,
    )


def build_generation_page_payload(p, *, planned_items, ref_items):
    selected_image_id = SELECTED_IMAGE_BY_PAGE.get(p["id"])
    has_images = bool(planned_items) or selected_image_id is not None or p["id"] in GENERATED_PAGE_IDS
    page_specs = [
        spec
        for spec in _build_specs_for_script(p["script_id"])
        if spec["page_id"] == p["id"] and not spec.get("spec_stale")
    ]
    available_prompt_types = [spec["prompt_type"] for spec in page_specs] or ["tag", "natural_language", "hybrid"]
    return dict(
        page_id=p["id"],
        page_no=p["page_no"],
        prompt_type="natural_language",
        positive_prompt="林夏检查机器",
        status="image_selected" if selected_image_id is not None else "spec_ready",
        selected_image_id=selected_image_id,
        latest_spec_id=2000,
        spec_source="compiled",
        spec_stale=False,
        spec_warnings=[],
        available_prompt_types=available_prompt_types,
        completed_candidates=1 if has_images else 0,
        images=[mock_comic_image(p["id"], selected_image_id)] if has_images else [],
        script_visual_description=p.get("visual_description"),
        script_composition=p.get("composition"),
        script_dialogue=p.get("dialogue"),
        reference_images=ref_items,
    )


def set_reference_asset_status(asset, status):
    def same_slot(peer):
        if any(peer.get(k) != asset.get(k) for k in ("project_id", "entity_type", "role")):
            return False
        if asset["entity_type"] == "character":
            return peer.get("character_id") == asset.get("character_id") and (
                asset["role"] == "identity_face" or peer.get("outfit_variant_id") == asset.get("outfit_variant_id")
            )
        if asset["entity_type"] == "scene":
            return peer.get("scene_id") == asset.get("scene_id")
        return peer.get("prop_id") == asset.get("prop_id")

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
                run["review_status"] = (
                    "approved"
                    if any(image["promoted_asset_status"] == "approved" for image in run["images"])
                    else "draft"
                )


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
        for event_type, payload in events or []:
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
        return create_mock_job(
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
                    {"task_id": task_id, "run_id": run["id"], "candidate_index": candidate_index, "role": role, "error_code": None, "progress": dict(task["progress"])},
                )
        with JOB_LOCK:
            for candidate in task["candidates"]:
                candidate["status"] = "succeeded"
            task["status"] = "succeeded"
            task["finished_at"] = NOW
            job["status"] = "succeeded"
            job["finished_at"] = NOW
            append_mock_job_event(job["id"], "status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": task_id, "progress": dict(task["progress"])}})

    threading.Thread(target=_run_reference_job, daemon=True).start()
    return job


def _resolve_owner_name(data):
    category = data["entity_type"]
    if category == "character":
        char = next((c for c in CHARACTERS if c["id"] == data.get("character_id")), None)
        return char["name"] if char else CHARACTER["name"]
    if category == "scene":
        scene = next((s for s in PROJECT_SCENES if s["id"] == data.get("scene_id")), None)
        return scene["name"] if scene else PROJECT_SCENE["name"]
    prop = next((p for p in PROJECT_PROPS if p["id"] == data.get("prop_id")), None)
    return prop["name"] if prop else PROJECT_PROP["name"]


def create_reference_mock_task(project_id, data, *, job_delay=0.0):
    name = _resolve_owner_name(data)
    sources = data.get("source_asset_ids", []) if data.get("source_mode") == "manual" else []
    resolved_negative = _resolve_mock_negative_prompt(data)
    with JOB_LOCK:
        task_id = 1800 + len(REFERENCE_TASKS)
        candidates = []
        for index in range(1, data["candidate_count"] + 1):
            roles = {}
            for offset, role in enumerate(data["roles"]):
                image_id = task_id * 100 + index * 10 + offset
                image = dict(id=image_id, artifact_index=1, object_id=image_id, object_url=f"/api/objects/{image_id}/content", sha256="mock", width=1, height=1, promoted_asset_id=None)
                run_status = "pending" if job_delay > 0 else "succeeded"
                prompt_entry = data["prompts"][role]
                positive_text = prompt_entry if isinstance(prompt_entry, str) else str(prompt_entry.get("positive", ""))
                roles[role] = dict(
                    id=image_id,
                    candidate_index=index,
                    role=role,
                    seed=index,
                    provider="openai_images_compatible",
                    prompt_type="natural_language",
                    positive_prompt=positive_text,
                    negative_prompt=resolved_negative,
                    status=run_status,
                    review_status="draft",
                    seed_applied=False,
                    external_request_id="mock",
                    degradations=[],
                    error_code=None,
                    images=[] if job_delay > 0 else [image],
                    primary_image=None if job_delay > 0 else image,
                    finished_at=None if job_delay > 0 else NOW,
                    **STAMP,
                )
            candidates.append(dict(candidate_index=index, seed=index, status="pending" if job_delay > 0 else "succeeded", roles=roles))
        total = len(data["roles"]) * data["candidate_count"]
        initial_status = "pending" if job_delay > 0 else "succeeded"
        task = dict(
            id=task_id,
            project_id=project_id,
            entity_type=data["entity_type"],
            character_id=data.get("character_id"),
            scene_id=data.get("scene_id"),
            prop_id=data.get("prop_id"),
            outfit_variant_id=data.get("outfit_variant_id"),
            subject_name=name,
            tool_preset_id=1,
            tool_name=TOOL["name"],
            status=initial_status,
            candidate_count=data["candidate_count"],
            selected_roles=data["roles"],
            source_asset_ids=sources,
            prompt_type="natural_language",
            prompts={k: (v if isinstance(v, str) else str(v.get("positive", ""))) for k, v in data["prompts"].items()},
            negative_prompt=resolved_negative,
            progress=dict(completed=0 if job_delay > 0 else total, failed=0, total=total),
            error_code=None,
            candidates=candidates,
            **STAMP,
        )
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
        script_id=BATCH["script_id"],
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
    return task, job


def create_image_spec_compile_mock_task(script_id, *, job_delay=0.0):
    with JOB_LOCK:
        comp_id = 1001 + len(COMPILATIONS)
        script_pages = [p for p in PAGES if p["script_id"] == script_id]
        total_pages = len(script_pages)
        total_specs = total_pages * 3
        comp = dict(
            id=comp_id,
            script_id=script_id,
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
    job = create_mock_job(
        kind="image_spec_compile",
        lane="llm",
        project_id=1,
        target_type="image_spec_compilation",
        target_id=comp_id,
        status="succeeded" if job_delay <= 0 else "queued",
        events=[
            ("status", {"status": "running", "attempt": 1}),
            ("progress", {"kind": "start", "script_id": script_id, "compilation_id": comp_id, "total_pages": total_pages, "completed_pages": 0, "completed": 0, "total": total_specs, "completed_specs": 0, "total_specs": total_specs, "failed_pages": []}),
            ("progress", {"kind": "page_done", "script_id": script_id, "compilation_id": comp_id, "total_pages": total_pages, "completed_pages": total_pages, "completed": total_specs, "total": total_specs, "completed_specs": total_specs, "total_specs": total_specs, "failed_pages": []}),
            ("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"compilation_id": comp_id, "script_id": script_id, "progress": {"completed": total_specs, "total": total_specs, "completed_specs": total_specs, "total_specs": total_specs, "completed_pages": total_pages, "total_pages": total_pages, "failed_pages": []}}}),
        ] if job_delay <= 0 else [],
    )
    return comp_snapshot, dict(job)


def create_image_generation_mock_task(*, script_id, payload, existing_batch=None, page_id=None, job_delay=0.0):
    requested_page_ids = payload.get("page_ids")
    if page_id is not None:
        selected_page_ids = {page_id}
    elif isinstance(requested_page_ids, list) and requested_page_ids:
        selected_page_ids = {int(pid) for pid in requested_page_ids}
    else:
        selected_page_ids = None
    with JOB_LOCK:
        target_pages = [p for p in PAGES if p["script_id"] == script_id and (selected_page_ids is None or p["id"] in selected_page_ids)]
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
                script_id=script_id,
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

    events = [
        ("status", {"status": "running", "attempt": 1}),
        ("progress", {"stage": "start", "task_id": batch_id, "script_id": script_id, "total": total_pages, "completed": 0, "succeeded": 0, "failed": 0, "batch_size": total_candidates, "total_candidates": total_candidates, "completed_candidates": 0}),
    ]
    completed_cand = 0
    for idx, page in enumerate(target_pages, start=1):
        GENERATED_PAGE_IDS.add(page["id"])
        for _ in range(candidates):
            completed_cand += 1
            img = mock_comic_image(page["id"])
            events.append(("progress", {"stage": "image", "task_id": batch_id, "script_id": script_id, "page_id": page["id"], "page_no": page["page_no"], "image": img, "completed": idx - 1, "succeeded": idx - 1, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}))
        events.append(("progress", {"stage": "page_done", "task_id": batch_id, "script_id": script_id, "page_id": page["id"], "page_no": page["page_no"], "completed": idx, "succeeded": idx, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}))
    events.append(("status", {"status": "succeeded", "error_code": None, "error_params": {}, "result": {"task_id": batch_id, "script_id": script_id, "total": total_pages, "succeeded": total_pages, "failed": 0, "progress": {"completed": total_pages, "succeeded": total_pages, "failed": 0, "total": total_pages, "completed_candidates": completed_cand, "total_candidates": total_candidates}}}))
    job = create_mock_job(kind="image_generation", lane="render", project_id=1, target_type="generation_task", target_id=batch_id, status="succeeded", events=events)
    return batch_snapshot, dict(job)


def _build_specs_for_script(script_id):
    result = []
    for idx, page in enumerate(p for p in PAGES if p["script_id"] == script_id):
        for i, prompt_type in enumerate(["tag", "natural_language", "hybrid"]):
            spec_id = 2000 + idx * 3 + i
            manual = MANUAL_SPECS.get((page["id"], prompt_type))
            base = dict(
                id=manual["id"] if manual else spec_id,
                page_id=page["id"],
                page_no=page["page_no"],
                shot_plan_id=None if manual else 1,
                prompt_type=prompt_type,
                source="manual" if manual else "compiled",
                spec=manual["spec"] if manual else {"reference_plan": planned_references()},
                positive_prompt=manual["positive_prompt"] if manual else "林夏在维修店检查机器，水彩漫画",
                required_capabilities=["txt2img"],
                warnings=[],
                source_hash="mock",
                spec_hash="mock",
                compiler_key="manual" if manual else "mock",
                compiler_version="1" if manual else "mock",
                spec_stale=False,
                stale_reasons=[],
                plan_beat=page.get("plan_beat") or "",
                script_scene_name=page.get("scene_name") or page.get("planned_scene_name"),
                script_visual_description=page.get("visual_description"),
                script_composition=page.get("composition"),
                script_dialogue=page.get("dialogue"),
                **STAMP,
            )
            if base["id"] in SPEC_OVERRIDES:
                base.update(SPEC_OVERRIDES[base["id"]])
            result.append(base)
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def send(self, payload, status=200):
        content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def prepare_reference_preview(self, project_id, data):
        time.sleep(getattr(self.server, "prompt_delay", 0))
        if data["entity_type"] == "prop" and getattr(self.server, "fail_prop_once", False):
            self.server.fail_prop_once = False
            raise ValueError("mock extraction failure")
        prompts = {
            role: f"One {role.replace('_', ' ')} reference for {data['entity_type']}."
            for role in data["roles"]
        }
        sources = data.get("source_asset_ids", []) if data.get("source_mode") == "manual" else []
        return dict(prompt_type="natural_language", prompts=prompts, source_asset_ids=sources)

    def start_reference_prompt_batch_job(self, project_id, items):
        with JOB_LOCK:
            has_active = any(
                item["kind"] == "reference_prompt_batch"
                and item["target_type"] == "comic_project"
                and item["target_id"] == project_id
                and item["status"] in ACTIVE_JOB_STATUSES
                for item in JOBS
            )
        if has_active:
            return self.send({"detail": {"code": "job.already_active", "message": "Active job already exists"}}, 409)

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
        job = create_mock_job(kind="reference_prompt_batch", lane="llm", project_id=project_id, target_type="comic_project", target_id=project_id, status=final_status, events=events)
        if first_error:
            job["error_code"] = first_error
        return self.send({"job": dict(job)}, 202)

    def stream_outline_chat(self, data):
        thread_id = str(data.get("thread_id", "mock-1"))
        message = str(data.get("message", ""))
        match = re.search(r"(\d+)$", thread_id)
        pid = int(match[1]) if match else 1
        latest = next((v for v in OUTLINE_VERSIONS if v["project_id"] == pid), OUTLINE)
        updated_version = dict(
            latest,
            version_id=max((v["version_id"] for v in OUTLINE_VERSIONS), default=20) + 1,
            project_id=pid,
            version_no=latest["version_no"] + 1,
            outline=f"{latest['outline']}\n\n补充：{message}",
            status="draft",
            confirmed_at=None,
            **STAMP,
        )
        OUTLINE_VERSIONS.insert(0, updated_version)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.end_headers()
        for event_name, payload in [
            ("token", {"text": f"已收到：{message}"}),
            ("outline_saved", {"outline": updated_version}),
            ("done", {"thread_id": thread_id, "outline": updated_version}),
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
            return self.send({"items": items[: int(query_map.get("limit", "200"))]})
        if match := re.fullmatch(r"/api/jobs/(\d+)", path):
            with JOB_LOCK:
                job = next((dict(item) for item in JOBS if item["id"] == int(match[1])), None)
            return self.send(job) if job else self.send({"detail": {"code": "job.not_found"}}, 404)
        if match := re.fullmatch(r"/api/jobs/(\d+)/events", path):
            raw_last = self.headers.get("Last-Event-ID") or query_map.get("last_event_id", "0")
            try:
                last_seq = int(raw_last)
            except ValueError:
                return self.send({"detail": {"code": "common.validation_error"}}, 422)
            return self.stream_job_events(int(match[1]), last_seq)
        if match := re.fullmatch(r"/api/scripts/(\d+)/drawing-versions", path):
            sid = int(match[1])
            return self.send([{"id": sid, "script_id": sid, "render_project_id": 1,
                               "render_script_id": sid, "style_text": None, "name": "A",
                               "revision": 1, "style_revision": 1}])
        if re.fullmatch(r"/api/drawing-versions/\d+/pages", path):
            return self.send([])
        if re.fullmatch(r"/api/scripts/(\d+)/drawing-impact", path):
            return self.send([])
        if path == "/api/projects":
            return self.send({"items": [serialize_project(p) for p in PROJECTS]})
        if match := re.fullmatch(r"/api/outline/projects/(\d+)/versions", path):
            pid = int(match[1])
            return self.send([serialize_outline_version(v) for v in OUTLINE_VERSIONS if v["project_id"] == pid])
        if match := re.fullmatch(r"/api/outline/projects/(\d+)/characters", path):
            pid = int(match[1])
            return self.send([c for c in CHARACTERS if c["project_id"] == pid])
        if match := re.fullmatch(r"/api/outline/characters/(\d+)/usage", path):
            cid = int(match[1])
            by_script = {}
            binding_count = 0
            for sc in SCRIPT_CHARACTERS:
                if sc.get("character_id") == cid:
                    binding_count += 1
                    sid = sc.get("script_id")
                    if sid is not None:
                        by_script.setdefault(sid, set()).add(sc.get("section_no") or 1)
            scripts = [
                dict(
                    id=sid,
                    title=next((s["title"] for s in SCRIPTS if s["id"] == sid), f"#{sid}"),
                    section_nos=sorted(sec_nos),
                )
                for sid, sec_nos in sorted(by_script.items())
            ]
            return self.send(dict(id=cid, binding_count=binding_count, scripts=scripts))
        if match := re.fullmatch(r"/api/outline/projects/(\d+)/character-extractions/pending", path):
            pid = int(match[1])
            pending = next((p for p in CHARACTER_EXTRACTIONS if p["project_id"] == pid and p["status"] == "pending"), None)
            return self.send(pending)
        if match := re.fullmatch(r"/api/outline/character-extractions/(\d+)", path):
            found = next((p for p in CHARACTER_EXTRACTIONS if p["id"] == int(match[1])), None)
            return self.send(found) if found else self.send({"detail": {"code": "common.not_found"}}, 404)
        if match := re.fullmatch(r"/api/projects/(\d+)/scripts", path):
            pid = int(match[1])
            return self.send([serialize_script(s) for s in SCRIPTS if s["project_id"] == pid])
        if match := re.fullmatch(r"/api/scripts/(\d+)", path):
            found = next((s for s in SCRIPTS if s["id"] == int(match[1])), None)
            return self.send(serialize_script(found)) if found else self.send({"detail": {"code": "script.not_found"}}, 404)
        if match := re.fullmatch(r"/api/scripts/(\d+)/(pages|sections|characters|scenes)", path):
            sid = int(match[1])
            script_pages = sorted([dict(p) for p in PAGES if p["script_id"] == sid], key=lambda x: x["page_no"])
            script_sections = [
                {**s, "pages": [p for p in script_pages if p["section_id"] == s["id"]]}
                for s in sorted((x for x in SCRIPT_SECTIONS if x["script_id"] == sid), key=lambda x: x["section_no"])
            ]
            data = {
                "pages": script_pages,
                "sections": script_sections,
                "characters": [dict(c) for c in SCRIPT_CHARACTERS if c["script_id"] == sid],
                "scenes": [dict(SCRIPT_SECTION_SCENE)] if sid == 101 else [],
            }
            return self.send({"items": data[match[2]]})
        if match := re.fullmatch(r"/api/(?:visual-settings|story-settings)/projects/(\d+)/(scenes|props|outfits|assets)", path):
            pid = int(match[1])
            bucket = {
                "scenes": [s for s in PROJECT_SCENES if s["project_id"] == pid],
                "props": [p for p in PROJECT_PROPS if p["project_id"] == pid],
                "outfits": [o for o in OUTFITS if o["project_id"] == pid],
                "assets": [a for a in ASSETS if a["project_id"] == pid],
            }[match[2]]
            return self.send(bucket)
        if match := re.fullmatch(r"/api/visual-settings/outfits/(\d+)/usage", path):
            oid = int(match[1])
            outfit = next((o for o in OUTFITS if o["id"] == oid), None)
            if outfit is None:
                return self.send({"detail": {"code": "visual.outfit_not_found"}}, 404)
            bindings = [
                dict(
                    id=sc["id"],
                    script_id=sc.get("script_id"),
                    section_no=sc.get("section_no"),
                    character_id=sc.get("character_id"),
                    name=sc.get("name"),
                )
                for sc in SCRIPT_CHARACTERS
                if sc.get("outfit_variant_id") == oid
            ]
            return self.send(dict(id=oid, status=outfit["status"], binding_count=len(bindings), bindings=bindings))
        if match := re.fullmatch(r"/api/visual-settings/scenes/(\d+)/usage", path):
            sid_scene = int(match[1])
            by_script = {}
            binding_count = 0
            for sec in SCRIPT_SECTIONS:
                if any(s["id"] == sid_scene for s in sec.get("scenes") or []):
                    binding_count += 1
                    by_script.setdefault(sec["script_id"], set()).add(sec["section_no"])
            asset_count = sum(1 for a in ASSETS if a.get("entity_type") == "scene" and a.get("scene_id") == sid_scene)
            scripts = [
                dict(
                    id=sid,
                    title=next((s["title"] for s in SCRIPTS if s["id"] == sid), f"#{sid}"),
                    section_nos=sorted(sec_nos),
                )
                for sid, sec_nos in sorted(by_script.items())
            ]
            return self.send(dict(id=sid_scene, binding_count=binding_count, asset_count=asset_count, scripts=scripts))
        if match := re.fullmatch(r"/api/visual-settings/props/(\d+)/usage", path):
            prop_id = int(match[1])
            asset_count = sum(1 for a in ASSETS if a.get("entity_type") == "prop" and a.get("prop_id") == prop_id)
            task_count = sum(1 for t in REFERENCE_TASKS if t.get("entity_type") == "prop" and t.get("prop_id") == prop_id)
            return self.send(dict(id=prop_id, asset_count=asset_count, task_count=task_count))
        if path == "/api/references/catalog":
            return self.send({"categories": [dict(entity_type=k, roles=[dict(role=r, label_key=f"visualSettings.roleLabels.{r}") for r in v]) for k, v in REFERENCE_ROLES.items()]})
        if match := re.fullmatch(r"/api/references/projects/(\d+)/characters", path):
            pid = int(match[1])
            return self.send({"items": [c for c in CHARACTERS if c["project_id"] == pid]})
        if match := re.fullmatch(r"/api/references/projects/(\d+)/generation-tasks", path):
            pid = int(match[1])
            items = [item for item in REFERENCE_TASKS if item["project_id"] == pid]
            return self.send({"items": items})
        if match := re.fullmatch(r"/api/references/generation-tasks/(\d+)", path):
            task = next((item for item in REFERENCE_TASKS if item["id"] == int(match[1])), None)
            return self.send(task) if task else self.send({"detail": {"code": "common.not_found"}}, 404)
        if path == "/api/image-generation/tools":
            return self.send({"items": [TOOL]})
        if path == "/api/image-specs/presets":
            kind_filter = query_map.get("kind")
            filtered = [p for p in PRESETS if p["kind"] == kind_filter] if kind_filter else list(PRESETS)
            return self.send(filtered)
        if match := re.fullmatch(r"/api/image-specs/compilations/(\d+)", path):
            comp = next((item for item in COMPILATIONS if item["id"] == int(match[1])), None)
            return self.send(comp) if comp else self.send({"detail": {"code": "image_spec.compilation_not_found"}}, 404)
        if match := re.fullmatch(r"/api/image-specs/scripts/(\d+)(/(compilations))?", path):
            sid = int(match[1])
            if match[3] == "compilations":
                return self.send([c for c in COMPILATIONS if c["script_id"] == sid])
            return self.send(_build_specs_for_script(sid))
        if match := re.fullmatch(r"/api/image-generation/batches/(\d+)", path):
            batch = next((item for item in BATCHES if item["id"] == int(match[1])), None)
            return self.send(batch) if batch else self.send({"detail": {"code": "image_generation.batch_not_found"}}, 404)
        if match := re.fullmatch(r"/api/image-generation/scripts/(\d+)/(batches|pages)", path):
            sid = int(match[1])
            if match[2] == "batches":
                return self.send({"items": [b for b in BATCHES if b["script_id"] == sid]})
            planned_items = planned_references()["items"]
            default_refs = [
                dict(object_id=1201, object_url="/api/objects/1201/content", label="林夏", role="identity_face", slot_label="<image1>"),
                dict(object_id=1202, object_url="/api/objects/1202/content", label="雾港维修店", role="scene_master", slot_label="<image2>"),
            ]
            ref_items = [
                dict(
                    object_id=item.get("object_id"),
                    object_url=item.get("object_url") or f"/api/objects/{item['object_id']}/content",
                    label=(item.get("owner") or {}).get("name") or "参考图",
                    role=item.get("role"),
                    slot_label=f"<image{idx}>" if len(planned_items) > 1 else f"#{idx}",
                )
                for idx, item in enumerate(planned_items, start=1)
                if item.get("object_id") or item.get("object_url")
            ] or default_refs
            return self.send({"items": [build_generation_page_payload(p, planned_items=planned_items, ref_items=ref_items) for p in PAGES if p["script_id"] == sid]})
        if path == "/api/image-generation/runs/1901":
            inputs = {"schema_version": 1, "order_known": True, "capacity": 0, "items": [], "omitted": [dict(item, reason_code="reference.capacity_exceeded") for item in planned_references()["items"]]}
            return self.send(dict(id=1901, generation_task_id=901, batch_task_id=901, page_id=1001, image_spec_id=2000, tool_preset_id=1, provider=TOOL["provider"], prompt_type=TOOL["prompt_type"], candidate_index=1, seed=1, seed_applied=False, seed_strategy="per_page", status="succeeded", external_request_id="mock-only", workflow=None, workflow_hash=None, bindings={}, resolved_assets=[], degradations=[], applied_spec={"reference_inputs": inputs, "prompt": {"positive": "模拟文字提示词；该工具未发送参考图片", "negative": ""}}, error_code=None, error_message=None, finished_at=NOW, **STAMP))
        if path.endswith("/readiness"):
            return self.send({"ready": False, "batch_task_id": 901, "metric_version": "mock", "errors": [], "warnings": [], "runtime": None, "track_count": 0, "incomplete_tracks": [], "source_hash": "mock", "reference_baseline": None})
        if match := re.fullmatch(r"/api/consistency-evaluations/batches/(\d+)/tasks", path):
            return self.send({"items": [item for item in CONSISTENCY_TASKS if item["batch_task_id"] == int(match[1])]})
        if match := re.fullmatch(r"/api/consistency-evaluations/tasks/(\d+)", path):
            task = next((item for item in CONSISTENCY_TASKS if item["id"] == int(match[1])), None)
            return self.send(task) if task else self.send({"detail": {"code": "consistency.task_not_found"}}, 404)
        if path == "/api/settings/app":
            return self.send({"script_section_max_concurrency": 2, "ai_output_language": "follow_ui"})
        if path == "/api/settings/llm":
            if getattr(self.server, "no_llm", False):
                return self.send({"items": [], "active_config_id": None})
            return self.send({"active_config_id": 1, "items": [dict(id=1, name="Mock Local LLM", provider="ollama", base_url="http://127.0.0.1:11434", model_names=["mock-local-llm"], default_model="mock-local-llm", api_key=None, api_key_set=False, is_active=True, **STAMP)]})
        if path == "/api/settings/llm/providers":
            return self.send([dict(value="ollama", label="Ollama", requires_base_url=False, model_prefixes=[]), dict(value="deepseek", label="DeepSeek", requires_base_url=False, model_prefixes=[])])
        if path == "/api/settings/jev":
            return self.send(dict(base_url="https://api.jev.example", model="jev-mock-v1", api_key=None, api_key_set=False, script_supervisor_enabled=False, pass_threshold=0.98, updated_at=NOW))
        if path == "/api/settings/system-prompts":
            return self.send([dict(key=k, content=f"默认 {k}", default_content=f"默认 {k}", is_overridden=False, default_files=[f"{k}.md"]) for k in ("outline_conversation", "script_planning", "script_writer", "reference_prompt")])
        if re.fullmatch(r"/api/settings/llm/configs/\d+/system-prompts", path):
            return self.send([dict(key="mock-local-llm", content="", default_content="", is_overridden=False, default_files=[])])
        if path == "/api/settings/script-review-rules":
            default_rule = dict(id="single_moment", name="单一瞬间", criterion="每页只表现同一空间的单个定格瞬间。", allowed_examples="角色推开门。", blocked_examples="角色先坐下再走出。", enabled=True, jev_context_sources=["page_conditions", "bound_scene"])
            return self.send(dict(rules=[default_rule], defaults=[default_rule], context_options=["outline", "section_plan", "page_plan", "bound_scene", "bound_characters", "page_conditions"], updated_at=NOW))
        if path == "/api/settings/consistency-evaluation":
            return self.send(dict(cids_cross_min=0.5, cids_self_min=0.5, csd_cross_min=0.5, csd_self_min=0.5, occm_min=0.5, copy_paste_max=0.5, metric_version="mock", runtime=dict(ready=False, python_executable="mock-python", source_root="mock-source", pretrain_root="mock-weights", missing_modules=[], missing_source_files=[], missing_weights=[], invalid_source_files=[], invalid_weights=[], onnx_cuda_available=False, arcface_provider="cpu", torch_version=None, cuda_available=False, cuda_device=None, detail=None, metric_version="mock")))
        if re.fullmatch(r"/api/objects/\d+/content", path):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG)))
            self.end_headers()
            return self.wfile.write(PNG)
        return self.send({"code": "common.not_found", "message": "Mock endpoint not configured"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if path.endswith("/assets/upload"):
            mime = BytesParser(policy=policy.default).parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
            fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True) for part in mime.iter_parts()}
            project_id = int(path.split("/")[4])
            asset_id = 1200 + len(ASSETS)
            asset = dict(
                id=asset_id,
                project_id=project_id,
                entity_type=fields["entity_type"].decode(),
                character_id=int(fields["character_id"]) if fields.get("character_id") else None,
                scene_id=int(fields["scene_id"]) if fields.get("scene_id") else None,
                prop_id=int(fields["prop_id"]) if fields.get("prop_id") else None,
                outfit_variant_id=int(fields["outfit_variant_id"]) if fields.get("outfit_variant_id") else None,
                role=fields["role"].decode(),
                object_id=asset_id,
                object_url=f"/api/objects/{asset_id}/content",
                mime_type="image/png",
                sha256="mock",
                width=1,
                height=1,
                version=1,
                status="draft",
                source="upload",
                source_image_id=None,
                derived_from_asset_id=None,
                approved_at=None,
                **STAMP,
            )
            ASSETS.insert(0, asset)
            return self.send(asset)
        data = json.loads(raw or "{}")
        if match := re.fullmatch(r"/api/jobs/(\d+)/suspend", path):
            job_id = int(match[1])
            with JOB_LOCK:
                job = next((item for item in JOBS if item["id"] == job_id), None)
                if job is None:
                    return self.send({"detail": {"code": "job.not_found"}}, 404)
                job["cancel_requested"] = True
                if job["status"] == "queued":
                    job["status"] = "suspended"
                    job["finished_at"] = NOW
                    append_mock_job_event(job_id, "status", {"status": "suspended"})
                return self.send(dict(job))
        if path == "/api/outline/sessions/resolve":
            pid = int(data["project_id"])
            return self.send(dict(session_id=pid, project_id=pid, thread_id=f"mock-{pid}", purpose="outline", outline_versions=[serialize_outline_version(v) for v in OUTLINE_VERSIONS if v["project_id"] == pid], characters=[c for c in CHARACTERS if c["project_id"] == pid], pending_extraction=next((p for p in CHARACTER_EXTRACTIONS if p["project_id"] == pid and p["status"] == "pending"), None), messages=[]))
        if path == "/api/outline/chat/stream":
            return self.stream_outline_chat(data)
        if match := re.fullmatch(r"/api/outline/projects/(\d+)/characters/extract", path):
            pid = int(match[1])
            proposal = dict(id=len(CHARACTER_EXTRACTIONS) + 1, project_id=pid, outline_version_id=data.get("outline_version_id"), job_id=None, status="pending", items=[], **STAMP)
            CHARACTER_EXTRACTIONS.insert(0, proposal)
            job = create_mock_job(kind="character_extraction", lane="llm", project_id=pid, target_type="comic_project", target_id=pid, status="succeeded", events=[("status", {"status": "succeeded", "result": {"proposal_id": proposal["id"]}})])
            proposal["job_id"] = job["id"]
            return self.send({"job": dict(job)}, 202)
        if match := re.fullmatch(r"/api/projects/(\d+)/scripts", path):
            pid = int(match[1])
            script = dict(id=max((s["id"] for s in SCRIPTS), default=100) + 1, project_id=pid, outline_version_id=data.get("outline_version_id"), outline_version_no=1, title=data.get("title") or "新剧本", total_pages=int(data.get("total_pages", 2)), user_requirement=data.get("user_requirement"), plan_status="empty", plan_confirmed_at=None, section_count=0, ready_page_count=0, passed_page_count=0, last_output_language=None, generated_image_count=0, selected_image_count=0, **STAMP)
            SCRIPTS.insert(0, script)
            return self.send(serialize_script(script))
        if match := re.fullmatch(r"/api/scripts/(\d+)/plan/preview-impact", path):
            sid = int(match[1])
            return self.send(_preview_script_plan_impact(sid, data))
        if match := re.fullmatch(r"/api/scripts/pages/(\d+)/approve-manual", path):
            page_id = int(match[1])
            target = next((p for p in PAGES if p["id"] == page_id), None)
            if target is None:
                return self.send({"detail": {"code": "script.page_not_found"}}, 404)
            if not (target.get("visual_description") or "").strip():
                return self.send({"detail": {"code": "script.trial.structure_invalid", "message": "画面描写不能为空"}}, 422)
            target.update(
                script_review_status="passed",
                script_review_error=None,
                script_review_annotations=[],
                status="script_ready" if target.get("status") in {"draft", "planned"} else target.get("status", "script_ready"),
            )
            return self.send(dict(target))
        if match := re.fullmatch(r"/api/scripts/(\d+)/plan/generate", path):
            sid = int(match[1])
            script = next((s for s in SCRIPTS if s["id"] == sid), SCRIPT)
            script["plan_status"] = "draft"
            if data.get("output_language") in {"zh", "en"}:
                script["last_output_language"] = data["output_language"]
            job = create_mock_job(kind="script_planning", lane="llm", project_id=script["project_id"], target_type="comic_script", target_id=sid, status="succeeded")
            return self.send({"job": dict(job), "script": serialize_script(script)}, 202)
        if match := re.fullmatch(r"/api/scripts/(\d+)/plan/confirm", path):
            sid = int(match[1])
            script = next((s for s in SCRIPTS if s["id"] == sid), SCRIPT)
            script["plan_status"] = "confirmed"
            script["plan_confirmed_at"] = NOW
            return self.send({"script": serialize_script(script), "created_outfits": 0, "reused_outfits": 1, "preserved_outfits": 0, "skipped_characters": 0})
        if match := re.fullmatch(r"/api/scripts/(\d+)/plan/unlock", path):
            sid = int(match[1])
            script = next((s for s in SCRIPTS if s["id"] == sid), SCRIPT)
            script["plan_status"] = "draft"
            script["plan_confirmed_at"] = None
            return self.send(serialize_script(script))
        if match := re.fullmatch(r"/api/scripts/(\d+)/(write|review)", path):
            sid = int(match[1])
            script = next((s for s in SCRIPTS if s["id"] == sid), SCRIPT)
            kind = "script_review" if match[2] == "review" else "script_writing"
            if data.get("output_language") in {"zh", "en"}:
                script["last_output_language"] = data["output_language"]
            job = create_mock_job(kind=kind, lane="llm", project_id=script["project_id"], target_type="comic_script", target_id=sid, status="succeeded")
            return self.send({"job": dict(job), "script": serialize_script(script), "skipped_manual_page_nos": []}, 202)
        if match := re.fullmatch(r"/api/(?:visual-settings|story-settings)/projects/(\d+)/scenes", path):
            scene = dict(id=100 + len(PROJECT_SCENES), project_id=int(match[1]), scene_key=data.get("scene_key") or f"scene-{len(PROJECT_SCENES)}", name=data["name"], location_type=data.get("location_type", ""), environment_details=data.get("environment_details", ""), color_palette=data.get("color_palette", ""), landmarks=data.get("landmarks", []), spatial_relations=data.get("spatial_relations", {}), camera_presets=data.get("camera_presets", []), source="manual", status=data.get("status", "approved"), approved_at=NOW, **STAMP)
            PROJECT_SCENES.append(scene)
            return self.send(scene)
        if match := re.fullmatch(r"/api/visual-settings/projects/(\d+)/props", path):
            prop = dict(id=100 + len(PROJECT_PROPS), project_id=int(match[1]), prop_key=data.get("prop_key") or f"prop-{len(PROJECT_PROPS)}", name=data["name"], description=data.get("description", ""), status=data.get("status", "approved"), approved_at=NOW, **STAMP)
            PROJECT_PROPS.append(prop)
            return self.send(prop)
        if match := re.fullmatch(r"/api/visual-settings/projects/(\d+)/outfits", path):
            item = dict(data, id=3000 + len(OUTFITS), project_id=int(match[1]), version=2, status="approved" if data.get("apply_to") else "draft", approved_at=NOW if data.get("apply_to") else None, **STAMP)
            OUTFITS.insert(0, item)
            return self.send(item)
        if match := re.fullmatch(r"/api/visual-settings/(outfits|scenes|props)/(\d+)/status", path):
            bucket = {"outfits": OUTFITS, "scenes": PROJECT_SCENES, "props": PROJECT_PROPS}[match[1]]
            item = next(x for x in bucket if x["id"] == int(match[2]))
            item.update(status=data["status"], approved_at=NOW if data["status"] == "approved" else None)
            return self.send(item)
        if match := re.fullmatch(r"/api/visual-settings/assets/(\d+)/status", path):
            asset = next(item for item in ASSETS if item["id"] == int(match[1]))
            set_reference_asset_status(asset, data["status"])
            return self.send(asset)
        if match := re.fullmatch(r"/api/references/projects/(\d+)/generation-tasks/batch", path):
            batch_neg = data.get("negative_prompt")
            batch_neg_id = data.get("negative_prompt_preset_id")
            pairs = []
            for item in data["items"]:
                merged = dict(item)
                if merged.get("negative_prompt") is None and batch_neg is not None:
                    merged["negative_prompt"] = batch_neg
                if merged.get("negative_prompt_preset_id") is None and batch_neg_id is not None:
                    merged["negative_prompt_preset_id"] = batch_neg_id
                pairs.append(create_reference_mock_task(int(match[1]), merged, job_delay=getattr(self.server, "job_delay", 0.0)))
            return self.send({"items": [{"job": job, "task": task} for task, job in pairs]}, 202)
        if match := re.fullmatch(r"/api/references/projects/(\d+)/prompt-preview/batch", path):
            return self.start_reference_prompt_batch_job(int(match[1]), data["items"])
        if match := re.fullmatch(r"/api/references/projects/(\d+)/(prompt-preview|generation-tasks)", path):
            pid = int(match[1])
            if match[2] == "prompt-preview":
                try:
                    return self.send(self.prepare_reference_preview(pid, data))
                except ValueError:
                    return self.send({"detail": {"code": "reference.profile_extraction_failed"}}, 422)
            task, job = create_reference_mock_task(pid, data, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": task}, 202)
        if match := re.fullmatch(r"/api/references/generation-tasks/(\d+)/continue", path):
            task = next((item for item in REFERENCE_TASKS if item["id"] == int(match[1])), None)
            if task is None:
                return self.send({"detail": {"code": "reference_generation.task_not_found"}}, 404)
            job = _start_reference_job(task, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": dict(job), "task": json.loads(json.dumps(task))}, 202)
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
                            asset_id = 1200 + len(ASSETS)
                            asset = dict(
                                id=asset_id,
                                project_id=task["project_id"],
                                entity_type=task["entity_type"],
                                character_id=task.get("character_id"),
                                scene_id=task.get("scene_id"),
                                prop_id=task.get("prop_id"),
                                outfit_variant_id=task.get("outfit_variant_id"),
                                role=role,
                                object_id=asset_id,
                                object_url=f"/api/objects/{asset_id}/content",
                                mime_type="image/png",
                                sha256="mock",
                                width=1,
                                height=1,
                                version=1,
                                status="approved",
                                source="generated",
                                source_image_id=None,
                                derived_from_asset_id=None,
                                approved_at=NOW,
                                **STAMP,
                            )
                            image["promoted_asset_id"] = asset["id"]
                            ASSETS.insert(0, asset)
                            set_reference_asset_status(asset, "approved")
                            return self.send(asset)
        if path == "/api/image-specs/presets":
            next_id = max((p["id"] for p in PRESETS), default=0) + 1
            if data.get("is_default"):
                for p in PRESETS:
                    if p["kind"] == data.get("kind"):
                        p["is_default"] = False
            preset = dict(
                id=next_id,
                name=data.get("name", ""),
                kind=data.get("kind", "negative_prompt"),
                content=data.get("content", ""),
                tag_content=data.get("tag_content", ""),
                natural_language_content=data.get("natural_language_content", ""),
                description=data.get("description", ""),
                is_default=bool(data.get("is_default", False)),
                **STAMP,
            )
            PRESETS.append(preset)
            return self.send(preset, 201)
        if match := re.fullmatch(r"/api/image-specs/pages/(\d+)", path):
            page_id = int(match[1])
            page = next((p for p in PAGES if p["id"] == page_id), None)
            if page is None:
                return self.send({"detail": {"code": "image_spec.page_not_found"}}, 404)
            prompt_type = str(data.get("prompt_type") or "natural_language")
            positive_prompt = str(data.get("positive_prompt") or "").strip()
            if prompt_type not in {"tag", "natural_language", "hybrid"} or not positive_prompt:
                return self.send({"detail": {"code": "common.validation_error"}}, 422)
            ref_ids = data.get("reference_asset_ids") or []
            ref_assets = [a for a in ASSETS if a["id"] in ref_ids]
            ref_plan = {
                "schema_version": 1,
                "items": [
                    dict(a, asset_id=a["id"], order=idx, purpose="manual", reason="manual", reason_code="reference.selection.manual", is_primary=True)
                    for idx, a in enumerate(ref_assets, 1)
                ],
                "omitted": [],
                "fallbacks": [],
            }
            spec_id = 3000 + len(MANUAL_SPECS) + 1
            spec_entry = dict(id=spec_id, positive_prompt=positive_prompt, spec={"reference_plan": ref_plan})
            MANUAL_SPECS[(page_id, prompt_type)] = spec_entry
            if page.get("status") in {"draft", "planned", "script_ready"}:
                page["status"] = "spec_ready"
            built = next(
                s for s in _build_specs_for_script(page["script_id"])
                if s["page_id"] == page_id and s["prompt_type"] == prompt_type
            )
            return self.send(built, 201)
        if match := re.fullmatch(r"/api/image-specs/scripts/(\d+)/compile", path):
            comp, job = create_image_spec_compile_mock_task(int(match[1]), job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": comp}, 202)
        if match := re.fullmatch(r"/api/image-specs/(\d+)/reset", path):
            spec_id = int(match[1])
            SPEC_OVERRIDES.pop(spec_id, None)
            for key, entry in list(MANUAL_SPECS.items()):
                if entry["id"] == spec_id:
                    MANUAL_SPECS.pop(key, None)
            found = next((s for s in _build_specs_for_script(101) if s["id"] == spec_id), None)
            return self.send(found) if found else self.send({"detail": {"code": "common.not_found"}}, 404)
        if match := re.fullmatch(r"/api/image-generation/scripts/(\d+)/generate", path):
            batch, job = create_image_generation_mock_task(script_id=int(match[1]), payload=data, job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": batch}, 202)
        if match := re.fullmatch(r"/api/image-generation/pages/(\d+)/generate", path):
            batch, job = create_image_generation_mock_task(script_id=101, payload=data, page_id=int(match[1]), job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": batch}, 202)
        if match := re.fullmatch(r"/api/image-generation/pages/(\d+)/images/(\d+)/select", path):
            page_id, image_id = int(match[1]), int(match[2])
            page = next((item for item in PAGES if item["id"] == page_id), None)
            if page is None:
                return self.send({"detail": {"code": "image_generation.page_not_found"}}, 404)
            SELECTED_IMAGE_BY_PAGE[page_id] = image_id
            planned_items = planned_references()["items"]
            return self.send(build_generation_page_payload(page, planned_items=planned_items, ref_items=[]))
        if match := re.fullmatch(r"/api/consistency-evaluations/batches/(\d+)", path):
            task, job = create_consistency_mock_task(int(match[1]), job_delay=getattr(self.server, "job_delay", 0.0))
            return self.send({"job": job, "task": task}, 202)
        return self.send({"code": "common.not_found", "message": "Generation is disabled in this mock"}, 404)

    def do_PUT(self):
        path = urlparse(self.path).path
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
        if match := re.fullmatch(r"/api/visual-settings/scenes/(\d+)", path):
            item = next(s for s in PROJECT_SCENES if s["id"] == int(match[1]))
            item.update(data)
            return self.send(item)
        if match := re.fullmatch(r"/api/visual-settings/props/(\d+)", path):
            item = next(p for p in PROJECT_PROPS if p["id"] == int(match[1]))
            item.update(data)
            return self.send(item)
        if match := re.fullmatch(r"/api/visual-settings/section-characters/(\d+)/outfit", path):
            SCRIPT_CHARACTER["outfit_variant_id"] = data["outfit_variant_id"]
            return self.send({"id": int(match[1]), **data})
        if match := re.fullmatch(r"/api/scripts/pages/(\d+)", path):
            target = next((p for p in PAGES if p["id"] == int(match[1])), None)
            if target is not None:
                target.update({k: v for k, v in data.items() if k in {"visual_description", "composition", "temporary_state", "dialogue", "scene_id", "scene_conditions"}})
                target.update(status="script_ready", script_source="manual", script_review_status="unreviewed", script_review_error=None, script_review_annotations=[])
                return self.send(target)
        if match := re.fullmatch(r"/api/scripts/(\d+)/plan", path):
            sid = int(match[1])
            script = next((s for s in SCRIPTS if s["id"] == sid), None)
            if script is None:
                return self.send({"detail": {"code": "script.not_found"}}, 404)
            impact = _preview_script_plan_impact(sid, data)
            if data.get("total_pages"):
                script["total_pages"] = int(data["total_pages"])
            if script["plan_status"] == "empty":
                script["plan_status"] = "draft"
            script_pages = sorted([dict(p) for p in PAGES if p["script_id"] == sid], key=lambda x: x["page_no"])
            script_sections = [
                {**s, "pages": [p for p in script_pages if p["section_id"] == s["id"]]}
                for s in sorted((x for x in SCRIPT_SECTIONS if x["script_id"] == sid), key=lambda x: x["section_no"])
            ]
            return self.send(
                dict(
                    script=serialize_script(script),
                    sections=script_sections,
                    impact_summary=dict(
                        outdated_page_nos=impact["outdated_page_nos"],
                        stale_spec_page_nos=impact["stale_spec_page_nos"],
                    ),
                )
            )
        if match := re.fullmatch(r"/api/image-specs/presets/(\d+)", path):
            preset_id = int(match[1])
            target = next((p for p in PRESETS if p["id"] == preset_id), None)
            if target is None:
                return self.send({"detail": {"code": "image_spec.preset_not_found"}}, 404)
            if data.get("is_default"):
                for p in PRESETS:
                    if p["kind"] == target["kind"] and p["id"] != preset_id:
                        p["is_default"] = False
            for field in ("name", "content", "tag_content", "natural_language_content", "description", "is_default"):
                if field in data:
                    target[field] = data[field]
            return self.send(dict(target))
        if match := re.fullmatch(r"/api/image-specs/(\d+)", path):
            spec_id = int(match[1])
            SPEC_OVERRIDES[spec_id] = dict(source="manual", positive_prompt=data.get("positive_prompt", ""))
            found = next((s for s in _build_specs_for_script(101) if s["id"] == spec_id), None)
            return self.send(found) if found else self.send({"detail": {"code": "common.not_found"}}, 404)
        return self.send({"code": "common.not_found", "message": "Mock endpoint not configured"}, 404)

    def do_DELETE(self):
        path = urlparse(self.path).path
        if match := re.fullmatch(r"/api/scripts/pages/(\d+)/script", path):
            target = next((p for p in PAGES if p["id"] == int(match[1])), None)
            if target is None:
                return self.send({"detail": {"code": "script.page_not_found"}}, 404)
            target.update(visual_description=None, composition=None, temporary_state=None, dialogue=None, scene_id=None, status="draft", script_source="generated", script_review_status="unreviewed", script_review_error=None, script_review_annotations=[])
            return self.send(dict(target))
        if match := re.fullmatch(r"/api/image-specs/presets/(\d+)", path):
            preset_id = int(match[1])
            PRESETS[:] = [item for item in PRESETS if item["id"] != preset_id]
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if match := re.fullmatch(r"/api/visual-settings/(scenes|props|outfits)/(\d+)", path):
            kind_name = match[1]
            target_id = int(match[2])
            if kind_name == "props":
                asset_count = sum(1 for a in ASSETS if a.get("entity_type") == "prop" and a.get("prop_id") == target_id)
                task_count = sum(1 for t in REFERENCE_TASKS if t.get("entity_type") == "prop" and t.get("prop_id") == target_id)
                if asset_count > 0 or task_count > 0:
                    return self.send(
                        {
                            "detail": {
                                "code": "visual.prop_in_use",
                                "message": "该道具已被参考素材或参考图任务引用，请改用归档。",
                                "params": {"asset_count": asset_count, "task_count": task_count},
                            }
                        },
                        409,
                    )
            bucket = {"scenes": PROJECT_SCENES, "props": PROJECT_PROPS, "outfits": OUTFITS}[kind_name]
            bucket[:] = [item for item in bucket if item["id"] != target_id]
            return self.send({"id": target_id})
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
