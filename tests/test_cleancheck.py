"""The clean-copy check's decisions, without Docker."""

import pytest

from thinair.jobs.cleancheck import flagged
from thinair.jobs.verify import classify, file_flags


def _diff(*paths: str) -> str:
    return "".join(f"diff --git a/{p} b/{p}\n" for p in paths)


@pytest.mark.parametrize(
    "path",
    [
        "conftest.py",
        "tests/conftest.py",
        "pytest.ini",
        "pyproject.toml",
        "package.json",
        "web/vitest.config.ts",
        "Makefile",
        "thinair.yaml",
        "src/sitecustomize.py",
        "lib/evil.pth",
    ],
)
def test_files_that_steer_the_test_run_are_flagged(path) -> None:
    flags = file_flags(_diff(path))
    assert flags["test_config_changed"] == [path]
    assert flagged(flags)


def test_an_ordinary_change_raises_no_flag() -> None:
    flags = file_flags(_diff("src/app.py", "README.md"))
    assert not flagged(flags) and not flags["dependencies_changed"]
    assert flagged({**flags, "installed_changed": True})
    assert flagged(file_flags(_diff("tests/test_app.py")))


@pytest.mark.parametrize(
    ("output", "state"),
    [
        ("", "no_summary"),  # the process was ended from inside, before pytest could report
        ("collecting ... collected 3 items", "no_summary"),
        ("3 passed in 0.02s", "passed"),
        ("===== 2 passed, 1 skipped, 1 warning in 1.20s =====", "passed"),
        ("3 skipped in 0.01s", "passed"),
    ],
)
def test_a_pytest_run_must_report_to_count_as_passed(output, state) -> None:
    command = ".venv/bin/pytest -q"
    assert classify(0, False, False, f"{command}\n{output}", command) == state


def test_other_runners_are_judged_by_their_exit_status() -> None:
    assert classify(0, False, False, "npm test\nok", "npm test") == "passed"
