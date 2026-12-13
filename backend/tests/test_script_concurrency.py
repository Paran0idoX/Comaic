"""并发调度与增量复审的确定性离线回归，不使用真实 Provider 或个人数据库。"""

import asyncio
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest

from backend.agents.script_supervisor_agent import (
    JEV_REVIEW_CONCURRENCY,
    LLM_REVIEW_CONCURRENCY,
    ScriptSupervisorAgent,
)
from backend.decision_clients.models import JevConfigInput
from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ConversationSession,
    OutlineVersion,
    ScriptCharacter,
    ScriptGenerationTask,
    ScriptScene,
    ScriptSection,
)
from backend.models.enums import (
    JobStatus,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
    ScriptSectionStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_service import (
    ScriptConcurrency,
    ScriptService,
    SectionGenerationWork,
    SectionSnapshot,
)
from backend.tests.job_test_helpers import run_script_generation_job, run_script_review_job
from backend.tests.script_review_mock import assessment_page
from backend.tests.test_jev_supervisor import Decision, ENABLED, pages_context
from backend.tests.test_page_visual_context import context_service  # noqa: F401 - pytest fixture
from backend.utils.script_review_rule_loader import default_script_review_rules


class Probe:
    """用事件保持请求在途，证明达到上限且退出后释放名额。"""

    def __init__(self, target):
        self.target = target
        self.active = 0
        self.peak = 0
        self.total = 0
        self.ready = asyncio.Event()
        self.release = asyncio.Event()

    async def call(self):
        self.active += 1
        self.total += 1
        self.peak = max(self.peak, self.active)
        if self.active >= self.target:
            self.ready.set()
        try:
            await self.release.wait()
        finally:
            self.active -= 1


def facts_from_request(payload):
    content = payload["messages"][0].content
    return json.loads(content[content.index("{\n"):])


class PageModel:
    """按真实单页事实协议返回结构化结果，保留并发探针。"""

    def __init__(self, probe=None):
        self.probe = probe
        self.facts = []

    async def ainvoke(self, payload, config=None):
        facts = facts_from_request(payload)
        self.facts.append(facts)
        assert len(facts["pages"]) == 1 and facts["readonly_pages"] == {}
        page = next(iter(facts["pages"].values()))
        if self.probe is not None:
            await self.probe.call()
        return {"structured_response": {"reviews": [assessment_page(page, default_script_review_rules())]}}


async def finish_or_cancel(task):
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _seed_locked_task(
    session,
    *,
    sizes: list[int],
    limit: int,
    status: ScriptGenerationTaskStatus = ScriptGenerationTaskStatus.SUSPENDED,
    seed_pages: bool = False,
):
    """在真实 SQLite 会话中构造已锁定分段计划的脚本任务，用于真实 Handler 并发回归。"""

    repository = ComicRepository(session)
    repository.update_app_settings(script_section_max_concurrency=limit)

    project = ComicProject(title="并发测试项目")
    session.add(project)
    session.flush()
    outline_session = ConversationSession(
        project_id=project.id,
        thread_id=f"concurrency-thread-{project.id}-{uuid4().hex[:8]}",
    )
    session.add(outline_session)
    session.flush()
    outline = OutlineVersion(
        session_id=outline_session.id,
        project_id=project.id,
        version_no=1,
        content="合成大纲",
        status=OutlineVersionStatus.ACTIVE,
        confirmed_at=datetime.now(timezone.utc),
    )
    session.add(outline)
    session.flush()

    total_pages = sum(sizes)
    context = pages_context(total_pages)
    scene_def = deepcopy(context["section_scenes"][0])
    char_def = deepcopy(context["section_characters"][0])

    section_plan = []
    start = 1
    for number, size in enumerate(sizes, start=1):
        end = start + size - 1
        section_plan.append(
            {
                "section_no": number,
                "page_start": start,
                "page_end": end,
                "title": "合成分段",
                "description": "合成剧情",
                "scenes": [deepcopy(scene_def)],
                "characters": [deepcopy(char_def)],
                "page_plan": [
                    {
                        "page_no": pno,
                        "scene_key": scene_def["scene_key"],
                        "beat": f"第 {pno} 页核心剧情",
                    }
                    for pno in range(start, end + 1)
                ],
            }
        )
        start = end + 1

    task = ScriptGenerationTask(
        project_id=project.id,
        outline_version_id=outline.id,
        mode=ScriptGenerationMode.BATCH,
        status=status,
        total_pages=total_pages,
        section_plan=section_plan,
    )
    session.add(task)
    session.flush()

    scene = ScriptScene(
        task_id=task.id,
        scene_key=scene_def["scene_key"],
        name=scene_def["name"],
        environment_details=scene_def["environment_details"],
    )
    session.add(scene)
    session.flush()

    sections: list[ScriptSection] = []
    pages: list[ComicPage] = []
    for item in section_plan:
        sec = ScriptSection(
            task_id=task.id,
            section_no=item["section_no"],
            page_start=item["page_start"],
            page_end=item["page_end"],
            title=item["title"],
            description=item["description"],
            status=(
                ScriptSectionStatus.COMPLETED
                if status == ScriptGenerationTaskStatus.SUCCEEDED
                else ScriptSectionStatus.GENERATING
            ),
        )
        session.add(sec)
        session.flush()
        sections.append(sec)

        char = ScriptCharacter(
            section_id=sec.id,
            character_key=char_def["character_key"],
            name=char_def["name"],
            section_role=char_def.get("section_role", "出场角色"),
        )
        session.add(char)
        session.flush()

        if seed_pages:
            sample = context["pages"][0]
            for pno in range(sec.page_start, sec.page_end + 1):
                page = ComicPage(
                    project_id=project.id,
                    section_id=sec.id,
                    scene_id=scene.id,
                    page_no=pno,
                    summary=sample["summary"],
                    characters=sample["characters"],
                    clothing=sample["clothing"],
                    scene=sample["scene"],
                    composition=sample["composition"],
                    character_action=sample["character_action"],
                    dialogue=sample["dialogue"],
                    scene_conditions=deepcopy(sample["scene_conditions"]),
                    script_review_status=PageScriptReviewStatus.UNREVIEWED,
                )
                page.visual_characters = [char]
                session.add(page)
                session.flush()
                pages.append(page)

    session.commit()
    return repository, ScriptService(repository), task, sections, pages, context


def _patch_generation_agents(monkeypatch, context, *, generate=None, review=None):
    class Writer:
        async def generate_page(self, **kwargs):
            if generate is not None:
                await generate(**kwargs)
            page = deepcopy(context["pages"][0])
            page["section_no"] = kwargs["current_section"]["section_no"]
            page["page_no"] = kwargs["target_page_no"]
            page["summary"] = "合成修订" if kwargs["is_revision"] else "合成初稿"
            return [page]

    def supervisor(**kwargs):
        kwargs = dict(kwargs)
        kwargs["jev_config"] = JevConfigInput()
        agent = ScriptSupervisorAgent(llm=object(), **kwargs)

        async def llm(*, pages, readonly_pages, **review_context):
            assert len(pages) == 1 and not readonly_pages
            page = pages[0]
            passed = await review(page=page, **review_context) if review is not None else True
            return {
                "reviews": [
                    {
                        "page_no": page["page_no"],
                        "passed": passed,
                        "summary": "合成审查",
                        "revision_suggestions": [] if passed else ["修订本页"],
                    }
                ]
            }

        agent._review_with_llm = llm
        return agent

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", supervisor)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,limit", [("jev", JEV_REVIEW_CONCURRENCY), ("llm", LLM_REVIEW_CONCURRENCY)])
async def test_request_limits_are_shared_across_supervisors(kind, limit):
    assert (JEV_REVIEW_CONCURRENCY, LLM_REVIEW_CONCURRENCY) == (50, 150)
    probe = Probe(limit)
    slots = asyncio.Semaphore(limit)

    class SlowDecision(Decision):
        async def evaluate(self, state, questions):
            await probe.call()
            return await super().evaluate(state, questions)

    agents = [
        ScriptSupervisorAgent(
            llm=object(),
            rules_snapshot=default_script_review_rules(),
            jev_config=ENABLED if kind == "jev" else JevConfigInput(),
            decision_client=SlowDecision(),
            **({"decision_slots": slots} if kind == "jev" else {"llm_slots": slots}),
        )
        for _ in range(2)
    ]
    count = 8 if kind == "jev" else 90
    for agent in agents:
        agent._agent = PageModel(probe if kind == "llm" else None)

    async def run():
        return await asyncio.gather(*(agent.review_section_pages(**pages_context(count)) for agent in agents))

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(probe.ready.wait(), 5)
        assert probe.active == limit
        probe.release.set()
        results = await asyncio.wait_for(task, 5)
        assert probe.peak == limit
        assert probe.total == count * 2 * (8 if kind == "jev" else 1)
        assert all(len(result["reviews"]) == count for result in results)
        assert all(len(agent.diagnostics) == count for agent in agents)
        assert probe.active == 0 and slots._value == limit
    finally:
        probe.release.set()
        await finish_or_cancel(task)


