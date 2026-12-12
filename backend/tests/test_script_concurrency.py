"""并发调度与增量复审的确定性离线回归，不使用真实 Provider 或个人数据库。"""

import asyncio
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from backend.agents.script_supervisor_agent import (
    JEV_REVIEW_CONCURRENCY, LLM_REVIEW_CONCURRENCY, ScriptSupervisorAgent,
)
from backend.decision_clients.models import JevConfigInput
from backend.i18n.errors import AppError
from backend.models.comic import ScriptSection
from backend.models.enums import PageScriptReviewStatus, ScriptGenerationMode, ScriptGenerationTaskStatus, ScriptSectionStatus
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_service import ScriptService, SectionGenerationError
from backend.services.task_runtime import running_task_registry
from backend.services.visual_settings_service import VisualSettingsDraftSummary
from backend.tests.script_review_mock import assessment_page
from backend.tests.test_jev_supervisor import Decision, ENABLED, pages_context
from backend.tests.test_script_review_service import ReviewRepository, _page, _service
from backend.tests.test_page_visual_context import context_service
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
        ScriptSupervisorAgent(llm=object(), rules_snapshot=default_script_review_rules(),
                              jev_config=ENABLED if kind == "jev" else JevConfigInput(),
                              decision_client=SlowDecision(),
                              **({"decision_slots": slots} if kind == "jev" else {"llm_slots": slots}))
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
    monkeypatch.setattr("backend.agents.script_supervisor_agent.create_structured_agent",
                        lambda **kwargs: created.append(kwargs) or model)
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED,
                                  rules_snapshot=default_script_review_rules(),
                                  decision_client=MixedDecision(probabilities={1: 0.1, 2: 0.1}))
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

    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED if kind == "jev" else JevConfigInput(),
                                  decision_client=SlowDecision(), rules_snapshot=default_script_review_rules(),
                                  **({"decision_slots": slots} if kind == "jev" else {"llm_slots": slots}))
    agent._agent = PageModel(probe if kind == "llm" else None)
    task = asyncio.create_task(agent.review_section_pages(**pages_context(5)))
    await asyncio.wait_for(probe.ready.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert probe.total == 2 and probe.active == 0 and slots._value == 2


def test_review_fingerprint_ignores_runtime_fields_and_tracks_all_review_inputs():
    context = pages_context(2)
    agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(),
                                  rules_snapshot=default_script_review_rules())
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


class GenerationRepository:
    """模拟数据库状态，实际调度、队列和页面状态转换均使用生产 Service。"""

    def __init__(self, sizes, limit):
        self.settings = SimpleNamespace(script_section_max_concurrency=limit)
        self.task = SimpleNamespace(id=1, project_id=1, outline_version_id=2, total_pages=sum(sizes),
                                    status=ScriptGenerationTaskStatus.RUNNING)
        self.sections = []
        start = 1
        for number, size in enumerate(sizes, 1):
            self.sections.append(ScriptSection(
                id=number, task_id=1, section_no=number, page_start=start, page_end=start + size - 1,
                title="合成分段", description="合成剧情", status=ScriptSectionStatus.GENERATING,
            ))
            start += size
        self.pages = {}

    def get_app_settings(self):
        return self.settings

    def get_script_task_status(self, _task_id):
        return self.task.status

    def list_script_sections(self, _task_id):
        return self.sections

    def list_script_task_pages(self, _task_id):
        return sorted(self.pages.values(), key=lambda page: page.page_no)

    def list_script_section_passed_page_nos(self, section_id):
        return {page.page_no for page in self.pages.values()
                if page.section_id == section_id and page.script_review_status == PageScriptReviewStatus.PASSED}

    def list_script_section_unpassed_page_nos(self, section_id):
        section = self.sections[section_id - 1]
        passed = self.list_script_section_passed_page_nos(section_id)
        return [number for number in range(section.page_start, section.page_end + 1) if number not in passed]

    def is_script_section_completed(self, section_id):
        return not self.list_script_section_unpassed_page_nos(section_id)

    def update_script_section_status(self, *, section_id, status, error_message=None):
        section = self.sections[section_id - 1]
        section.status, section.error_message = status, error_message
        return section

    def reset_script_section_for_generation(self, section_id):
        return self.update_script_section_status(section_id=section_id, status=ScriptSectionStatus.GENERATING)

    def get_script_section_page(self, *, section_id, page_no):
        return self.pages.get((section_id, page_no))

    def get_script_section_by_no(self, *, task_id, section_no):
        return self.sections[section_no - 1]

    def update_page_script_review_status(self, *, page_id, status, error_message=None):
        page = next(page for page in self.pages.values() if page.id == page_id)
        page.script_review_status, page.script_review_error = status, error_message
        return page

    def mark_section_pages_review_failed(self, *, section_id, page_nos, error_message, **kwargs):
        pages = []
        for number in page_nos:
            key = (section_id, number)
            if key not in self.pages:
                self.pages[key] = SimpleNamespace(id=number, page_no=number, section_id=section_id, summary="")
            page = self.pages[key]
            page.script_review_status, page.script_review_error = PageScriptReviewStatus.FAILED, error_message
            pages.append(page)
        return pages


