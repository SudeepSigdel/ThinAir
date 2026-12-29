"""Turn a repo (GitHub URL or local directory) into a ready-to-test workspace volume.

Pipeline: create volume -> get code in (clone inside a sandbox, or tar upload) -> read
`thinair.yaml` + detect stack -> run the install phase. After this, the profiler and agent
runner only need `PreparedProject.volume` and `.resolved`.

The repo is never handled by Thinair's own process: `git clone` and every repo-supplied
command run inside sandboxes.
"""

import asyncio
import hashlib
import io
import re
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from thinair.config import get_settings
from thinair.github import GitHubAccess, GitHubTokenError, git_auth_env
from thinair.project.config import ProjectConfig, ProjectConfigError, parse_project_config
from thinair.project.detect import (
    IMAGES,
    MANIFESTS,
    PYTHON_IMAGE,
    ResolvedProject,
    choose_workdir,
    detect_stack,
    resolve_project,
)
from thinair.sandbox.manager import SandboxManager
from thinair.sandbox.spec import SandboxError, SandboxSpec, VolumeMount

LogFn = Callable[[str], None]
IMAGES_DIR = Path(__file__).resolve().parent.parent / "sandbox" / "images"
GITHUB_URL = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?(?:\.git)?/?$")
GIT_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.-]{0,199}$")
MAX_UPLOAD_BYTES = 200 * 1024**2
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
SANDBOX_UID = 10001
# Clone runs in a small git-only image instead of a git-enabled Python/Node image, so building
# our own images never needs apt (and the test sandboxes carry no git client).
GIT_IMAGE = "thinair-sandbox-git:1"
# Agent runs use a fuller image (developer tools); see THINAIR_AGENT_TOOLS.
WORKBENCH_IMAGES = {
    "python-agent": "thinair-workbench-python:1",
    "node-agent": "thinair-workbench-node:1",
}
BUILDABLE_IMAGES = {**IMAGES, "git": GIT_IMAGE, **WORKBENCH_IMAGES}
# Enough history for the agent to use `git log` and `git blame`, without cloning everything.
CLONE_DEPTH = 50


def wanted_images() -> dict[str, str]:
    """The images this server will use: the developer-tools ones only when agents get them."""
    if get_settings().agent_tools == "full":
        return BUILDABLE_IMAGES
    return {k: v for k, v in BUILDABLE_IMAGES.items() if k not in WORKBENCH_IMAGES}


