"""Jev 集成验收服务器：真实 API/SQLite/SSE，仅模拟模型，禁止外部请求。"""
import argparse
import asyncio
import json
from copy import deepcopy
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--artifacts", required=True)
parser.add_argument("--port", type=int, default=18125)
args = parser.parse_args()
ARTIFACTS = Path(args.artifacts).resolve()
ARTIFACTS.relative_to(ROOT / ".codex-artifacts")
ARTIFACTS.mkdir(parents=True, exist_ok=True)
database = ARTIFACTS / "test.sqlite3"
if database.exists():
    raise RuntimeError("Use a fresh artifacts directory")
os.environ["DATABASE_URL"] = "sqlite:///" + database.as_posix()

import uvicorn
from sqlalchemy import select
from backend.main import app
from backend.db.session import init_db, session_scope
from backend.models.comic import ComicPage, ComicProject, ComicScript, ConversationSession, OutlineVersion, ProjectCharacter
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.decision_clients.jev import JevClient
from backend.decision_clients.models import DecisionResponse
from backend.i18n.errors import AppError
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.api.serializers.scripts import page_to_response
import backend.services.script_plan_service as script_plan_module
import backend.services.script_writing_service as script_writing_module
from backend.tests.jev_semantic_cases import review_context
from backend.tests.script_review_mock import assessment_page

CONTROL = {"slow": False, "entered": False, "force_error": False, "multi_sections": False, "uncertain": False}
COUNTS = {"writer": 0, "llm": 0, "jev": 0, "cancelled": 0, "active": 0, "maximum": 0}
LLM_PAGES = []
RULE_INSTANCES = []
REQUESTS = []


class Planner:
    def __init__(self, **_kwargs):
        pass

    async def generate_section_plan(self, **kwargs):
        context = review_context()
        numbers = [kwargs["target_page_no"]] if kwargs.get("target_page_no") else list(range(1, kwargs["total_pages"] + 1))
        scene = {**context["section_scenes"][0], "reference_subject_key": None}
        catalog = kwargs.get("scene_catalog", [])
        if catalog:
            scene["reference_subject_key"] = catalog[0]["key"]
        character = deepcopy(context["section_characters"][0])
        character.pop("outline_character")
        character.update(section_role="找到钥匙", temporary_changes="无")
        plans = [{"section_no": 1, "page_start": min(numbers), "page_end": max(numbers),
                 "title": "找到钥匙", "description": "表现人物拿到铜钥匙的结果", "scenes": [scene],
                 "characters": [character], "page_plan": [
                     {"page_no": number, "scene_key": "study", "beat": "林澄已拿到铜钥匙"} for number in numbers]}]
        if CONTROL["multi_sections"] and len(numbers) >= 4:
            plans = [{**deepcopy(plans[0]), "section_no": index + 1, "page_start": chunk[0], "page_end": chunk[-1],
                "page_plan": [item for item in plans[0]["page_plan"] if item["page_no"] in chunk]}
                for index, chunk in enumerate([numbers[:2], numbers[2:]])]
        return plans


class Writer:
    def __init__(self, *, rules_snapshot, **_kwargs):
        self.rules_snapshot = rules_snapshot
        RULE_INSTANCES.append({"role": "writer", "snapshot": id(rules_snapshot), "enabled": [r.id for r in rules_snapshot.enabled]})

    async def generate_page(self, **kwargs):
        COUNTS["writer"] += 1
        page = deepcopy(review_context()["pages"][0])
        page.update(page_no=kwargs["target_page_no"], section_no=kwargs["current_section"]["section_no"])
        if page["page_no"] == 2 and not kwargs.get("is_revision") and not kwargs.get("feedback"):
            page["visual_description"] = "林澄先拿起钥匙，然后走出书房"
        return [page]


async def decision_evaluate(self, state, questions):
    COUNTS["jev"] += 1
    COUNTS["active"] += 1
    COUNTS["maximum"] = max(COUNTS["maximum"], COUNTS["active"])
    if "page" in state:
        REQUESTS.append({"rules": list(questions), "sources": state["selected_contexts"],
                         "context_keys": list(state["context"]), "page_no": state["page"]["page_no"]})
    try:
        return await _decision_evaluate(self, state, questions)
    finally:
        COUNTS["active"] -= 1