def generation_service(monkeypatch, sizes, limit, *, generate=None, review=None):
    repository = GenerationRepository(sizes, limit)
    service = ScriptService(repository)
    context = pages_context(sum(sizes))
    visual = {"scenes": context["section_scenes"], "characters": context["section_characters"],
              "page_plan": context["current_section"]["page_plan"]}
    service._section_visual_context = lambda **kwargs: visual
    service._build_previous_sections_context = lambda **kwargs: {}
    service._visual_settings_for_section = lambda **kwargs: {}
    service._section_to_payload = lambda section: {
        "id": section.id, "section_no": section.section_no, "page_start": section.page_start,
        "page_end": section.page_end, "title": section.title, "description": section.description,
        "status": section.status.value,
    }
    service._page_to_payload = lambda page: {
        "id": page.id, "page_no": page.page_no, "section_id": page.section_id,
        "script_review_status": page.script_review_status.value,
    }

    def save(*, section, pages, script_review_status, **kwargs):
        saved = []
        for payload in pages:
            key = (section.id, payload["page_no"])
            page = repository.pages.setdefault(key, SimpleNamespace(
                id=payload["page_no"], section_id=section.id, page_no=payload["page_no"]))
            page.summary = payload["summary"]
            page.script_review_status = script_review_status
            saved.append(page)
        return saved

    service._save_section_pages = save

    async def generate_payload(**kwargs):
        if generate is not None:
            await generate(**kwargs)
        page = deepcopy(context["pages"][0])
        page["page_no"] = kwargs["page_no"]
        page["summary"] = "合成修订" if kwargs["is_revision"] else "合成初稿"
        return False, page, []

    service._generate_page_payload = generate_payload
    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: object())

    def supervisor(**kwargs):
        agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(), **kwargs)

        async def llm(*, pages, readonly_pages, **review_context):
            assert len(pages) == 1 and not readonly_pages
            page = pages[0]
            passed = await review(page=page, **review_context) if review is not None else True
            return {"reviews": [{
                "page_no": page["page_no"], "passed": passed, "summary": "合成审查",
                "revision_suggestions": [] if passed else ["修订本页"],
            }]}

        agent._review_with_llm = llm
        return agent

    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", supervisor)
    return service, repository, visual, context


async def consume(service, repository, events=None):
    events = events if events is not None else []
    async for event in service._stream_concurrent_sections(
        task=repository.task, outline_version=SimpleNamespace(id=2, content="合成大纲"),
        persisted_sections=repository.sections, outline_characters=[],
        user_requirement="", rules_snapshot=default_script_review_rules(),
    ):
        events.append(event)
    return events


@pytest.mark.asyncio
async def test_generation_slot_is_released_while_section_review_is_blocked(monkeypatch):
    entered = asyncio.Event()
    next_draft = asyncio.Event()
    release = asyncio.Event()

    async def generate(**kwargs):
        if kwargs["section"].section_no == 2:
            next_draft.set()

    async def review(**kwargs):
        entered.set()
        await release.wait()
        return True

    service, repository, _visual, _context = generation_service(monkeypatch, [1, 1], 1,
                                                               generate=generate, review=review)
    task = asyncio.create_task(consume(service, repository))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(next_draft.wait(), 5)
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, 5)
        assert all(section.status == ScriptSectionStatus.COMPLETED for section in repository.sections)
    finally:
        release.set()
        await finish_or_cancel(task)


