"""Test a finished change in a clean copy: the original commit, dependencies installed from that
commit, then the stored patch, then the test command that commit's configuration gives.

It rules out what the diff does not show (edited installed packages, a fake test runner, stray
files), not what the diff does show, and it is not proof."""

import asyncio
import contextlib
import logging
from typing import Any

from thinair.agents.cli_adapter import PREVIOUS_PATCH, _patch_tar
from thinair.jobs import verify
from thinair.project.prepare import (
    GIT_IMAGE,
    GitSource,
    PreparedProject,
    PrepareError,
    _spec,
    prepare_workspace,
)
from thinair.sandbox.manager import SandboxManager

log = logging.getLogger("thinair")


class _PatchFailed(Exception):
    pass


async def _git_apply(mgr: SandboxManager, job_id: str, volume: str, *args: str) -> bool:
    spec = _spec(
        job_id,
        volume,
        GIT_IMAGE,
        ["apply", "--whitespace=nowarn", *args, PREVIOUS_PATCH],
        env={"HOME": "/tmp"},  # noqa: S108
    )
    result, _ = await mgr.run_capture(spec)
    return result.exit_code == 0


async def clean_check(
    mgr: SandboxManager,
    check_id: str,
    url: str,
    ref: str | None,
    commit: str,
    patch: bytes,
    log_line,  # noqa: ANN001
    *,
    github_auth: Any = True,
    new_dependencies: bool = False,
) -> dict[str, Any]:
    """Returns a report like `verify.verify`'s, or {"state": "could_not_run", "why": ...}.
    `check_id` names the throwaway workspace; it must not be that of a running workspace.
    With `new_dependencies` the change is applied *before* installing, so installing runs what
    the agent chose; the test command still comes from the original commit."""

    async def apply(volume: str) -> None:
        await asyncio.to_thread(mgr.put_tar, volume, GIT_IMAGE, _patch_tar(patch), check_id)
        if not await _git_apply(mgr, check_id, volume):
            raise _PatchFailed

    report: dict[str, Any] = {
        "state": verify.COULD_NOT_RUN,
        "new_dependencies": new_dependencies,
        "output": [],
        "seconds": 0,
    }
    prepared: PreparedProject | None = None
    try:
        prepared = await prepare_workspace(
            mgr,
            GitSource(url, ref, commit),
            check_id,
            log_line,
            github_auth=github_auth,
            cache_scope=None,  # nothing that an earlier job could have written
            before_install=apply if new_dependencies else None,
        )
        if not new_dependencies:
            await apply(prepared.volume)
        log_line("[thinair] running the tests in the clean copy")
        report.update(await verify.run_once(mgr, check_id, prepared.volume, prepared.resolved))
        if report["state"] == verify.FAILED and not new_dependencies:
            if await _git_apply(mgr, check_id, prepared.volume, "-R"):
                before = await verify.run_once(mgr, check_id, prepared.volume, prepared.resolved)
                report["before"] = before["state"]
    except _PatchFailed:
        report["why"] = "The change could not be applied to a fresh copy of the project."
    except PrepareError as e:
        report["why"] = e.message
    except Exception:
        log.exception("clean-copy check %s failed", check_id)
        report["why"] = "The clean copy could not be made. See the server's log."
    finally:
        if prepared is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(asyncio.to_thread(mgr.remove_volume, prepared.volume))
    return report


def flagged(tests: dict[str, Any]) -> bool:
    """Did the quick check see something that makes its own answer doubtful?"""
    return bool(
        tests.get("tests_changed")
        or tests.get("test_config_changed")
        or tests.get("installed_changed")
    )
