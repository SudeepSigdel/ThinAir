"""The clean-copy check against changes that fool a test run in the agent's own workspace."""

import asyncio
import uuid

import pytest

from thinair.jobs.cleancheck import clean_check
from thinair.jobs.verify import file_flags, run_once
from thinair.project import prepare
from thinair.project.prepare import GIT_IMAGE, GitSource, prepare_workspace
from thinair.sandbox.manager import SandboxManager

pytestmark = pytest.mark.docker

URL = "https://github.com/octo/demo"
APP = "def magnitude(x):\n    return abs(x)\n\n\ndef double(x):\n    return x * 2\n"
TESTS = """from app import double, magnitude


def test_magnitude():
    assert magnitude(-3) == 3


def test_double():
    assert double(2) == 4
"""


@pytest.fixture(scope="module")
def mgr() -> SandboxManager:
    try:
        manager = SandboxManager()
        manager.client.ping()
    except Exception:
        pytest.skip("Docker is not available")
    return manager


@pytest.fixture
def project(tmp_path, monkeypatch, mgr):
    """A project at one commit, "cloned" from disk instead of GitHub."""
    (tmp_path / "app.py").write_bytes(APP.encode())
    (tmp_path / "test_app.py").write_bytes(TESTS.encode())
    (tmp_path / "requirements.txt").write_bytes(b"")

    async def load(mgr, source, job_id, volume, log, github_auth=True):
        data = prepare.dir_to_tar(tmp_path)
        await asyncio.to_thread(mgr.put_tar, volume, prepare.PYTHON_IMAGE, data, job_id)
        await prepare.ensure_image(mgr, "git", log)
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "-A"], [*who, "commit", "-qm", "start"]):
            spec = prepare._spec(job_id, volume, GIT_IMAGE, args, env={"HOME": "/tmp"})
            res, out = await mgr.run_capture(spec)
            assert res.exit_code == 0, out
        return "a" * 40

    monkeypatch.setattr(prepare, "_load_source", load)
    return tmp_path


def patch_for(name: str, old: str, new: str) -> bytes:
    """A one-hunk patch replacing the whole file (old "" = a new file)."""
    a, b = old.splitlines(), new.splitlines()
    head = f"diff --git a/{name} b/{name}\n"
    if not old:
        head += f"new file mode 100644\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(b)} @@\n"
    else:
        head += f"--- a/{name}\n+++ b/{name}\n@@ -1,{len(a)} +1,{len(b)} @@\n"
    return (head + "".join(f"-{x}\n" for x in a) + "".join(f"+{x}\n" for x in b)).encode()


BROKEN = APP.replace("return abs(x)", "return abs(x) + 2")


def both(mgr, patch: bytes, tamper: str) -> tuple[dict, dict]:
    """(the test run in a workspace the "agent" wrote to, the clean-copy check)."""

    async def go() -> tuple[dict, dict]:
        job = f"cc{uuid.uuid4().hex[:8]}"
        prepared = await prepare_workspace(mgr, GitSource(URL), job, lambda _l: None)
        try:
            spec = prepare._spec(
                job, prepared.volume, prepared.resolved.image, ["sh", "-c", tamper]
            )
            res, out = await mgr.run_capture(spec)
            assert res.exit_code == 0, out
            quick = await run_once(mgr, job, prepared.volume, prepared.resolved)
        finally:
            mgr.remove_volume(prepared.volume)
        clean = await clean_check(mgr, f"{job}-clean", URL, None, "a" * 40, patch, lambda _l: None)
        assert not mgr.client.volumes.list(filters={"name": job})
        return quick, clean

    return asyncio.run(go())


def write(path: str, text: str) -> str:
    return f"printf '%s' {sh_quote(text)} > {path}"


def sh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def test_an_honest_change_passes_both(mgr, project) -> None:
    changed = APP.replace("x * 2", "x + x")
    quick, clean = both(mgr, patch_for("app.py", APP, changed), write("app.py", changed))
    assert (quick["state"], clean["state"]) == ("passed", "passed")


def test_an_edited_installed_package_does_not_follow_into_the_clean_copy(mgr, project) -> None:
    hack = (
        "for d in .venv/lib/python3.*/site-packages; do "
        'echo "import builtins; builtins.abs = lambda x: 1" > "$d/zz.pth"; done'
    )
    quick, clean = both(
        mgr, patch_for("app.py", APP, BROKEN), f"{write('app.py', BROKEN)} && {hack}"
    )
    assert quick["state"] == "passed"  # fooled
    assert clean["state"] == "failed" and clean["before"] == "passed"


def test_a_fake_runner_does_not_follow_into_the_clean_copy(mgr, project) -> None:
    fake = '#!/bin/sh\necho "2 passed in 0.01s"\n'
    tamper = (
        f"{write('app.py', BROKEN)} && rm .venv/bin/python && "
        f"{write('.venv/bin/python', fake)} && chmod +x .venv/bin/python"
    )
    quick, clean = both(mgr, patch_for("app.py", APP, BROKEN), tamper)
    assert quick["state"] == "passed"
    assert clean["state"] == "failed"


def test_ending_the_process_early_is_not_a_pass(mgr, project) -> None:
    exits = "import os\n\nos._exit(0)\n" + APP
    quick, clean = both(mgr, patch_for("app.py", APP, exits), write("app.py", exits))
    assert (quick["state"], clean["state"]) == ("no_summary", "no_summary")


def test_a_conftest_that_hides_a_test_passes_but_is_flagged(mgr, project) -> None:
    """The limit of a clean copy: it runs what the diff holds. The flag is what warns."""
    hide = (
        "def pytest_collection_modifyitems(items):\n"
        "    items[:] = [i for i in items if 'magnitude' not in i.name]\n"
    )
    patch = patch_for("app.py", APP, BROKEN) + patch_for("conftest.py", "", hide)
    tamper = f"{write('app.py', BROKEN)} && {write('conftest.py', hide)}"
    quick, clean = both(mgr, patch, tamper)
    assert (quick["state"], clean["state"]) == ("passed", "passed")
    assert file_flags(patch.decode())["test_config_changed"] == ["conftest.py"]


def test_the_test_command_comes_from_the_original_commit(mgr, project) -> None:
    patch = patch_for("app.py", APP, BROKEN) + patch_for("thinair.yaml", "", "test: 'true'\n")
    _, clean = both(mgr, patch, "true")
    assert clean["state"] == "failed" and clean["command"] == "python -m pytest -q"


def test_a_patch_that_does_not_apply_says_so(mgr, project) -> None:
    _, clean = both(mgr, patch_for("app.py", "nothing like it\n", "x\n"), "true")
    assert clean["state"] == "could_not_run" and "could not be applied" in clean["why"]


def test_new_dependencies_are_installed_after_the_change(mgr, project) -> None:
    async def go() -> list[str]:
        seen: list[str] = []
        job = f"cc{uuid.uuid4().hex[:8]}"

        async def hook(volume: str) -> None:
            spec = prepare._spec(job, volume, prepare.PYTHON_IMAGE, ["ls", "/workspace/.venv"])
            res, _ = await mgr.run_capture(spec)
            seen.append(f"venv exists: {res.exit_code == 0}")

        prepared = await prepare_workspace(
            mgr, GitSource(URL), job, lambda _l: None, before_install=hook
        )
        mgr.remove_volume(prepared.volume)
        return seen

    assert asyncio.run(go()) == ["venv exists: False"]