@pytest.mark.asyncio
async def test_page_fallback_does_not_wait_for_other_jev_pages_and_llm_initializes_once(monkeypatch):
    waiting = asyncio.Event()
    release = asyncio.Event()
    fallback = asyncio.Event()

    class MixedDecision(Decision):
        async def evaluate(self, state, questions):
            if state["page"]["page_no"] == 2:
                waiting.set()
                await release.wait()
            return await super().evaluate(state, questions)

    model = PageModel()
    original = model.ainvoke

    async def invoke(*args, **kwargs):
        fallback.set()
        return await original(*args, **kwargs)

    model.ainvoke = invoke
    created = []
    monkeypatch.setattr(
        "backend.agents.script_supervisor_agent.create_structured_agent",
        lambda **kwargs: created.append(kwargs) or model,
    )
    agent = ScriptSupervisorAgent(
        llm=object(),
        jev_config=ENABLED,
        rules_snapshot=default_script_review_rules(),
        decision_client=MixedDecision(probabilities={1: 0.1, 2: 0.1}),
    )
    task = asyncio.create_task(agent.review_section_pages(**pages_context(2)))
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        await asyncio.wait_for(fallback.wait(), 5)
        assert not task.done()
        release.set()
        result = await asyncio.wait_for(task, 5)
        assert [review["page_no"] for review in result["reviews"]] == [1, 2]
        assert len(created) == 1 and len(model.facts) == 2
        assert agent.diagnostics[1]["llm"] is not agent.diagnostics[2]["llm"]
    finally:
        release.set()
        await finish_or_cancel(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["jev", "llm"])