async def _decision_evaluate(self, state, questions):
    if self.config.model == "invalid-test-model":
        raise AppError("jev.authentication_failed", status_code=400)
    if "connection_test" in state:
        return DecisionResponse(model="jev-1.13.0", usage={"input_tokens": 1, "output_tokens": 1},
                                answers={"connected": {"type": "noul", "noul": 1.0}})
    if CONTROL["force_error"]:
        raise AppError("jev.timeout", status_code=504)
    if CONTROL["slow"]:
        CONTROL["entered"] = True
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            COUNTS["cancelled"] += 1
            raise
    probability = 0.97 if state["page"]["page_no"] == 2 else 0.99
    answers = {
        key: {"type": "choice", "choice": "pass", "probabilities": {"pass": probability, "blocked": 1 - probability, "uncertain": 0.0},
              "confidence": probability} for key in questions}
    for key, question in questions.items():
        criterion = question.criteria["pass"]["criterion"]
        if "对白必须为无" in criterion and state["page"]["dialogue"] != "无":
            answers[key].update(choice="blocked", probabilities={"pass": 0.01,"blocked": 0.99,"uncertain": 0.0},confidence=0.99)
    return DecisionResponse(model="jev-1.13.0", usage={"input_tokens": 42, "output_tokens": 8}, answers=answers)


def supervisor(**kwargs):
    agent = ScriptSupervisorAgent(llm=object(), **kwargs)
    RULE_INSTANCES.append({"role": "supervisor", "snapshot": id(agent.rules_snapshot),
                          "slots": id(agent._decision_slots), "enabled": [r.id for r in agent.rules_snapshot.enabled],
                          "contexts": {r.id: [s.value for s in r.jev_context_sources] for r in agent.rules_snapshot.enabled}})
    class LLM:
        async def ainvoke(self, payload, config=None):
            # 模拟模型输出，不替换证据校验、派生结论或生产/试审协议。
            COUNTS["llm"] += 1
            content = payload["messages"][0].content
            facts = json.loads(content[content.index("\n{") + 1:])
            pages = list(facts["pages"].values())
            LLM_PAGES.append([page["page_no"] for page in pages])
            reviews = []
            for page in pages:
                failed = [rule.id for rule in agent.rules_snapshot.enabled if
                    (rule.id == "single_moment" and "先" in page["visual_description"])
                    or ("对白必须为无" in rule.criterion and page["dialogue"] != "无")]
                field = "dialogue" if any("对白必须为无" in rule.criterion and rule.id in failed
                                        for rule in agent.rules_snapshot.enabled) else "visual_description"
                reviews.append(assessment_page(page, agent.rules_snapshot, blocked=failed,
                    uncertain=["consistent_state"] if CONTROL["uncertain"] else [], field=field))
            return {"structured_response": {"reviews": reviews}}
    agent._agent = LLM()
    return agent


JevClient.evaluate = decision_evaluate
script_plan_module.ScriptPlanningAgent = Planner
script_writing_module.PageScriptWriterAgent = Writer
script_writing_module.ScriptSupervisorAgent = supervisor
init_db()
with session_scope() as db:
    context = review_context()
    project = ComicProject(title="Jev 合成验收")
    db.add(project)
    db.flush()
    conversation = ConversationSession(project_id=project.id, thread_id="jev-e2e-synthetic")
    db.add(conversation)
    db.flush()
    outline = OutlineVersion(project_id=project.id, session_id=conversation.id, version_no=1,
                             content=context["outline"], confirmed_at=utc_now())
    db.add(outline)
    db.flush()
    db.add(ProjectCharacter(project_id=project.id, **context["outline_characters"][0]))
    db.commit()
    PROJECT_ID, OUTLINE_ID = project.id, outline.id


@app.get("/__e2e/state")
def state():
    with session_scope() as db:
        repository = ComicRepository(db)
        scripts = list(
            db.scalars(
                select(ComicScript)
                .where(ComicScript.project_id == PROJECT_ID)
                .order_by(ComicScript.id)
            )
        )
        return {"project_id": PROJECT_ID, "outline_id": OUTLINE_ID, "counts": COUNTS,
                "llm_pages": LLM_PAGES, "control": CONTROL,
                "rule_instances": RULE_INSTANCES,
                "requests": REQUESTS,
                "scripts": [{"id": script.id, "plan_status": script.plan_status.value} for script in scripts],
                "tasks": [{"id": script.id, "plan_status": script.plan_status.value} for script in scripts],
                "pages": [page_to_response(page).model_dump(mode="json") for script in scripts for page in repository.list_script_pages(script.id)]}


@app.post("/__e2e/control")
def control(body: dict):
    CONTROL.update({key: value for key, value in body.items() if key in CONTROL})
    if "corrupt_page_id" in body and body["corrupt_page_id"]:
        with session_scope() as db:
            page = db.get(ComicPage, int(body["corrupt_page_id"]))
            if page is not None:
                page.composition = ""
                db.commit()
    return {"ok": True}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=args.port, lifespan="on", log_level="warning")
