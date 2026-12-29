"""Model and effort choice, per-run usage, the agent's workbench image, and Markdown in messages."""

import json
import shutil
import subprocess

import pytest
from test_api import AUTH, URL, client, fakes, wait_finished  # noqa: F401  (fixtures)

from thinair.agents import commit_note
from thinair.agents.config import AgentConfigError, load_agents, parse_agent
from thinair.agents.stream import parse_line
from thinair.agents.usage import run_usage
from thinair.api.web import STATIC_DIR
from thinair.jobs.pr import PRError, check_branch, pr_text
from thinair.project.prepare import BUILDABLE_IMAGES, CLONE_DEPTH, IMAGES_DIR, GitSource, clone_spec


def test_model_and_effort_become_flags_only_when_the_agent_lists_them() -> None:
    claude = load_agents()[0]["claude"]
    argv = claude.argv("do it", "opus", "high")
    assert argv[-4:] == ["--model", "opus", "--effort", "high"]
    assert claude.argv("do it") == claude.argv("do it", "--dangerous", "max; rm -rf /")
    codex = load_agents()[0]["codex"]
    assert codex.argv("do it", "opus", "high") == codex.argv("do it")


@pytest.mark.parametrize(
    "extra",
    ["models: [a]", 'model_args: [--model, "{model}"]', 'models: ["a b"]\nmodel_args: ["{model}"]'],
)
def test_bad_choice_settings_are_rejected(extra: str) -> None:
    base = 'id: x\nname: X\ninstall: "true"\ncommand: [x, "{task}"]\nauth: {login_command: [x]}\n'
    with pytest.raises(AgentConfigError):
        parse_agent(base + extra)


def test_api_accepts_listed_choices_and_keeps_them_on_retry(client) -> None:  # noqa: F811
    agents = {a["id"]: a for a in client.get("/api/agents", headers=AUTH).json()}
    assert "opus" in agents["claude"]["models"] and agents["codex"]["models"] == []
    body = {"repo_url": URL, "kind": "agent", "agent_id": "claude", "task": "t"}
    r = client.post("/api/jobs", json={**body, "model": "sonnet", "effort": "low"})
    assert r.status_code == 201
    assert (r.json()["model"], r.json()["effort"]) == ("sonnet", "low")
    wait_finished(client, r.json()["id"])
    again = client.post(f"/api/jobs/{r.json()['id']}/retry").json()
    assert (again["model"], again["effort"]) == ("sonnet", "low")
    for bad, code in (({"model": "gpt"}, "unknown_model"), ({"effort": "huge"}, "unknown_effort")):
        r = client.post("/api/jobs", json={**body, **bad})
        assert r.status_code == 422 and r.json()["detail"]["code"] == code


def test_usage_counts_every_model_including_subagents() -> None:
    line = json.dumps(
        {
            "type": "result",
            "result": "ok",
            "num_turns": 3,
            "session_id": "abc-1",
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "modelUsage": {
                "big": {"inputTokens": 10, "outputTokens": 20, "cacheReadInputTokens": 30},
                "small": {"inputTokens": 5, "outputTokens": 1, "cacheCreationInputTokens": 2},
            },
        }
    )
    (event,) = parse_line(line)
    assert run_usage(event.data) == {
        "input_tokens": 15,
        "output_tokens": 21,
        "cache_read_tokens": 30,
        "cache_write_tokens": 2,
        "models": ["big", "small"],
        "turns": 3,
    }
    codex = {"usage": {"input_tokens": 7, "cached_input_tokens": 3, "output_tokens": 2}}
    assert run_usage(codex) == {"input_tokens": 7, "output_tokens": 2, "cache_read_tokens": 3}
    assert run_usage({}) == {} and run_usage({"usage": {"input_tokens": "lots"}}) == {}


def test_agents_get_developer_tools_and_history() -> None:
    for stack in ("python", "node"):
        text = (IMAGES_DIR / f"{stack}-agent.Dockerfile").read_text(encoding="utf-8")
        assert "-slim" not in text.split("FROM ", 1)[1].splitlines()[0]
        assert f"{stack}-agent" in BUILDABLE_IMAGES
    command = clone_spec("j", "v", GitSource(URL), None).command
    assert command[command.index("--depth") + 1] == str(CLONE_DEPTH) and CLONE_DEPTH > 1


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_markdown_parser() -> None:
    source = "# T\n\nUse `a_b` and **bold** [x](https://e.com) [y](javascript:z)\n- one\n- two\n```\n<b>\n```"
    script = f"""
      const {{ parseMarkdown }} = require({json.dumps(str(STATIC_DIR / "md.js"))});
      console.log(JSON.stringify(parseMarkdown({json.dumps(source)})));
    """
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    head, para, items, code = json.loads(out.stdout)
    assert head["t"] == "h" and items["t"] == "list" and len(items["items"]) == 2
    assert [p["t"] for p in para["inline"]] == [
        "text",
        "code",
        "text",
        "strong",
        "text",
        "link",
        "text",
    ]
    assert "javascript:z" in para["inline"][-1]["text"]  # not a link: only https is
    assert code == {"t": "pre", "lines": ["<b>"]}


def test_the_agents_commit_message_is_cleaned_and_offered_for_the_pull_request() -> None:
    raw = (
        b"```\nfix: pin the clock in date tests\r\n\r\nThey used local time.\n\n"
        b"Co-Authored-By: Bot <b@x>\n\xf0\x9f\xa4\x96 Generated with X\n```\n"
    )
    note = commit_note.parse(raw)
    assert note == {"subject": "fix: pin the clock in date tests", "body": "They used local time."}
    assert commit_note.parse(b"") is None and commit_note.parse(b"\n \n") is None
    assert len(commit_note.parse(b"x" * 200)["subject"]) == commit_note.MAX_SUBJECT

    patch = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
    title, body = pr_text(patch, "summary", {"commit_message": note}, "j1")
    assert title == note["subject"] and body.startswith("They used local time.")
    assert "`a.py`" in body and "summary" not in body
    assert pr_text(patch, "summary", {}, "j1")[0] == "Update a.py"


@pytest.mark.parametrize("name", ["feat/login-form", "fix_2.1", "thinair/abc"])
def test_usable_branch_names(name: str) -> None:
    assert check_branch(name) == name


@pytest.mark.parametrize(
    "name",
    ["-f", "a b", "a..b", "a:b", "/a", "a/", "a.lock", "HEAD", "refs/heads/main", ".x", "a//b"],
)
def test_unusable_branch_names_are_refused(name: str) -> None:
    with pytest.raises(PRError) as e:
        check_branch(name)
    assert e.value.code == "bad_branch"


def test_the_agent_can_pass_on_a_branch_name_the_task_asked_for() -> None:
    note = commit_note.parse(b"feat: x\n\nWhy.\nBranch: `feat/login-form`\n")
    assert note == {"subject": "feat: x", "body": "Why.", "branch": "feat/login-form"}