@pytest.mark.asyncio
async def test_generation_and_review_limits_are_independent_and_frozen(monkeypatch):
    generation, supervision = Probe(2), Probe(2)

    async def generate(**kwargs):
        await generation.call()

    async def review(**kwargs):
        await supervision.call()
        return True

    service, repository, _visual, _context = generation_service(monkeypatch, [1] * 4, 2,
                                                               generate=generate, review=review)
    task = asyncio.create_task(consume(service, repository))
    try:
        await asyncio.wait_for(generation.ready.wait(), 5)
        repository.settings.script_section_max_concurrency = 1
        generation.release.set()
        await asyncio.wait_for(supervision.ready.wait(), 5)
        assert generation.peak == supervision.peak == 2
        supervision.release.set()
        await asyncio.wait_for(task, 5)
        assert generation.active == supervision.active == 0
    finally:
        generation.release.set()
        supervision.release.set()
        await finish_or_cancel(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("change_context", [False, True])
async def test_revisions_reuse_unchanged_passed_pages_and_recheck_changed_inputs(monkeypatch, change_context):
    reviewed = Counter()
    written = []
    recent = []

    async def review(*, page, **kwargs):
        reviewed[page["page_no"]] += 1
        return page["page_no"] != 2 or reviewed[2] > 1

    async def generate(**kwargs):
        written.append(kwargs["page_no"])
        recent.append((kwargs["page_no"], kwargs["is_revision"],
                       [page["page_no"] for page in kwargs["current_pages"]]))
        if change_context and kwargs["is_revision"]:
            kwargs["visual_context"]["scenes"][0]["environment_details"] += "；合成新布局"

    service, repository, _visual, _context = generation_service(monkeypatch, [3], 1,
                                                               generate=generate, review=review)
    events = await asyncio.wait_for(consume(service, repository), 5)
    assert written == [1, 2, 3, 2]
    assert recent[-1] == (2, True, [1, 2])
    assert reviewed == Counter({1: 2, 2: 2, 3: 2} if change_context else {1: 1, 2: 2, 3: 1})
    assert all(page.script_review_status == PageScriptReviewStatus.PASSED for page in repository.pages.values())
    completed = [payload for name, payload in events if name == "section_pages" and payload["reviews"]][-1]
    assert [review["page_no"] for review in completed["reviews"]] == [1, 2, 3]


@pytest.mark.asyncio
async def test_restored_input_reuses_earlier_pass_by_fingerprint(monkeypatch):
    calls = Counter()

    async def review(*, page, section_scenes, **kwargs):
        number = page["page_no"]
        calls[number] += 1
        if section_scenes[0]["environment_details"] == "合成改变布局":
            return False
        return number == 1 or calls[number] >= 3

    service, repository, visual, _context = generation_service(monkeypatch, [2], 1, review=review)
    original_generate = service._generate_page_payload
    original_layout = visual["scenes"][0]["environment_details"]
    revisions = Counter()

    async def generate(**kwargs):
        result = await original_generate(**kwargs)
        # 第一页只因共享设定改变被退回，修订时保持本页原脚本。
        if kwargs["page_no"] == 1:
            result[1]["summary"] = "合成初稿"
        elif kwargs["is_revision"]:
            revisions[2] += 1
            visual["scenes"][0]["environment_details"] = (
                "合成改变布局" if revisions[2] == 1 else original_layout
            )
        return result

    service._generate_page_payload = generate
    await consume(service, repository)
    assert calls == {1: 2, 2: 3}
    assert all(page.script_review_status == PageScriptReviewStatus.PASSED for page in repository.pages.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["failure", "suspend", "disconnect"])
async def test_partial_pass_is_saved_before_exit_and_remaining_requests_are_closed(monkeypatch, exit_kind):
    entered = asyncio.Event()
    stop = asyncio.Event()
    cancelled = asyncio.Event()
    passed = asyncio.Event()

    async def review(*, page, **kwargs):
        if page["page_no"] == 1:
            return True
        entered.set()
        try:
            await stop.wait()
            raise AppError("script.review.response_invalid", status_code=502)
        finally:
            cancelled.set()

    service, repository, _visual, _context = generation_service(monkeypatch, [2], 1, review=review)
    events = []

    async def run():
        async for name, payload in service._stream_concurrent_sections(
            task=repository.task, outline_version=SimpleNamespace(id=2, content="合成大纲"),
            persisted_sections=repository.sections, outline_characters=[],
            user_requirement="", rules_snapshot=default_script_review_rules(),
        ):
            events.append((name, payload))
            if name == "page" and payload["page_no"] == 1 and payload["page"]["script_review_status"] == "passed":
                passed.set()

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(passed.wait(), 5)
        if exit_kind == "failure":
            stop.set()
            with pytest.raises(AppError):
                await asyncio.wait_for(task, 5)
            assert repository.pages[(1, 2)].script_review_status == PageScriptReviewStatus.UNREVIEWED
        elif exit_kind == "suspend":
            repository.task.status = ScriptGenerationTaskStatus.SUSPENDED
            await asyncio.wait_for(task, 5)
            assert any(name == "suspended" for name, _payload in events)
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert repository.pages[(1, 1)].script_review_status == PageScriptReviewStatus.PASSED
        assert cancelled.is_set()
        assert all(page.script_review_status != PageScriptReviewStatus.REVIEWING for page in repository.pages.values())
    finally:
        await finish_or_cancel(task)


@pytest.mark.asyncio
async def test_existing_script_review_runs_sections_concurrently_without_changing_task_status(monkeypatch):
    sections = [SimpleNamespace(id=number, section_no=number, task_id=3) for number in range(1, 4)]
    pages = [_page(number, number, section, PageScriptReviewStatus.UNREVIEWED)
             for number, section in enumerate(sections, 1)]
    repository = ReviewRepository(pages)
    repository.get_app_settings = lambda: SimpleNamespace(script_section_max_concurrency=2)
    service = _service(repository)
    probe = Probe(2)
    saved = asyncio.Event()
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

    async def run():
        async for name, payload in service.stream_review_script_pages(task_id=3):
            if name == "page" and payload["page"]["script_review_status"] == "passed":
                saved.set()

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(probe.ready.wait(), 5)
        assert probe.peak == 2
        probe.release.set()
        await asyncio.wait_for(saved.wait(), 5)
        await asyncio.wait_for(task, 5)
        assert all(page.script_review_status == PageScriptReviewStatus.PASSED for page in pages)
        assert repository.task.status == ScriptGenerationTaskStatus.SUCCEEDED
        assert all(decision is shared_slots[0][0] and llm is shared_slots[0][1] for decision, llm in shared_slots)
        assert [slot._value for slot in shared_slots[0]] == [50, 150]
    finally:
        probe.release.set()
        await finish_or_cancel(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["failure", "disconnect"])
async def test_existing_review_keeps_completed_pages_and_closes_remaining_work(monkeypatch, exit_kind):
    sections = [SimpleNamespace(id=number, section_no=number, task_id=3) for number in (1, 2)]
    pages = [_page(number, number, section, PageScriptReviewStatus.UNREVIEWED)
             for number, section in enumerate(sections, 1)]
    repository = ReviewRepository(pages)
    service = _service(repository)
    passed, entered, cancelled, release = (asyncio.Event() for _ in range(4))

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
    stream = service.stream_review_script_pages(task_id=3)
    try:
        async for name, payload in stream:
            if name == "page" and payload["page"]["script_review_status"] == "passed":
                passed.set()
                break
        await asyncio.wait_for(entered.wait(), 5)
        if exit_kind == "failure":
            release.set()
            with pytest.raises(AppError):
                async for _event in stream:
                    pass
        else:
            await stream.aclose()
        assert passed.is_set() and cancelled.is_set()
        assert [page.script_review_status for page in pages] == [PageScriptReviewStatus.PASSED, PageScriptReviewStatus.UNREVIEWED]
        assert repository.task.status == ScriptGenerationTaskStatus.SUCCEEDED
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_supervision_stops_after_three_rounds_and_keeps_passed_pages(monkeypatch):
    calls, written = Counter(), []

    async def review(*, page, **kwargs):
        calls[page["page_no"]] += 1
        return page["page_no"] == 1

    async def generate(**kwargs):
        written.append(kwargs["page_no"])

    service, repository, _visual, _context = generation_service(monkeypatch, [2], 1, review=review, generate=generate)
    with pytest.raises(SectionGenerationError):
        await consume(service, repository)
    assert calls == {1: 1, 2: 3} and written == [1, 2, 2, 2]
    assert repository.sections[0].status == ScriptSectionStatus.FAILED
    assert repository.pages[(1, 1)].script_review_status == PageScriptReviewStatus.PASSED
    assert repository.pages[(1, 2)].script_review_status == PageScriptReviewStatus.FAILED


@pytest.mark.asyncio
async def test_generation_queue_saves_full_range_and_bindings_in_real_repository(context_service, monkeypatch):
    image_service, task, pages = context_service
    repository = ComicRepository(image_service.repository.session)
    service = ScriptService(repository)
    repository.update_script_task(task_id=task.id, status=ScriptGenerationTaskStatus.RUNNING)
    originals = {page.page_no: service._page_to_writer_payload(page) for page in pages}
    bindings = {page.page_no: (page.scene_id, [character.id for character in page.visual_characters]) for page in pages}
    for page in pages:
        repository.update_page_script_review_status(page_id=page.id, status=PageScriptReviewStatus.UNREVIEWED)

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            return [deepcopy(originals[target_page_no])]

    def supervisor(**kwargs):
        agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(), **kwargs)
        agent._agent = PageModel()
        return agent

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", supervisor)
    events = [event async for event in service._stream_concurrent_sections(
        task=task, outline_version=task.outline_version, persisted_sections=repository.list_script_sections(task.id),
        outline_characters=service._outline_characters_context(task.outline_version_id), user_requirement="",
        rules_snapshot=default_script_review_rules(), max_concurrency=2,
    )]
    saved = repository.list_script_task_pages(task.id)
    assert [page.page_no for page in saved] == [1, 2]
    assert all(page.script_review_status == PageScriptReviewStatus.PASSED for page in saved)
    assert all((page.scene_id, [character.id for character in page.visual_characters]) == bindings[page.page_no] for page in saved)
    assert repository.is_script_section_completed(saved[0].section_id)
    complete = [payload for name, payload in events if name == "section_pages" and payload["reviews"]][-1]
    assert [page["page_no"] for page in complete["pages"]] == [1, 2]
    assert [review["page_no"] for review in complete["reviews"]] == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["batch", "continue", "review"])
