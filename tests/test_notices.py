"""An agent with a data notice needs a yes, per person, before its first task."""

# ruff: noqa: F811 - pytest fixtures borrowed from test_api
import pytest
from test_api import URL, client, fakes  # noqa: F401 - fixtures

from thinair.agents import notices

JOB = {"repo_url": URL, "kind": "agent", "task": "hi", "agent_id": "claude"}


@pytest.fixture(autouse=True)
def noticed(monkeypatch):
    # A built-in stands in for opencode, which only exists once someone adds it.
    monkeypatch.setitem(notices.DATA_NOTICES, "claude", "Your code goes to Example.")


def test_no_task_starts_until_the_person_agrees(client, fakes) -> None:
    fakes.gate.set()
    refused = client.post("/api/jobs", json=JOB)
    assert refused.status_code == 409
    assert refused.json()["detail"] == {
        "code": "consent_needed",
        "message": "Your code goes to Example.",
        "agent": "claude",
    }
    assert client.get("/api/jobs").json() == []  # nothing was queued or saved

    assert client.post("/api/agents/claude/consent").status_code == 204
    assert client.post("/api/jobs", json=JOB).status_code == 201


def test_one_persons_yes_is_not_anothers(client, fakes) -> None:
    fakes.gate.set()
    client.post("/api/agents/claude/consent")
    token = client.post("/api/users", json={"name": "sam"}).json()["token"]
    other = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/jobs", json=JOB, headers=other).status_code == 409


def test_other_agents_and_unknown_ids(client) -> None:
    assert client.post("/api/agents/codex/consent").status_code == 404
