"""The test run that checks an agent's change, against hostile test commands."""

import asyncio
import time
import uuid

import pytest

from thinair.jobs.verify import run_once
from thinair.project.config import ProjectConfig
from thinair.project.detect import PYTHON_IMAGE, ResolvedProject
from thinair.sandbox.manager import SandboxManager

pytestmark = pytest.mark.docker


@pytest.fixture(scope="module")
def mgr() -> SandboxManager:
    try:
        manager = SandboxManager()
        manager.client.ping()
    except Exception:
        pytest.skip("Docker is not available")
    if not manager.client.images.list(PYTHON_IMAGE):
        pytest.skip(f"{PYTHON_IMAGE} is not built")
    return manager


def _check(mgr, command: str, timeout_s: int = 60):
    job = f"vf{uuid.uuid4().hex[:8]}"
    volume = f"thinair-ws-{job}"
    mgr.create_volume(volume, job)
    resolved = ResolvedProject(
        stack="python",
        image=PYTHON_IMAGE,
        install="true",
        test=command,
        workdir="/workspace",
        env={},
        config=ProjectConfig(timeouts={"test_s": timeout_s}),
    )
    started = time.monotonic()
    try:
        report = asyncio.run(run_once(mgr, job, volume, resolved))
        left = mgr.client.containers.list(all=True, filters={"label": f"thinair.job={job}"})
        return report, time.monotonic() - started, left
    finally:
        mgr.remove_volume(volume)


def test_a_hanging_command_times_out_and_leaves_nothing(mgr) -> None:
    report, took, left = _check(mgr, "sleep 600 & sleep 600", timeout_s=5)
    assert report["state"] == "timed_out"
    assert took < 40
    assert left == []


def test_a_background_process_does_not_outlive_the_run(mgr) -> None:
    report, took, left = _check(mgr, "nohup sleep 600 >/dev/null 2>&1 & sleep 600 & echo done")
    assert report["state"] == "passed"
    assert took < 40
    assert left == []


def test_endless_output_is_capped(mgr) -> None:
    report, _, left = _check(mgr, "yes aaaaaaaaaaaaaaaa | head -c 50000000; exit 1")
    assert report["state"] == "failed"
    assert len(report["output"]) <= 15
    assert all(len(line) <= 300 for line in report["output"])
    assert left == []


def test_escapes_and_secrets_in_output(mgr) -> None:
    command = r"printf '\033[31m<img src=x onerror=alert(1)>\033[0m sk-ant-api03-abcdefghijkl\n'"
    report, _, _ = _check(mgr, command)
    assert report["output"] == ["<img src=x onerror=alert(1)> ***"]
