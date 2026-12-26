"""Exercise the real plan, dispatch, audit and progress paths with local doubles."""

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dbgpt_app.openapi.api_v1.tools import ask_data
from dbgpt_app.scene.ask_data.agents import AskDataOrchestrator, SceneQueryAgentError
from dbgpt_app.scene.ask_data.api import scenes
from dbgpt_app.scene.ask_data.models import RunStatus
from dbgpt_app.scene.ask_data.planning.sql import route_sql_plan
from dbgpt_app.scene.ask_data.planning.validator import PlanValidator
from dbgpt_app.scene.ask_data.query.executor import QueryTimeoutError
from dbgpt_app.scene.ask_data.query.query_spec import SceneResult
from dbgpt_app.scene.ask_data.run_service import RunExecutionService
from dbgpt_app.scene.ask_data.security import AskDataPrincipal
from dbgpt_app.scene.ask_data.snapshot import InMemorySnapshotService
from dbgpt_app.scene.ask_data.snapshot.registry import SceneAgentRegistry
from dbgpt_app.scene.ask_data.testsupport import build_test_snapshot


class SQLAgent:
    def __init__(self, failures):
        self.failures = failures
        self.generated = []
        self.active = self.peak = 0

    async def select_scenes(self, snapshots, question, *, max_scenes):
        return [snapshot.scene_id for snapshot in snapshots[:max_scenes]]

    async def build_sql(self, snapshot, question, *, dialect):
        self.generated.append(snapshot.scene_id)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0)
            if snapshot.scene_id in self.failures:
                raise SceneQueryAgentError("SCENE_SQL_INVALID", "SQL generation failed")
            return "SELECT amount FROM dbo.vw_contracts"
        finally:
            self.active -= 1


class Queries:
    def __init__(self):
        self.executed = []

    def execute_sql(self, *, task_id, snapshot, **kwargs):
        self.executed.append(snapshot.scene_id)
        return SceneResult(
            task_id=task_id,
            scene_id=snapshot.scene_id,
            scene_revision=snapshot.revision_id,
            snapshot_id=snapshot.snapshot_id,
            status="succeeded",
            query_spec_hash="q",
            compiler_version="1",
            sql_hash="hash",
        )

    def execute(self, **kwargs):
        pytest.fail("Failed SQL generation must never dispatch a default QuerySpec")


@pytest.fixture
def workflow(monkeypatch):
    snapshots = InMemorySnapshotService()
    for scene_id in ("awards", "books", "papers", "projects", "services", "units"):
        snapshot = build_test_snapshot(scene_id, "1")
        snapshots.save_ready(snapshot)
        snapshots.activate(snapshot.snapshot_id)
    principal = AskDataPrincipal(user_id="user", roles=frozenset({"admin"}))
    agent = SQLAgent({"books"})
    queries = Queries()
    runs = RunExecutionService(
        AskDataOrchestrator(
            PlanValidator(SceneAgentRegistry(snapshots)), queries, max_parallel_tasks=2
        )
    )
    monkeypatch.setattr(scenes, "_snapshot_service", snapshots)
    monkeypatch.setattr(scenes, "_run_service", runs)
    monkeypatch.setattr(scenes, "_default_engine_resolver", lambda _: object())
    monkeypatch.setattr(scenes, "_default_scene_query_agent", lambda: agent)
    monkeypatch.setattr(
        ask_data, "_active_ontology_analysis_context", lambda *a, **kw: ""
    )
    return principal, agent, queries, runs


@pytest.mark.asyncio
async def test_chat_partial_result_preserves_progress_and_audit(workflow):
    principal, agent, queries, runs = workflow
    stages = []

    async def stream(event_type, event):
        if event_type == "ask_data.stage":
            stages.append(event)

    tool, _ = ask_data.make_ask_data_tools({}, stream, principal, agent)
    output = await tool("科研全景")
    evidence = json.loads(json.loads(output)["chunks"][0]["content"])
    assert agent.peak == 2
    assert len(agent.generated) == 6
    assert len(queries.executed) == 5 and "books" not in queries.executed
    assert evidence["status"] == "partial_succeeded"
    assert len(evidence["scenes"]) == 5
    assert evidence["errors"] == [
        {
            "task_id": "route_books",
            "scene_id": "books",
            "code": "SCENE_SQL_INVALID",
            "message": "SQL generation failed",
        }
    ]
    failed = [event for event in stages if event["scene_id"] == "books"]
    assert [(e["stage"], e["status"]) for e in failed] == [
        ("sql_gen", "running"),
        ("sql_gen", "failed"),
    ]
    assert failed[0]["node_id"] == failed[1]["node_id"]
    assert failed[1]["error"] == evidence["errors"][0]
    assert isinstance(failed[1]["duration_ms"], int)
    combined = [e for e in stages if e["stage"] == "combine"][-1]
    assert combined["result"] == {
        "mode": "separate",
        "task_count": 6,
        "result_count": 5,
        "error_count": 1,
    }
    query_id = evidence["query_id"]
    query = runs.repository.get_query(query_id)
    assert len(query.plan_json["tasks"]) == len(query.snapshot_ids) == 6
    audit = {r.scene_id: r for r in runs.repository.agents_for_query(query_id)}
    assert len(audit) == 6
    assert audit["books"].status == RunStatus.FAILED
    assert audit["books"].error_code == "SCENE_SQL_INVALID"
    assert all(audit[s].status == RunStatus.SUCCEEDED for s in queries.executed)


