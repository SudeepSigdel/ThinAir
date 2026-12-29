"""Replying to a finished agent task: the API rules, what the executor does with the earlier
result, and the pull request branch a reply shares with the first task."""

import pytest
from fastapi.testclient import TestClient

from thinair.agents.config import load_agents
from thinair.api import auth as api_auth
from thinair.api.app import create_app
from thinair.config import get_settings
from thinair.db.models import Job, JobKind, JobResult
from thinair.db.session import session_scope
from thinair.jobs import executors
from thinair.jobs.pr import first_task_id
from thinair.jobs.service import ExecResult, JobContext

TOKEN = "t" * 32
URL = "https://github.com/octo/demo"
SHA = "a" * 40
PATCH = b"diff --git a/x b/x\n"


async def agent(ctx: JobContext, _mgr) -> ExecResult:
    with session_scope() as s:
        row = s.get(Job, ctx.job.id)
        row.commit_sha = SHA
        s.add(row)
        stat = {"files": 1, "session_id": "sess-1"}
        s.add(JobResult(job_id=ctx.job.id, summary="Done.", diff_stat=stat, patch=PATCH))
        s.commit()
    return ExecResult()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("THINAIR_ADMIN_TOKEN", TOKEN)
    get_settings.cache_clear()
    api_auth._failures.clear()
    with TestClient(create_app({JobKind.AGENT: agent})) as c:
        c.headers.update({"Authorization": f"Bearer {TOKEN}"})
        yield c


def finished(client: TestClient, response) -> dict:
    assert response.status_code == 201, response.text
    job_id = response.json()["id"]
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["finished"]:
            return job
        import time

        time.sleep(0.02)
    raise AssertionError("job did not finish")


def start(client: TestClient) -> dict:
    body = {"repo_url": URL, "kind": "agent", "agent_id": "claude", "task": "first"}
    return finished(client, client.post("/api/jobs", json={**body, "model": "opus"}))


def test_a_reply_continues_the_task_and_can_be_retried_and_deleted_around(client) -> None:
    first = start(client)
    second = finished(client, client.post(f"/api/jobs/{first['id']}/reply", json={"task": "more"}))
    assert (second["parent_job_id"], second["commit_sha"]) == (first["id"], SHA)
    assert (second["model"], second["agent_id"], second["task"]) == ("opus", "claude", "more")
    third = finished(client, client.post(f"/api/jobs/{second['id']}/reply", json={"task": "again"}))
    again = finished(client, client.post(f"/api/jobs/{third['id']}/retry"))
    assert again["parent_job_id"] == second["id"]
    with session_scope() as s:
        assert first_task_id(s.get(Job, third["id"])) == first["id"]  # one branch, one PR
    # Deleting a task in the middle keeps the replies, attached to the one before it.
    assert client.delete(f"/api/jobs/{second['id']}").status_code == 204
    assert client.get(f"/api/jobs/{third['id']}").json()["parent_job_id"] == first["id"]


def test_replies_that_cannot_work_are_refused(client) -> None:
    first = start(client)

    def code(job_id: str, body: dict) -> str:
        return client.post(f"/api/jobs/{job_id}/reply", json=body).json()["detail"]["code"]

    assert code(first["id"], {"task": "  "}) == "missing_task"
    assert code(first["id"], {"task": "x", "model": "nope"}) == "unknown_model"
    assert code("missing", {"task": "x"}) == "job_not_found"
    with session_scope() as s:
        row = s.get(JobResult, first["id"])
        row.patch, row.diff_stat = None, {"files": 3, "patch_too_large": True}
        s.add(row)
        s.commit()
    assert code(first["id"], {"task": "x"}) == "change_too_large"


