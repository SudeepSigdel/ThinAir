import json

import pytest

from thinair.jobs import verify
from thinair.jobs.service import JobContext
from thinair.project.prepare import StepLine


@pytest.mark.parametrize(
    ("code", "timed_out", "oom", "output", "state"),
    [
        (0, False, False, "3 passed", "passed"),
        (1, False, False, "1 failed", "failed"),
        (5, False, False, "python -m pytest -q\nno tests ran", "no_tests"),
        (1, False, False, 'npm error Missing script: "test"', "no_tests"),
        (0, False, False, "# tests 0\n# pass 0", "no_tests"),
        (127, False, False, "sh: jest: not found", "could_not_run"),
        (None, False, False, "", "could_not_run"),
        (137, False, True, "", "could_not_run"),
        (137, True, False, "", "timed_out"),
    ],
)
def test_only_a_real_pass_counts_as_passed(code, timed_out, oom, output, state) -> None:
    assert verify.classify(code, timed_out, oom, output) == state


async def test_failing_tests_are_compared_with_before_and_test_edits_flagged(monkeypatch) -> None:
    states = iter(["failed", "failed"])

    async def fake_once(*_):
        return {"state": next(states), "command": "pytest", "seconds": 1.0, "output": []}

    async def rewind() -> bool:
        return True

    monkeypatch.setattr(verify, "run_once", fake_once)
    diff = "".join(
        f"diff --git a/{p} b/{p}\n"
        for p in ("src/app.py", "tests/test_app.py", "web/a.spec.ts", "requirements.txt")
    )
    report = await verify.verify(None, "j", "v", None, diff, rewind)
    assert (report["state"], report["before"]) == ("failed", "failed")
    assert report["tests_changed"] == ["tests/test_app.py", "web/a.spec.ts"]
    assert report["dependencies_changed"]


def test_a_step_line_marks_the_event_and_is_timed() -> None:
    seen = []

    class Events:
        def emit(self, job_id, type_, data, stream=None):
            seen.append(json.loads(json.dumps(data)))

    class Job:
        id = "j"

    ctx = JobContext(Job(), None, Events())
    ctx.log(StepLine("copy", "cloning"))
    ctx.log("plain")
    ctx.log(StepLine("work", "working"))
    assert seen == [
        {"line": "cloning", "step": "copy"},
        {"line": "plain"},
        {"line": "working", "step": "work"},
    ]
    assert list(ctx.step_seconds()) == ["copy", "work"]


def test_renamed_and_quoted_test_files_are_noticed() -> None:
    from thinair.jobs.verify import changed_paths

    diff = (
        "diff --git a/tests/test_a.py b/old_a.py\n"
        'diff --git "a/tests/t\\303\\253st.py" "b/tests/t\\303\\253st.py"\n'
    )
    assert changed_paths(diff) == ["old_a.py", "tests/t\\303\\253st.py", "tests/test_a.py"]