async def test_cancellation_closes_running_and_queued_requests(kind):
    probe = Probe(2)
    slots = asyncio.Semaphore(2)

    class SlowDecision(Decision):
        async def evaluate(self, state, questions):
            await probe.call()
            return await super().evaluate(state, questions)

    agent = ScriptSupervisorAgent(
        llm=object(),
        jev_config=ENABLED if kind == "jev" else JevConfigInput(),
        decision_client=SlowDecision(),
        rules_snapshot=default_script_review_rules(),
        **({"decision_slots": slots} if kind == "jev" else {"llm_slots": slots}),
    )
    agent._agent = PageModel(probe if kind == "llm" else None)
    task = asyncio.create_task(agent.review_section_pages(**pages_context(5)))
    await asyncio.wait_for(probe.ready.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert probe.total == 2 and probe.active == 0 and slots._value == 2


def test_review_fingerprint_ignores_runtime_fields_and_tracks_all_review_inputs():
    context = pages_context(2)
    agent = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=default_script_review_rules(),
    )
    page = context.pop("pages")[0]
    baseline = agent.review_input_fingerprint(page=page, **context)
    context["current_section"].update(status="failed", locked_at="ignored")
    context["section_scenes"][0]["updated_at"] = "ignored"
    page.update(revision_note="ignored", updated_at="ignored")
    assert agent.review_input_fingerprint(page=page, **context) == baseline
    for change in ("script", "bindings", "conditions", "scene", "plan", "outline", "prompt"):
        changed, changed_page = deepcopy(context), deepcopy(page)
        original_prompt = agent.prompt
        if change == "script":
            changed_page["dialogue"] = "新的合成对白"
        elif change == "bindings":
            changed_page["character_keys"] = []
        elif change == "conditions":
            changed_page["scene_conditions"]["weather"] = "合成雨天"
        elif change == "scene":
            changed["section_scenes"][0]["environment_details"] = "合成灰墙"
        elif change == "plan":
            changed["current_section"]["page_plan"][0]["beat"] = "合成新落点"
        elif change == "outline":
            changed["outline"] = "新的合成大纲"
        else:
            agent.prompt += "\n合成审查指令"
        assert agent.review_input_fingerprint(page=changed_page, **changed) != baseline
        agent.prompt = original_prompt