@pytest.mark.parametrize(
    ("agent_id", "resumes", "gone"),
    [("claude", True, False), ("codex", False, False), ("claude", True, True)],
)
async def test_the_executor_restores_the_change_and_resumes_or_explains(
    monkeypatch, client, agent_id: str, resumes: bool, gone: bool
) -> None:
    first = start(client)
    with session_scope() as s:
        parent = s.get(Job, first["id"])
        parent.agent_id = agent_id
        child = Job(
            repo_id=parent.repo_id,
            kind=JobKind.AGENT,
            agent_id=agent_id,
            task="more",
            parent_job_id=parent.id,
            commit_sha=SHA,
        )
        s.add(parent)
        s.add(child)
        s.commit()
    seen: dict = {}

    class Adapter:
        def __init__(self, *a, **k) -> None: ...
        async def prepare(self, log) -> None: ...

        async def apply_patch(self, patch: bytes) -> bool:
            seen["patch"] = patch
            return True

        async def run(self, task, **kw):
            seen.update(task=task, **kw)
            seen.setdefault("calls", []).append((task, kw["session"]))
            return
            yield

        def result(self):
            from thinair.agents.cli_adapter import AgentResult

            if gone and len(seen["calls"]) == 1:
                return AgentResult(logs_tail=[f"{executors.SESSION_GONE}: sess-1"])
            return AgentResult(success=True)

    async def prepare(_mgr, source, *a, **k):
        seen["commit"] = source.commit
        from types import SimpleNamespace

        return SimpleNamespace(volume="v", commit_sha=SHA)

    monkeypatch.setattr(executors, "CLIAdapter", Adapter)
    monkeypatch.setattr(executors, "prepare_workspace", prepare)

    class Mgr:
        def remove_volume(self, _v) -> None: ...

    class Ctx:
        job = child
        repo = type("R", (), {"url": URL})()
        on_input = attention = None

        def log(self, *_a) -> None: ...
        def emit(self, *_a) -> None: ...

        def step_seconds(self) -> dict:
            return {}

    result = await executors.agent_executor(Ctx(), Mgr())
    assert result.status.value == "succeeded"
    assert seen["commit"] == SHA and seen["patch"] == PATCH
    if gone:
        (first_call, again) = seen["calls"]
        assert first_call == ("more", "sess-1")
        assert again[1] is None and "Earlier request" in again[0]
    elif resumes:
        assert seen["session"] == "sess-1" and seen["task"] == "more"
        argv = load_agents()[0]["claude"].argv("more", session="sess-1")
        assert argv[-2:] == ["--resume", "sess-1"]
    else:
        assert seen["session"] is None
        assert "Earlier request:\nfirst" in seen["task"] and seen["task"].endswith("more")


def test_usage_sums_runs_by_model_and_project(client) -> None:
    first = start(client)
    second = start(client)
    with session_scope() as s:
        for job_id, cost in ((first["id"], 0.5), (second["id"], 0.25)):
            row = s.get(JobResult, job_id)
            usage = {"input_tokens": 10, "output_tokens": 4, "models": ["m-1"]}
            row.diff_stat = {"cost_usd": cost, "usage": usage}
            s.add(row)
        s.commit()
    u = client.get("/api/usage?days=7").json()
    assert u["total"]["runs"] == 2 and u["total"]["cost_usd"] == 0.75
    assert u["total"]["output_tokens"] == 8
    assert [(m["name"], m["runs"]) for m in u["models"]] == [("m-1", 2)]
    assert [p["name"] for p in u["projects"]] == ["demo"]
    assert client.get("/api/usage", headers={"Authorization": ""}).status_code == 401


@pytest.mark.parametrize("how", ["cancelled", "too_slow", "crashes", "passes"])
async def test_the_work_is_saved_whatever_happens_to_the_test_run(monkeypatch, client, how) -> None:
    import asyncio
    from types import SimpleNamespace

    from thinair.agents.cli_adapter import AgentResult
    from thinair.config import get_settings
    from thinair.jobs import verify as verify_module

    first = start(client)
    with session_scope() as s:
        repo_id = s.get(Job, first["id"]).repo_id
        job = Job(repo_id=repo_id, kind=JobKind.AGENT, agent_id="claude", task="t")
        s.add(job)
        s.commit()

    async def check(*_a, **_k):
        if how == "cancelled":
            raise asyncio.CancelledError
        if how == "too_slow":
            await asyncio.sleep(60)
        if how == "crashes":
            raise RuntimeError("docker went away")
        return {"state": "passed"}

    class Adapter:
        installed_at, secrets, rewind = None, [], None

        def __init__(self, *a, **k) -> None: ...
        async def prepare(self, log) -> None: ...

        async def run(self, task, **kw):
            return
            yield

        def result(self):
            return AgentResult(success=True, patch=PATCH, diff_stat={"files": 1})

    async def prepare(*_a, **_k):
        config = SimpleNamespace()
        resolved = SimpleNamespace(test="pytest", config=config)
        return SimpleNamespace(volume="v", commit_sha=SHA, resolved=resolved)

    monkeypatch.setattr(executors, "CLIAdapter", Adapter)
    monkeypatch.setattr(executors, "prepare_workspace", prepare)
    monkeypatch.setattr(verify_module, "verify", check)
    if how == "too_slow":  # almost no time left in the job
        monkeypatch.setattr(executors, "VERIFY_MARGIN_S", get_settings().job_timeout_s - 1)

    class Mgr:
        def remove_volume(self, _v) -> None: ...

    class Ctx:
        on_input = attention = None
        repo = SimpleNamespace(url=URL)

        def log(self, *_a) -> None: ...
        def emit(self, *_a) -> None: ...

        def step_seconds(self) -> dict:
            return {}

    Ctx.job = job
    if how == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await executors.agent_executor(Ctx(), Mgr())
    else:
        assert (await executors.agent_executor(Ctx(), Mgr())).status.value == "succeeded"
    with session_scope() as s:
        saved = s.get(JobResult, job.id)
        assert saved.patch == PATCH
        state = (saved.diff_stat.get("tests") or {}).get("state")
    expected = {"too_slow": "timed_out", "crashes": "could_not_run", "passes": "passed"}
    assert state == expected.get(how)
