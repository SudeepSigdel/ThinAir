"""Run the project's tests on the agent's change, so the result doesn't rest on the agent's word.

The tests run in a fresh sandbox like a profile probe (no network unless the project asks, no
agent login, no tokens). Only "passed" means passed: no tests, could not run and timed out are
their own states."""

import asyncio
import logging
import re
import time
from collections import deque
from typing import Any

from thinair import textsafe
from thinair.project.detect import ResolvedProject
from thinair.project.prepare import _spec
from thinair.sandbox.manager import SandboxManager

log = logging.getLogger("thinair")

PASSED, FAILED, NO_TESTS, COULD_NOT_RUN, TIMED_OUT, NO_SUMMARY = (
    "passed",
    "failed",
    "no_tests",
    "could_not_run",
    "timed_out",
    "no_summary",
)
TAIL_LINES = 15
_NO_TESTS = re.compile(
    r'no test specified|Missing script: "?test|No tests found|no tests ran|^# tests 0$', re.I | re.M
)
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)(test_[^/]*\.py|conftest\.py|[^/]*_test\.(py|go)|"
    r"[^/]*\.(test|spec)\.[cm]?[jt]sx?)$"
)
_DEPENDENCY_FILE = re.compile(
    r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|setup\.(py|cfg)|package\.json|"
    r"package-lock\.json|yarn\.lock|pnpm-lock\.yaml|uv\.lock|poetry\.lock)$"
)
# Files that decide what the test command does (by name only: a hint).
_TEST_CONFIG = re.compile(
    r"(^|/)(conftest\.py|pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|package\.json|"
    r"(jest|vitest)\.config\.[cm]?[jt]s|\.mocharc[^/]*|Makefile|thinair\.yaml|"
    r"sitecustomize\.py|usercustomize\.py|[^/]*\.pth)$"
)
_PYTEST_SUMMARY = re.compile(r"\b\d+ (passed|skipped|xfailed|xpassed|deselected)\b.* in [\d.]+s")
_DIFF_PATH = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$', re.M)


def changed_paths(diff: str | None) -> list[str]:
    return sorted({p for m in _DIFF_PATH.finditer(diff or "") for p in (m[1], m[2])})


def file_flags(diff: str | None) -> dict[str, Any]:
    paths = changed_paths(diff)
    return {
        "tests_changed": [p for p in paths if _TEST_FILE.search(p)][:20],
        "test_config_changed": [p for p in paths if _TEST_CONFIG.search(p)][:20],
        "dependencies_changed": any(_DEPENDENCY_FILE.search(p) for p in paths),
    }


def classify(
    exit_code: int | None, timed_out: bool, oom: bool, output: str, command: str = ""
) -> str:
    if timed_out:
        return TIMED_OUT
    if oom or exit_code is None or exit_code in (126, 127):
        return COULD_NOT_RUN
    if exit_code == 5 and "pytest" in output or _NO_TESTS.search(output):
        return NO_TESTS
    if exit_code == 0:
        # Imported code can end the process early with status 0: pytest then never reports.
        if "pytest" in command and not _PYTEST_SUMMARY.search(output):
            return NO_SUMMARY
        return PASSED
    return FAILED


async def run_once(
    mgr: SandboxManager, job_id: str, volume: str, resolved: ResolvedProject
) -> dict[str, Any]:
    cfg = resolved.config
    tail: deque[str] = deque(maxlen=TAIL_LINES)
    seen: list[str] = []

    def keep(line: str) -> None:
        tail.append(line)  # cleaned once at the end: this runs for every line, on the event loop
        if len(seen) < 2000:
            seen.append(line)

    started = time.monotonic()
    try:
        res = await mgr.run(
            _spec(
                job_id,
                volume,
                resolved.image,
                ["sh", "-c", resolved.test],
                workdir=resolved.workdir,
                env=resolved.env,
                network=cfg.network.test,
                tmp_noexec=False,
                cpus=2,
                memory_bytes=2 * 1024**3,
                pids_limit=512,
                timeout_s=cfg.timeouts.test_s,
            ),
            keep,
        )
        # pytest names itself in the command, not always in what it prints.
        said = "\n".join([resolved.test, *seen, *tail])  # the summary is at the end
        state = classify(res.exit_code, res.timed_out, res.oom_killed, said, resolved.test)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("could not run the tests of job %s", job_id)
        state = COULD_NOT_RUN
    return {
        "state": state,
        "command": resolved.test,
        "seconds": round(time.monotonic() - started, 1),
        "output": [textsafe.clean(ln) for ln in tail],
    }


# Installed packages never show in the diff, yet the tests import them.
_INSTALLED_CHANGED = (
    'for d in .venv node_modules; do [ -d "$d" ] && find "$d" -type f -newerct "@$1" '
    "! -path '*/__pycache__/*' ! -path '*/.cache/*' ! -path '*/.vite*' -print -quit; done; true"
)


async def installed_changed(
    mgr: SandboxManager, job_id: str, volume: str, resolved: ResolvedProject, since: int
) -> bool:
    """A hint, not a guarantee: was anything under the installed packages changed since then?"""
    command = ["sh", "-c", _INSTALLED_CHANGED, "sh", str(since)]
    try:
        _, out = await mgr.run_capture(
            _spec(job_id, volume, resolved.image, command, workdir=resolved.workdir)
        )
    except Exception:
        log.exception("could not look at the installed packages of job %s", job_id)
        return False
    return any(line.strip() for line in out)


async def verify(
    mgr: SandboxManager,
    job_id: str,
    volume: str,
    resolved: ResolvedProject,
    diff: str | None,
    rewind,
    since: int | None = None,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    """Test the changed workspace. If that fails, `rewind()` puts the tree back as it was before
    the agent (the volume is thrown away afterwards) to see whether it failed already."""
    touched = since is not None and await installed_changed(mgr, job_id, volume, resolved, since)
    report = await run_once(mgr, job_id, volume, resolved)
    for secret in sorted(filter(None, secrets or []), key=len, reverse=True):
        report["output"] = [line.replace(secret, "***") for line in report["output"]]
    report["installed_changed"] = touched
    if report["state"] == FAILED and await rewind():
        report["before"] = (await run_once(mgr, job_id, volume, resolved))["state"]
    report.update(file_flags(diff))
    return report


async def verify_within(
    seconds: float,
    mgr: SandboxManager,
    job_id: str,
    volume: str,
    resolved: ResolvedProject,
    diff: str | None,
    rewind,
    **kw: Any,
) -> dict[str, Any]:
    """`verify`, giving up after `seconds`. Never raises (except when cancelled)."""
    state = COULD_NOT_RUN
    try:
        return await asyncio.wait_for(
            verify(mgr, job_id, volume, resolved, diff, rewind, **kw), seconds
        )
    except TimeoutError:
        state = TIMED_OUT
    except Exception:
        log.exception("could not check the change of job %s", job_id)
    return {
        "state": state,
        "command": resolved.test,
        "seconds": round(seconds, 1),
        "output": [],
        **file_flags(diff),
    }