@pytest.mark.asyncio
async def test_generation_slot_is_released_while_section_review_is_blocked(db_session, monkeypatch):
    entered = asyncio.Event()
    next_draft = asyncio.Event()
    release = asyncio.Event()

    async def generate(**kwargs):
        if kwargs["current_section"]["section_no"] == 2:
            next_draft.set()

    async def review(**kwargs):
        entered.set()
        await release.wait()
        return True

    repository, service, task_obj, _sections, _pages, context = _seed_locked_task(
        db_session, sizes=[1, 1], limit=1
    )
    _patch_generation_agents(monkeypatch, context, generate=generate, review=review)
    _task, job = service.submit_continue_script_task(task_id=task_obj.id)

    run_task = asyncio.create_task(run_script_generation_job(db_session, job.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(next_draft.wait(), 5)
        assert not run_task.done()
        release.set()
        final_job, _events = await asyncio.wait_for(run_task, 5)
        assert final_job.status == JobStatus.SUCCEEDED
        assert all(
            sec.status == ScriptSectionStatus.COMPLETED
            for sec in repository.list_script_sections(task_obj.id)
        )
    finally:
        release.set()
        await finish_or_cancel(run_task)


@pytest.mark.asyncio
async def test_generation_and_review_limits_are_independent_and_frozen(db_session, monkeypatch):
    generation, supervision = Probe(2), Probe(2)

    async def generate(**kwargs):
        await generation.call()

    async def review(**kwargs):
        await supervision.call()
        return True

    repository, service, task_obj, _sections, _pages, context = _seed_locked_task(
        db_session, sizes=[1] * 4, limit=2
    )
    _patch_generation_agents(monkeypatch, context, generate=generate, review=review)
    _task, job = service.submit_continue_script_task(task_id=task_obj.id)

    run_task = asyncio.create_task(run_script_generation_job(db_session, job.id))
    try:
        await asyncio.wait_for(generation.ready.wait(), 5)
        # 运行期间修改全局并发配置不应影响本次已冻结快照。
        repository.update_app_settings(script_section_max_concurrency=1)
        generation.release.set()
        await asyncio.wait_for(supervision.ready.wait(), 5)
        assert generation.peak == supervision.peak == 2
        supervision.release.set()
        final_job, _events = await asyncio.wait_for(run_task, 5)
        assert final_job.status == JobStatus.SUCCEEDED
        assert generation.active == supervision.active == 0
    finally:
        generation.release.set()
        supervision.release.set()
        await finish_or_cancel(run_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("change_context", [False, True])
async def test_revisions_reuse_unchanged_passed_pages_and_recheck_changed_inputs(change_context):
    reviewed = Counter()
    written = []
    recent = []
    context = pages_context(3)
    visual = {
        "scenes": deepcopy(context["section_scenes"]),
        "characters": deepcopy(context["section_characters"]),
        "page_plan": deepcopy(context["current_section"]["page_plan"]),
    }

    class Writer:
        async def generate_page(self, **kwargs):
            written.append(kwargs["target_page_no"])
            recent.append(
                (
                    kwargs["target_page_no"],
                    kwargs["is_revision"],
                    [page["page_no"] for page in kwargs["current_pages"]],
                )
            )
            if change_context and kwargs["is_revision"]:
                visual["scenes"][0]["environment_details"] += "；合成新布局"
            page = deepcopy(context["pages"][0])
            page["section_no"] = 1
            page["page_no"] = kwargs["target_page_no"]
            page["summary"] = "合成修订" if kwargs["is_revision"] else "合成初稿"
            return [page]

    supervisor = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=default_script_review_rules(),
    )

    async def llm(*, pages, readonly_pages, **review_context):
        assert len(pages) == 1 and not readonly_pages
        page = pages[0]
        reviewed[page["page_no"]] += 1
        passed = page["page_no"] != 2 or reviewed[2] > 1
        return {
            "reviews": [
                {
                    "page_no": page["page_no"],
                    "passed": passed,
                    "summary": "合成审查",
                    "revision_suggestions": [] if passed else ["修订本页"],
                }
            ]
        }

    supervisor._review_with_llm = llm

    work = SectionGenerationWork(
        section=SectionSnapshot(
            id=1,
            task_id=1,
            section_no=1,
            page_start=1,
            page_end=3,
            title="合成分段",
            description="合成剧情",
            status="generating",
        ),
        writer_visual_context=visual,
        review_visual_context=visual,
        previous_context={},
        target_page_nos=(1, 2, 3),
        writable_page_nos=(1, 2, 3),
        manual_page_nos=(),
        existing_pages_by_no={},
    )
    queue: asyncio.Queue[dict] = asyncio.Queue()
    await asyncio.wait_for(
        ScriptService.run_section_generation_work(
            worker_no=1,
            work=work,
            event_queue=queue,
            cancel_token=asyncio.Event(),
            outline="合成大纲",
            total_pages=3,
            outline_characters=[],
            user_requirement="",
            writer_agent=Writer(),
            supervisor_agent=supervisor,
            slots=ScriptConcurrency.create(1),
        ),
        5,
    )
    messages = []
    while not queue.empty():
        messages.append(queue.get_nowait())

    assert written == [1, 2, 3, 2]
    assert recent[-1] == (2, True, [1, 2])
    assert reviewed == Counter({1: 2, 2: 2, 3: 2} if change_context else {1: 1, 2: 2, 3: 1})
    completed = [msg for msg in messages if msg.get("type") == "section_review_passed"][-1]
    assert [review["page_no"] for review in completed["reviews"]] == [1, 2, 3]


@pytest.mark.asyncio
async def test_restored_input_reuses_earlier_pass_by_fingerprint():
    calls = Counter()
    revisions = Counter()
    context = pages_context(2)
    visual = {
        "scenes": deepcopy(context["section_scenes"]),
        "characters": deepcopy(context["section_characters"]),
        "page_plan": deepcopy(context["current_section"]["page_plan"]),
    }
    original_layout = visual["scenes"][0]["environment_details"]

    class Writer:
        async def generate_page(self, **kwargs):
            page = deepcopy(context["pages"][0])
            page["section_no"] = 1
            page["page_no"] = kwargs["target_page_no"]
            if kwargs["target_page_no"] == 1:
                # 第一页只因共享设定改变被退回，修订时保持本页原脚本。
                page["summary"] = "合成初稿"
            else:
                page["summary"] = "合成修订" if kwargs["is_revision"] else "合成初稿"
                if kwargs["is_revision"]:
                    revisions[2] += 1
                    visual["scenes"][0]["environment_details"] = (
                        "合成改变布局" if revisions[2] == 1 else original_layout
                    )
            return [page]

    supervisor = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=default_script_review_rules(),
    )

    async def llm(*, pages, readonly_pages, section_scenes, **kwargs):
        page = pages[0]
        number = page["page_no"]
        calls[number] += 1
        if section_scenes[0]["environment_details"] == "合成改变布局":
            passed = False
        else:
            passed = number == 1 or calls[number] >= 3
        return {
            "reviews": [
                {
                    "page_no": number,
                    "passed": passed,
                    "summary": "合成审查",
                    "revision_suggestions": [] if passed else ["修订本页"],
                }
            ]
        }

    supervisor._review_with_llm = llm

    work = SectionGenerationWork(
        section=SectionSnapshot(
            id=1,
            task_id=1,
            section_no=1,
            page_start=1,
            page_end=2,
            title="合成分段",
            description="合成剧情",
            status="generating",
        ),
        writer_visual_context=visual,
        review_visual_context=visual,
        previous_context={},
        target_page_nos=(1, 2),
        writable_page_nos=(1, 2),
        manual_page_nos=(),
        existing_pages_by_no={},
    )
    queue: asyncio.Queue[dict] = asyncio.Queue()
    await asyncio.wait_for(
        ScriptService.run_section_generation_work(
            worker_no=1,
            work=work,
            event_queue=queue,
            cancel_token=asyncio.Event(),
            outline="合成大纲",
            total_pages=2,
            outline_characters=[],
            user_requirement="",
            writer_agent=Writer(),
            supervisor_agent=supervisor,
            slots=ScriptConcurrency.create(1),
        ),
        5,
    )
    assert calls == {1: 2, 2: 3}


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["failure", "suspend"])
async def test_partial_pass_is_saved_before_exit_and_remaining_requests_are_closed(
    db_session, monkeypatch, exit_kind
):
    entered = asyncio.Event()
    stop = asyncio.Event()
    cancelled = asyncio.Event()

    async def review(*, page, **kwargs):
        if page["page_no"] == 1:
            return True
        entered.set()
        try:
            await stop.wait()
            raise AppError("script.review.response_invalid", status_code=502)
        finally:
            cancelled.set()

    repository, service, task_obj, _sections, _pages, context = _seed_locked_task(
        db_session, sizes=[2], limit=1
    )
    _patch_generation_agents(monkeypatch, context, review=review)
    _task, job = service.submit_continue_script_task(task_id=task_obj.id)
    cancel_token = asyncio.Event()

    run_task = asyncio.create_task(
        run_script_generation_job(db_session, job.id, cancel_token=cancel_token)
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        # 等待第 1 页的 PASSED 状态真正落库再触发失败或暂停。
        for _ in range(50):
            db_session.expire_all()
            current_pages = {p.page_no: p for p in repository.list_script_task_pages(task_obj.id)}
            if 1 in current_pages and current_pages[1].script_review_status == PageScriptReviewStatus.PASSED:
                break
            await asyncio.sleep(0.02)
        assert current_pages[1].script_review_status == PageScriptReviewStatus.PASSED

        if exit_kind == "failure":
            stop.set()
            final_job, _events = await asyncio.wait_for(run_task, 5)
            assert final_job.status == JobStatus.FAILED
            assert final_job.error_code == "script.review.response_invalid"
        else:
            cancel_token.set()
            final_job, _events = await asyncio.wait_for(run_task, 5)
            assert final_job.status == JobStatus.SUSPENDED

        db_session.expire_all()
        final_pages = {p.page_no: p for p in repository.list_script_task_pages(task_obj.id)}
        assert final_pages[1].script_review_status == PageScriptReviewStatus.PASSED
        assert final_pages[2].script_review_status == PageScriptReviewStatus.UNREVIEWED
        assert cancelled.is_set()
        assert all(
            page.script_review_status != PageScriptReviewStatus.REVIEWING
            for page in final_pages.values()
        )
    finally:
        stop.set()
        cancel_token.set()
        await finish_or_cancel(run_task)


@pytest.mark.asyncio
async def test_existing_script_review_runs_sections_concurrently_without_changing_task_status(
    db_session, monkeypatch
):
    repository, service, task_obj, _sections, _pages, _context = _seed_locked_task(
        db_session,
        sizes=[1, 1, 1],
        limit=2,
        status=ScriptGenerationTaskStatus.SUCCEEDED,
        seed_pages=True,
    )
    probe = Probe(2)
    shared_slots = []

    class Supervisor:
        async def review_section_pages(self, *, pages, on_page_review, **kwargs):
            await probe.call()
            review = {"page_no": pages[0]["page_no"], "passed": True, "summary": "合成通过"}
            await on_page_review(review)
            return {"reviews": [review]}

    def supervisor(**kwargs):
        shared_slots.append((kwargs["decision_slots"], kwargs["llm_slots"]))
        return Supervisor()

    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", supervisor)

    _task, job = service.submit_review_script_pages(task_id=task_obj.id)
    run_task = asyncio.create_task(run_script_review_job(db_session, job.id))
    try:
        await asyncio.wait_for(probe.ready.wait(), 5)
        assert probe.peak == 2
        probe.release.set()
        final_job, _events = await asyncio.wait_for(run_task, 5)
        assert final_job.status == JobStatus.SUCCEEDED
        db_session.expire_all()
        refreshed_pages = repository.list_script_task_pages(task_obj.id)
        refreshed_task = repository.get_script_task(task_obj.id)
        assert all(page.script_review_status == PageScriptReviewStatus.PASSED for page in refreshed_pages)
        assert refreshed_task is not None and refreshed_task.status == ScriptGenerationTaskStatus.SUCCEEDED
        assert all(
            decision is shared_slots[0][0] and llm is shared_slots[0][1]
            for decision, llm in shared_slots
        )
        assert [slot._value for slot in shared_slots[0]] == [50, 150]
    finally:
        probe.release.set()
        await finish_or_cancel(run_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["failure", "suspend"])
async def test_existing_review_keeps_completed_pages_and_closes_remaining_work(
    db_session, monkeypatch, exit_kind
):
    repository, service, task_obj, _sections, _pages, _context = _seed_locked_task(
        db_session,
        sizes=[1, 1],
        limit=2,
        status=ScriptGenerationTaskStatus.SUCCEEDED,
        seed_pages=True,
    )
    entered, cancelled, release = (asyncio.Event() for _ in range(3))

    class Supervisor:
        async def review_section_pages(self, *, pages, on_page_review, **kwargs):
            number = pages[0]["page_no"]
            if number == 2:
                entered.set()
                try:
                    await release.wait()
                    raise AppError("script.review.response_invalid", status_code=502)
                finally:
                    cancelled.set()
            review = {"page_no": number, "passed": True, "summary": "合成通过"}
            await on_page_review(review)
            return {"reviews": [review]}

    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())
    _task, job = service.submit_review_script_pages(task_id=task_obj.id)
    cancel_token = asyncio.Event()
    run_task = asyncio.create_task(
        run_script_review_job(db_session, job.id, cancel_token=cancel_token)
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(50):
            db_session.expire_all()
            by_no = {p.page_no: p for p in repository.list_script_task_pages(task_obj.id)}
            if by_no[1].script_review_status == PageScriptReviewStatus.PASSED:
                break
            await asyncio.sleep(0.02)
        assert by_no[1].script_review_status == PageScriptReviewStatus.PASSED

        if exit_kind == "failure":
            release.set()
            final_job, _events = await asyncio.wait_for(run_task, 5)
            assert final_job.status == JobStatus.FAILED
        else:
            cancel_token.set()
            final_job, _events = await asyncio.wait_for(run_task, 5)
            assert final_job.status == JobStatus.SUSPENDED

        assert cancelled.is_set()
        db_session.expire_all()
        final_pages = repository.list_script_task_pages(task_obj.id)
        refreshed_task = repository.get_script_task(task_obj.id)
        assert [page.script_review_status for page in final_pages] == [
            PageScriptReviewStatus.PASSED,
            PageScriptReviewStatus.UNREVIEWED,
        ]
        assert refreshed_task is not None and refreshed_task.status == ScriptGenerationTaskStatus.SUCCEEDED
    finally:
        release.set()
        cancel_token.set()
        await finish_or_cancel(run_task)


@pytest.mark.asyncio
async def test_supervision_stops_after_three_rounds_and_keeps_passed_pages(db_session, monkeypatch):
    calls, written = Counter(), []

    async def review(*, page, **kwargs):
        calls[page["page_no"]] += 1
        return page["page_no"] == 1

    async def generate(**kwargs):
        written.append(kwargs["target_page_no"])

    repository, service, task_obj, _sections, _pages, context = _seed_locked_task(
        db_session, sizes=[2], limit=1
    )
    _patch_generation_agents(monkeypatch, context, review=review, generate=generate)
    _task, job = service.submit_continue_script_task(task_id=task_obj.id)
    final_job, _events = await run_script_generation_job(db_session, job.id)

    db_session.expire_all()
    sections = repository.list_script_sections(task_obj.id)
    pages_by_no = {p.page_no: p for p in repository.list_script_task_pages(task_obj.id)}
    assert final_job.status == JobStatus.FAILED
    assert calls == {1: 1, 2: 3} and written == [1, 2, 2, 2]
    assert sections[0].status == ScriptSectionStatus.FAILED
    assert pages_by_no[1].script_review_status == PageScriptReviewStatus.PASSED
    assert pages_by_no[2].script_review_status == PageScriptReviewStatus.FAILED


@pytest.mark.asyncio
async def test_generation_queue_saves_full_range_and_bindings_in_real_repository(
    context_service, monkeypatch
):
    image_service, task, pages = context_service
    session = image_service.repository.session
    repository = ComicRepository(session)
    service = ScriptService(repository)
    sections = repository.list_script_sections(task.id)
    section = sections[0]
    task.section_plan = [
        {
            "section_no": section.section_no,
            "page_start": section.page_start,
            "page_end": section.page_end,
            "title": section.title,
            "description": section.description,
            "scenes": [
                {"scene_key": scene.scene_key, "name": scene.name, "environment_details": scene.environment_details}
                for scene in repository.list_script_scenes(task.id)
            ],
            "characters": [],
            "page_plan": [
                {"page_no": p.page_no, "scene_key": p.script_scene.scene_key, "beat": f"page {p.page_no}"}
                for p in pages
            ],
        }
    ]
    repository.update_script_task(task_id=task.id, status=ScriptGenerationTaskStatus.SUSPENDED)
    originals = {page.page_no: service._page_to_writer_payload(page) for page in pages}
    bindings = {
        page.page_no: (page.scene_id, [character.id for character in page.visual_characters])
        for page in pages
    }
    for page in pages:
        repository.update_page_script_review_status(
            page_id=page.id, status=PageScriptReviewStatus.UNREVIEWED
        )

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            return [deepcopy(originals[target_page_no])]

    def supervisor(**kwargs):
        kwargs = dict(kwargs)
        kwargs["jev_config"] = JevConfigInput()
        agent = ScriptSupervisorAgent(llm=object(), **kwargs)
        agent._agent = PageModel()
        return agent

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", supervisor)

    _task, job = service.submit_continue_script_task(task_id=task.id)
    final_job, events = await run_script_generation_job(session, job.id)
    assert final_job.status == JobStatus.SUCCEEDED
    saved = repository.list_script_task_pages(task.id)
    assert [page.page_no for page in saved] == [1, 2]
    assert all(page.script_review_status == PageScriptReviewStatus.PASSED for page in saved)
    assert all(
        (page.scene_id, [character.id for character in page.visual_characters]) == bindings[page.page_no]
        for page in saved
    )
    assert repository.is_script_section_completed(saved[0].section_id)
    complete = [
        event.data
        for event in events
        if event.type == "progress"
        and event.data.get("kind") == "section_pages"
        and event.data.get("reviews")
    ][-1]
    assert [page["page_no"] for page in complete["pages"]] == [1, 2]
    assert [review["page_no"] for review in complete["reviews"]] == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["batch", "continue", "review"])
