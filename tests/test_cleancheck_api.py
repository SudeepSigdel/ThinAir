"""Asking for a clean-copy check through the API, with a fake check. No Docker."""

import time

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from thinair.api.app import create_app
from thinair.config import get_settings
from thinair.db.models import Job, JobKind, JobResult
from thinair.db.session import session_scope
from thinair.jobs import executors
from thinair.jobs.service import ExecResult

OWNER = "o" * 40
URL = "https://github.com/octo/demo"
SHA = "a" * 40


async def fake_agent(ctx, _mgr) -> ExecResult:
    patch = None if ctx.job.task == "nothing" else b"patch"
    with session_scope() as s:
        s.add(
            JobResult(
                job_id=ctx.job.id,
                exit_status=0,
                diff_text="diff --git a/package.json b/package.json\n",
                diff_stat={"files": 1, "tests": {"state": "passed"}},
                patch=patch,
            )
        )
        row = s.get(Job, ctx.job.id)
        row.commit_sha = SHA
        s.add(row)
        s.commit()
    return ExecResult()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("THINAIR_ADMIN_TOKEN", OWNER)
    get_settings.cache_clear()
    calls: list[dict] = []
    answer = {"state": "passed", "output": []}

    async def fake_check(mgr, check_id, url, ref, commit, patch, log, **kw) -> dict:
        calls.append({"url": url, "commit": commit, "patch": patch, **kw})
        return {**answer, "new_dependencies": kw["new_dependencies"]}

    monkeypatch.setattr(executors, "clean_check", fake_check)

    async def check(ctx, _mgr) -> ExecResult:
        return await executors.check_executor(ctx, object())

    app = create_app({JobKind.AGENT: fake_agent, JobKind.CHECK: check})
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {OWNER}"
        c.calls, c.answer = calls, answer
        yield c


def done(c, job_id: str) -> dict:
    end = time.monotonic() + 5
    while time.monotonic() < end:
        job = c.get(f"/api/jobs/{job_id}").json()
        if job["finished"]:
            return job
        time.sleep(0.02)
    raise AssertionError(f"{job_id} never finished")


def agent_job(c, task: str = "fix it") -> str:
    body = {"repo_url": URL, "kind": "agent", "task": task, "agent_id": "claude"}
    r = c.post("/api/jobs", json=body)
    assert r.status_code == 201, r.text
    done(c, r.json()["id"])
    return r.json()["id"]


def test_a_check_is_run_on_the_stored_change_and_saved_on_the_task(client) -> None:
    task = agent_job(client)
    r = client.post(f"/api/jobs/{task}/check", json={})
    assert r.status_code == 201 and r.json()["kind"] == "check", r.text
    assert done(client, r.json()["id"])["status"] == "succeeded"
    assert client.calls[0]["commit"] == SHA and client.calls[0]["patch"] == b"patch"
    assert client.calls[0]["new_dependencies"] is False
    result = client.get(f"/api/jobs/{task}/result").json()
    assert result["diff_stat"]["clean"]["state"] == "passed"
    assert result["diff_stat"]["clean"]["dependencies_changed"] is True
    assert result["diff_stat"]["tests"] == {"state": "passed"}  # the quick run is kept
    assert result["check_job"]["id"] == r.json()["id"]


def test_a_failed_check_says_why_and_can_be_retried(client) -> None:
    client.answer.update(state="failed")
    task = agent_job(client)
    first = client.post(f"/api/jobs/{task}/check", json={"new_dependencies": True}).json()
    job = done(client, first["id"])
    assert job["status"] == "failed" and job["error_code"] == "check_failed"
    assert job["error_message"] == "The tests failed in a clean copy."
    again = client.post(f"/api/jobs/{first['id']}/retry").json()
    done(client, again["id"])
    assert [c["new_dependencies"] for c in client.calls] == [True, True]


def test_what_cannot_be_checked_is_refused(client) -> None:
    assert client.post("/api/jobs/nope/check", json={}).status_code == 404
    task = agent_job(client, task="nothing")
    r = client.post(f"/api/jobs/{task}/check", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_checkable"
    assert TestClient(client.app).post(f"/api/jobs/{task}/check", json={}).status_code == 401


def test_deleting_a_task_deletes_its_checks(client) -> None:
    task = agent_job(client)
    check = client.post(f"/api/jobs/{task}/check", json={}).json()
    done(client, check["id"])
    assert client.delete(f"/api/jobs/{task}").status_code == 204
    with session_scope() as s:
        assert s.exec(select(Job)).all() == []