def test_http_replays_partial_run_before_generating_sql(workflow, monkeypatch):
    principal, agent, queries, runs = workflow
    app = FastAPI()
    app.include_router(scenes.router)
    app.dependency_overrides[scenes.get_principal] = lambda: principal
    app.dependency_overrides[scenes.get_run_service] = lambda: runs
    monkeypatch.setattr(scenes, "_audit", lambda **kwargs: None)
    with TestClient(app) as client:
        for _ in range(2):
            response = client.post(
                "/api/v1/ask-data/query",
                headers={"Idempotency-Key": "repeat"},
                json={"question": "科研全景", "max_agents": 6},
            )
            assert response.status_code == 200
            assert response.json()["status"] == "partial_succeeded"
            assert response.json()["errors"][0]["scene_id"] == "books"
    assert len(agent.generated) == 6
    assert len(queries.executed) == 5
    assert len(runs.repository.list_queries()) == 1


@pytest.mark.asyncio
async def test_all_failed_keeps_original_plan_and_skips_database(workflow):
    principal, agent, queries, runs = workflow
    plan = await route_sql_plan(
        "科研",
        snapshots=scenes.visible_active_snapshots(principal),
        scene_query_agent=agent,
        max_scenes=2,
    )
    agent.failures = {task.scene_id for task in plan.tasks}
    run, result = await runs.execute(
        question="科研",
        plan=plan,
        user_id="user",
        request_id="r",
        sql_agent=agent,
        engine_resolver=lambda _: pytest.fail("Database must not be contacted"),
    )
    assert run.status == RunStatus.FAILED
    assert [e["task_id"] for e in result.errors] == [t.task_id for t in plan.tasks]
    assert not queries.executed
    assert len(runs.repository.agents_for_query(run.query_id)) == 2


@pytest.mark.asyncio
async def test_cancelling_generation_closes_audit_and_propagates(workflow, monkeypatch):
    principal, agent, queries, runs = workflow
    plan = await route_sql_plan(
        "科研",
        snapshots=scenes.visible_active_snapshots(principal),
        scene_query_agent=agent,
        max_scenes=1,
    )
    started = asyncio.Event()

    async def block(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(agent, "build_sql", block)
    job = asyncio.create_task(
        runs.execute(
            question="科研",
            plan=plan,
            user_id="user",
            request_id="r",
            sql_agent=agent,
            engine_resolver=lambda _: object(),
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    (run,) = runs.repository.list_queries()
    assert run.errors[0]["code"] == "QUERY_CANCELLED"
    assert run.finished_at is not None
    assert runs.repository.agents_for_query(run.query_id)[0].finished_at is not None
    assert not queries.executed


@pytest.mark.asyncio
async def test_preserves_driver_timeout_code(workflow, monkeypatch):
    principal, agent, queries, runs = workflow
    agent.failures.clear()
    plan = await route_sql_plan(
        "科研",
        snapshots=scenes.visible_active_snapshots(principal),
        scene_query_agent=agent,
        max_scenes=1,
    )

    def timeout(**kwargs):
        raise QueryTimeoutError(timeout_seconds=12)

    monkeypatch.setattr(queries, "execute_sql", timeout)
    run, result = await runs.execute(
        question="科研",
        plan=plan,
        user_id="user",
        request_id="r",
        sql_agent=agent,
        engine_resolver=lambda _: object(),
    )
    assert run.status == RunStatus.FAILED
    assert result.errors[0]["code"] == "QUERY_TIMEOUT"
    assert result.errors[0]["timeout_seconds"] == 12


@pytest.mark.asyncio
async def test_repairs_programming_error_once_during_sql_execution(workflow, monkeypatch):
    from sqlalchemy.exc import ProgrammingError

    principal, agent, queries, runs = workflow
    agent.failures.clear()
    repaired_calls = []

    async def repair_sql(snapshot, question, *, failed_sql, error_message, dialect=None):
        repaired_calls.append((snapshot.scene_id, failed_sql, error_message))
        return "SELECT amount FROM dbo.vw_contracts WHERE amount > 0"

    agent.repair_sql = repair_sql
    seen_sql = []

    def execute_sql(*, task_id, snapshot, sql, **kwargs):
        seen_sql.append(sql)
        if len(seen_sql) == 1:
            raise ProgrammingError(sql, {}, Exception("function ilike does not exist"))
        return SceneResult(
            task_id=task_id,
            scene_id=snapshot.scene_id,
            scene_revision=snapshot.revision_id,
            snapshot_id=snapshot.snapshot_id,
            status="succeeded",
            sql=sql,
            query_spec_hash="q",
            compiler_version="1",
            sql_hash="hash",
        )

    monkeypatch.setattr(queries, "execute_sql", execute_sql)
    plan = await route_sql_plan(
        "科研",
        snapshots=scenes.visible_active_snapshots(principal),
        scene_query_agent=agent,
        max_scenes=1,
    )
    run, result = await runs.execute(
        question="科研",
        plan=plan,
        user_id="user",
        request_id="r",
        sql_agent=agent,
        engine_resolver=lambda _: object(),
    )
    assert run.status == RunStatus.SUCCEEDED
    assert not result.errors
    assert len(repaired_calls) == 1
    assert "function ilike does not exist" in repaired_calls[0][2]
    assert len(seen_sql) == 2
    assert seen_sql[1] == "SELECT amount FROM dbo.vw_contracts WHERE amount > 0"