async def test_job_cancel_token_stops_children_and_cleans_up_in_flight_pages(
    db_session, monkeypatch, mode
):
    """触发 cancel_token 时三条后台链路均立即取消子协程，保留已通过页并清理 reviewing 状态。"""

    entered, cancelled = asyncio.Event(), asyncio.Event()
    if mode == "review":
        repository, service, task_obj, _sections, _pages, _context = _seed_locked_task(
            db_session,
            sizes=[2],
            limit=1,
            status=ScriptGenerationTaskStatus.SUCCEEDED,
            seed_pages=True,
        )

        class Supervisor:
            async def review_section_pages(self, *, on_page_review, **kwargs):
                await on_page_review({"page_no": 1, "passed": True, "summary": "合成通过"})
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

        monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())
        _task, job = service.submit_review_script_pages(task_id=task_obj.id)
        cancel_token = asyncio.Event()
        runner = asyncio.create_task(
            run_script_review_job(db_session, job.id, cancel_token=cancel_token)
        )
    else:
        repository, service, seeded_task, _sections, _pages, context = _seed_locked_task(
            db_session, sizes=[2], limit=1
        )
        scene_def = deepcopy(context["section_scenes"][0])
        char_def = deepcopy(context["section_characters"][0])
        char_def.setdefault("section_role", "出场角色")

        class Planner:
            async def generate_section_plan(self, **kwargs):
                return [
                    {
                        "section_no": 1,
                        "page_start": 1,
                        "page_end": 2,
                        "title": "合成分段",
                        "description": "合成剧情",
                        "scenes": [deepcopy(scene_def)],
                        "characters": [deepcopy(char_def)],
                        "page_plan": [
                            {"page_no": 1, "scene_key": scene_def["scene_key"], "beat": "page 1"},
                            {"page_no": 2, "scene_key": scene_def["scene_key"], "beat": "page 2"},
                        ],
                    }
                ]

        async def review(*, page, **kwargs):
            if page["page_no"] == 1:
                return True
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr("backend.services.script_service.ScriptPlanningAgent", lambda **kwargs: Planner())
        _patch_generation_agents(monkeypatch, context, review=review)
        if mode == "batch":
            task_obj, job = service.submit_batch_script_task(
                project_id=seeded_task.project_id,
                total_pages=2,
                outline_version_id=seeded_task.outline_version_id,
            )
        else:
            task_obj, job = service.submit_continue_script_task(task_id=seeded_task.id)
        cancel_token = asyncio.Event()
        runner = asyncio.create_task(
            run_script_generation_job(db_session, job.id, cancel_token=cancel_token)
        )

    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(50):
            db_session.expire_all()
            pages_by_no = {p.page_no: p for p in repository.list_script_task_pages(task_obj.id)}
            if 1 in pages_by_no and pages_by_no[1].script_review_status == PageScriptReviewStatus.PASSED:
                break
            await asyncio.sleep(0.02)
        cancel_token.set()
        final_job, _events = await asyncio.wait_for(runner, 5)
    finally:
        cancel_token.set()
        await finish_or_cancel(runner)

    db_session.expire_all()
    refreshed_pages = {p.page_no: p for p in repository.list_script_task_pages(task_obj.id)}
    refreshed_task = repository.get_script_task(task_obj.id)
    assert cancelled.is_set()
    assert final_job.status == JobStatus.SUSPENDED
    assert refreshed_pages[1].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed_pages[2].script_review_status == PageScriptReviewStatus.UNREVIEWED
    assert refreshed_task is not None
    if mode == "review":
        assert refreshed_task.status == ScriptGenerationTaskStatus.SUCCEEDED
    else:
        assert refreshed_task.status == ScriptGenerationTaskStatus.SUSPENDED