async def test_http_disconnect_waits_for_children_before_closing_session(monkeypatch, mode):
    """通过真实 SSE 响应触发 AnyIO 取消，验证三条 HTTP 入口都同步关闭业务流。"""
    from backend.api import scripts as api
    from fastapi import Request

    entered, cancelled, saved = (asyncio.Event() for _ in range(3))
    if mode == "review":
        section = SimpleNamespace(id=1, section_no=1, task_id=3)
        pages = [_page(number, number, section, PageScriptReviewStatus.UNREVIEWED) for number in (1, 2)]
        repository = ReviewRepository(pages)
        service = _service(repository)

        class Supervisor:
            async def review_section_pages(self, *, on_page_review, **kwargs):
                await on_page_review({"page_no": 1, "passed": True, "summary": "合成通过"})
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

        monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())
    else:
        async def review(*, page, **kwargs):
            if page["page_no"] == 1:
                return True
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        service, repository, _visual, _context = generation_service(monkeypatch, [2], 1, review=review)
        repository.task.mode = ScriptGenerationMode.BATCH
        repository.task.user_requirement = ""
        outline = SimpleNamespace(id=2, content="合成大纲")
        service._resolve_outline_version = lambda **kwargs: outline
        service.get_script_task = lambda _task_id: repository.task
        service._outline_characters_context = lambda _outline_id: []
        service._ensure_task_visual_settings_drafts = lambda _task_id: VisualSettingsDraftSummary()
        repository.create_script_task = lambda **kwargs: repository.task
        repository.get_outline_version = lambda _outline_id: outline

        def update_task(**kwargs):
            repository.task.status = kwargs["status"]
            return repository.task

        repository.update_script_task = update_task
        if mode == "continue":
            repository.task.status = ScriptGenerationTaskStatus.SUSPENDED

    closed = []

    @contextmanager
    def session():
        try:
            yield object()
        finally:
            assert cancelled.is_set()
            assert all(page.script_review_status != PageScriptReviewStatus.REVIEWING
                       for page in repository.list_script_task_pages(repository.task.id))
            closed.append(True)

    monkeypatch.setattr(api, "ComicRepository", lambda _session: repository)
    monkeypatch.setattr(api, "ScriptService", lambda _repository: service)
    scope = {"type": "http", "method": "POST", "path": "/", "headers": [], "asgi": {"version": "3.0"}}
    request = Request(scope)
    if mode == "batch":
        response = api.stream_batch_script_generation(
            api.GenerateBatchScriptRequest(project_id=1, total_pages=2), request, session_factory=session
        )
    elif mode == "continue":
        response = api.stream_continue_batch_script_generation(
            1, api.ContinueBatchScriptRequest(), request, session_factory=session
        )
    else:
        response = api.stream_review_script_pages(
            3, api.ReviewScriptPagesRequest(), request, session_factory=session
        )

    async def send(message):
        if b'"script_review_status": "passed"' in message.get("body", b""):
            saved.set()

    async def receive():
        await entered.wait()
        await saved.wait()
        return {"type": "http.disconnect"}

    await asyncio.wait_for(response(scope, receive, send), 5)
    assert closed == [True] and cancelled.is_set()
    assert repository.list_script_task_pages(repository.task.id)[0].script_review_status == PageScriptReviewStatus.PASSED
    if mode == "review":
        assert repository.task.status == ScriptGenerationTaskStatus.SUCCEEDED
    else:
        assert repository.task.id not in running_task_registry.snapshot_ids()[0]