class PrepareError(Exception):
    """A user-facing failure while preparing a repo. `code` is stable for the API/UI."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class GitSource:
    url: str
    ref: str | None = None
    # Check out exactly this commit after cloning (a reply to an earlier task).
    commit: str | None = None

    def __post_init__(self) -> None:
        # One spelling for storing and cloning: no trailing slash or `.git`. (Case is kept for
        # display; GitHub ignores it, and `find_repo` matches without it.)
        object.__setattr__(self, "url", self.url.strip().rstrip("/").removesuffix(".git"))

    def validate(self) -> None:
        if not GITHUB_URL.match(self.url) or {".", ".."} & set(self.url.split("/")[3:]):
            raise PrepareError(
                "bad_repo_url",
                "Only GitHub repositories are supported for now, "
                "e.g. https://github.com/owner/repo",
            )
        if self.commit is not None and not re.fullmatch(r"[0-9a-f]{40}", self.commit):
            raise PrepareError("bad_commit", "Invalid commit id.")
        if self.ref is not None and not GIT_REF.match(self.ref):
            raise PrepareError("bad_ref", f"Invalid branch or tag name: {self.ref!r}")


@dataclass(frozen=True)
class DirSource:
    path: Path


@dataclass
class PreparedProject:
    volume: str
    resolved: ResolvedProject
    commit_sha: str | None


def find_repo(session, url: str):  # noqa: ANN001, ANN201
    """The stored `Repo` for this URL, whatever its spelling (case, `.git`, trailing slash), or
    None. Rows saved before URLs were normalised may still carry `.git` or capitals."""
    from sqlalchemy import func
    from sqlmodel import select

    from thinair.db.models import Repo

    canon = url.strip().rstrip("/").removesuffix(".git").lower()
    q = select(Repo).where(func.lower(Repo.url).in_([canon, canon + ".git"]))
    return session.exec(q.order_by(Repo.created_at)).first()


def workspace_volume(job_id: str) -> str:
    return f"thinair-ws-{job_id}"


# ---- dependency cache ----------------------------------------------------------------------
# Package managers' download caches, kept per (repo, user) in a volume that outlives jobs, so a
# repeat job on the same project reinstalls from local files instead of the network. Mounted
# ONLY during the install step (never for tests or agents). Per user, because install commands
# come from the repo and can write anything into the cache: nobody's jobs read a cache another
# user's jobs wrote. `thinair cache clear` removes them.
CACHE_LABEL = "thinair.cache"
CACHE_ENV = {
    "PIP_CACHE_DIR": "/cache/pip",
    "UV_CACHE_DIR": "/cache/uv",
    "npm_config_cache": "/cache/npm",
    "YARN_CACHE_FOLDER": "/cache/yarn",
}


def cache_volume(repo_url: str, scope: str) -> str:
    """Name of the dependency cache for `repo_url` as used by `scope` (a user name)."""
    digest = hashlib.sha256(f"{scope} {repo_url.lower()}".encode()).hexdigest()[:20]
    return f"thinair-cache-{digest}"


def dir_to_tar(path: Path, max_bytes: int = MAX_UPLOAD_BYTES) -> bytes:
    """Pack a local directory for upload. Files are owned by the sandbox user; symlinks and
    junk directories (node_modules, .venv, ...) are skipped."""
    path = path.resolve()
    if not path.is_dir():
        raise PrepareError("bad_path", f"{path} is not a directory")
    buf = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for f in sorted(path.rglob("*")):
            rel = f.relative_to(path)
            if SKIP_DIRS & set(rel.parts) or f.is_symlink() or not (f.is_file() or f.is_dir()):
                continue
            total += f.stat().st_size if f.is_file() else 0
            if total > max_bytes:
                raise PrepareError("too_large", f"Directory exceeds {max_bytes // 1024**2} MB")

            def _own(ti: tarfile.TarInfo) -> tarfile.TarInfo:
                ti.uid = ti.gid = SANDBOX_UID
                ti.uname = ti.gname = ""
                return ti

            tar.add(f, arcname=rel.as_posix(), recursive=False, filter=_own)
    return buf.getvalue()


async def ensure_image(mgr: SandboxManager, stack: str, log: LogFn) -> str:
    tag = BUILDABLE_IMAGES[stack]
    if not await asyncio.to_thread(mgr.image_exists, tag):
        log(f"[thinair] building sandbox image {tag} (first use only; can take minutes)")
        await asyncio.to_thread(mgr.build_image, tag, IMAGES_DIR / f"{stack}.Dockerfile")
    return tag


def _spec(
    job_id: str, volume: str, image: str, command: list[str], ro: bool = False, **kw
) -> SandboxSpec:
    kw.setdefault("mounts", [VolumeMount(volume=volume, path="/workspace", read_only=ro)])
    return SandboxSpec(image=image, command=command, job_id=job_id, **kw)


async def _read_only(
    mgr, job_id, volume, command: list[str], image: str = PYTHON_IMAGE
) -> tuple[int | None, list[str]]:
    res, lines = await mgr.run_capture(
        _spec(
            job_id,
            volume,
            image,
            command,
            ro=True,
            cpus=0.5,
            memory_bytes=128 * 1024**2,
            timeout_s=30,
            env={"HOME": "/tmp"},  # noqa: S108
        )
    )
    return res.exit_code, lines


async def _list_names(mgr, job_id, volume, subdir: str = ".") -> set[str]:
    code, lines = await _read_only(mgr, job_id, volume, ["ls", "-1A", "--", f"/workspace/{subdir}"])
    return set(lines) if code == 0 else set()


async def _find_manifests(mgr, job_id, volume) -> list[str]:
    """Project files up to three levels down (paths relative to the repo root), in one run."""
    names: list[str] = []
    for i, name in enumerate(MANIFESTS):
        names += (["-o"] if i else []) + ["-name", name]
    code, lines = await _read_only(
        mgr,
        job_id,
        volume,
        ["find", "/workspace", "-maxdepth", "3", "-type", "f", "(", *names, ")"],
    )
    prefix = "/workspace/"
    return [ln[len(prefix) :] for ln in lines if code == 0 and ln.startswith(prefix)]


async def _read_text(mgr, job_id, volume, rel: str) -> str | None:
    code, lines = await _read_only(mgr, job_id, volume, ["cat", "--", f"/workspace/{rel}"])
    return "\n".join(lines) if code == 0 else None


class StepLine(str):
    """A log line that also starts a step of the job, for the progress list on the phone."""

    step: str

    def __new__(cls, step: str, line: str) -> "StepLine":
        self = super().__new__(cls, line)
        self.step = step
        return self


async def prepare_workspace(
    mgr: SandboxManager,
    source: GitSource | DirSource,
    job_id: str,
    log: LogFn,
    *,
    github_auth: "bool | GitHubAccess" = True,
    cache_scope: str | None = None,
    before_install=None,  # noqa: ANN001
) -> PreparedProject:
    """Create the workspace volume and run clone/upload, detection and install.

    `github_auth=False` clones anonymously even if GitHub access is configured (members' jobs
    without the setting). True means "may use the server's GitHub connection": the GitHub App
    if one covers the repository, else THINAIR_GITHUB_TOKEN. A `GitHubAccess` is accepted too.
    `cache_scope` (a user name) turns on the dependency cache for GitHub sources.
    `before_install(volume)` runs after the project's configuration has been read, before the
    install step.
    On any failure the volume is removed and a `PrepareError` is raised.
    """
    if isinstance(source, GitSource):
        source.validate()
    volume = workspace_volume(job_id)
    try:
        await ensure_image(mgr, "python", log)  # also used for clone / inspection
        await asyncio.to_thread(mgr.create_volume, volume, job_id)
        commit = await _load_source(mgr, source, job_id, volume, log, github_auth)

        names = await _list_names(mgr, job_id, volume)
        cfg_text = (
            await _read_text(mgr, job_id, volume, "thinair.yaml")
            if "thinair.yaml" in names
            else None
        )
        config = parse_project_config(cfg_text)
        if config.workdir == "." and config.stack == "auto" and detect_stack(names) is None:
            # Nothing in the top folder: the project may live in a subfolder (a monorepo).
            sub, note = choose_workdir(await _find_manifests(mgr, job_id, volume))
            if sub:
                said = f" ({note})" if note else ""
                log(f"[thinair] no project in the top folder; using {sub}/{said}")
                config = config.model_copy(update={"workdir": sub})
        if config.workdir != ".":
            names = await _list_names(mgr, job_id, volume, config.workdir)
        resolved = resolve_project(names, config)
        said = f"[thinair] detected {resolved.stack} project; install: {resolved.install}"
        log(StepLine("install", said))

        await ensure_image(mgr, resolved.stack, log)
        cache = None
        if cache_scope and isinstance(source, GitSource) and get_settings().dependency_cache:
            cache = cache_volume(source.url, cache_scope)
            labels = {CACHE_LABEL: "true", "thinair.cache.scope": cache_scope[:63]}
            await asyncio.to_thread(mgr.ensure_persistent_volume, cache, labels)
        if before_install is not None:
            await before_install(volume)
        await _install(mgr, job_id, volume, resolved, log, cache)
        return PreparedProject(volume=volume, resolved=resolved, commit_sha=commit)
    except ProjectConfigError as e:
        await asyncio.to_thread(mgr.remove_volume, volume)
        raise PrepareError("config_invalid", str(e)) from e
    except SandboxError as e:
        await asyncio.to_thread(mgr.remove_volume, volume)
        raise PrepareError("sandbox_error", str(e)) from e
    except BaseException:
        await asyncio.to_thread(mgr.remove_volume, volume)
        raise


async def _load_source(mgr, source, job_id, volume, log, github_auth=True) -> str | None:
    if isinstance(source, DirSource):
        log(f"[thinair] importing {source.path}")
        data = await asyncio.to_thread(dir_to_tar, source.path)
        await asyncio.to_thread(mgr.put_tar, volume, PYTHON_IMAGE, data, job_id)
        return None

    access = github_auth if isinstance(github_auth, GitHubAccess) else GitHubAccess()
    try:
        cred = await access.token_for(source.url, "clone") if github_auth else None
    except GitHubTokenError as e:
        raise PrepareError("bad_github_token", str(e)) from None
    token = cred.token if cred else None
    if cred is None:
        how = ""
    elif cred.source == "app":
        how = " (with a one-hour key from Thinair's GitHub App, for this repository only)"
    else:
        how = " (with the GitHub token)"
    log(StepLine("copy", f"[thinair] cloning {source.url}{how}"))
    try:
        await ensure_image(mgr, "git", log)
        tail: list[str] = []
        spec = clone_spec(job_id, volume, source, token)
        res = await mgr.run(spec, lambda ln: (tail.append(ln), log(ln)))
        if res.exit_code == 0 and source.commit:
            # The branch may have moved since: go back to the commit the earlier task used.
            for args in (
                ["fetch", "-q", "--depth", str(CLONE_DEPTH), "--no-tags", "origin", source.commit],
                ["checkout", "-q", "--detach", source.commit],
            ):
                step = _git_spec(job_id, volume, args, token)
                res = await mgr.run(step, lambda ln: (tail.append(ln), log(ln)))
                if res.exit_code != 0:
                    break
    finally:
        if cred is not None:  # the key's work is done: invalidate it now, don't wait an hour
            await asyncio.shield(cred.arevoke())
    if res.exit_code != 0:
        raise PrepareError(
            "clone_failed",
            "Could not clone the repository. "
            f"{_clone_hint(cred, bool(github_auth), access)} Last output: " + " | ".join(tail[-3:]),
        )
    code, lines = await _read_only(mgr, job_id, volume, ["rev-parse", "HEAD"], image=GIT_IMAGE)
    return lines[0] if code == 0 and lines else None


def _clone_hint(cred, allowed: bool, access: GitHubAccess) -> str:  # noqa: ANN001
    if cred is not None and cred.source == "app":
        return (
            "Thinair's GitHub App could not read it. Check the URL, and that the app is "
            "installed on this repository (Connect GitHub > Change repositories)."
        )
    if cred is not None:
        return (
            "Check the URL, and that THINAIR_GITHUB_TOKEN has read access to this "
            "repository and has not expired."
        )
    if not allowed:
        return (
            "It may not exist, or it may be private: only admins' jobs may use the "
            "server's GitHub connection."
        )
    if access.app_connected():
        why = f" ({access.note})" if access.note and access.note != "not_installed" else ""
        return (
            "It may not exist, or it may be private and not added to Thinair's GitHub App"
            f"{why}. Add it under Connect GitHub > Change repositories."
        )
    return (
        "It may not exist, or it may be private: connect GitHub (Connect GitHub in the app) "
        "or set THINAIR_GITHUB_TOKEN to clone private repositories."
    )


def clone_spec(job_id: str, volume: str, source: GitSource, token: str | None) -> SandboxSpec:
    """The clone sandbox."""
    clone = ["clone", "--depth", str(CLONE_DEPTH), "--single-branch"]
    if source.ref:
        clone += ["--branch", source.ref]
    clone += ["--", source.url, "."]
    return _git_spec(job_id, volume, clone, token)


def _git_spec(job_id: str, volume: str, args: list[str], token: str | None) -> SandboxSpec:
    """A networked git sandbox. With a token, git reads it from env (never argv or .git/config)
    and it is masked in the output."""
    # The image's entrypoint is `git`, so the command holds only git's arguments.
    command = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never", *args]
    env = {"HOME": "/tmp", "GIT_TERMINAL_PROMPT": "0"}  # noqa: S108
    redact: list[str] = []
    if token:
        auth_env, redact = git_auth_env(token)
        env.update(auth_env)
    return _spec(
        job_id,
        volume,
        GIT_IMAGE,
        command,
        network=True,
        cpus=1,
        memory_bytes=512 * 1024**2,
        timeout_s=300,
        env=env,
        redact=redact,
    )


def mirror_env() -> dict[str, str]:
    """Package-mirror settings for the install phase only (never for test runs)."""
    s = get_settings()
    env: dict[str, str] = {}
    for value, var in ((s.pip_index_url, "PIP_INDEX_URL"), (s.npm_registry, "npm_config_registry")):
        if value:
            if not value.startswith(("https://", "http://")):
                raise PrepareError("bad_mirror", f"{var} mirror must be an http(s) URL")
            env[var] = value
    return env


async def _install(
    mgr, job_id, volume, resolved: ResolvedProject, log: LogFn, cache: str | None = None
) -> None:
    cfg: ProjectConfig = resolved.config
    tail: list[str] = []
    env = {**resolved.env, **mirror_env()}
    extra: dict = {}
    if cache:
        env.update(CACHE_ENV)
        extra["mounts"] = [
            VolumeMount(volume=volume, path="/workspace"),
            VolumeMount(volume=cache, path="/cache"),
        ]
        log("[thinair] using this project's dependency cache")
    res = await mgr.run(
        _spec(
            job_id,
            volume,
            resolved.image,
            ["sh", "-c", resolved.install],
            workdir=resolved.workdir,
            env=env,
            network=cfg.network.install,
            tmp_noexec=False,
            tmpfs_tmp_bytes=512 * 1024**2,
            cpus=2,
            memory_bytes=2 * 1024**3,
            pids_limit=512,
            timeout_s=cfg.timeouts.install_s,
            **extra,
        ),
        lambda ln: (tail.append(ln), log(ln)),
    )
    if res.exit_code != 0:
        why = (
            "ran out of memory (2 GB install limit)"
            if res.oom_killed
            else f"timed out after {cfg.timeouts.install_s}s"
            if res.timed_out
            else f"exited with code {res.exit_code}"
        )
        raise PrepareError(
            "install_failed",
            f"The install step failed: it {why}. Command: {resolved.install!r}. "
            "Set `install:` in thinair.yaml to fix it. Last output: " + " | ".join(tail[-3:]),
        )
