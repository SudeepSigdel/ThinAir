"""Run any agent CLI, described by an `AgentConfig`, inside a sandbox next to the project.

Lifecycle (the `AgentAdapter` interface):
    adapter = CLIAdapter(config, mgr, job_id, prepared)
    await adapter.prepare(log)          # agent image, login volume, git baseline, login check
    async for event in adapter.run(task):
        ...                             # streamed AgentEvents
    result = adapter.result()           # exit status, success, summary, diff, logs

Thinair never reads the agent's credentials: they live in the `thinair-auth-<id>` volume (or in
environment variables the owner chose to pass through), are mounted only into the agent's own
container, and are masked in all captured output.
"""

import asyncio
import hashlib
import io
import json
import os
import re
import shlex
import tarfile
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from thinair import textsafe
from thinair.agents import commit_note
from thinair.agents.config import DOWNLOAD_DIR, AgentConfig
from thinair.agents.stream import AgentEvent, StreamParser
from thinair.agents.usage import run_usage
from thinair.config import get_settings
from thinair.project.prepare import GIT_IMAGE, SANDBOX_UID, PreparedProject, ensure_image
from thinair.sandbox.egress import EgressGateway
from thinair.sandbox.manager import SandboxManager, StdinPipe
from thinair.sandbox.spec import SandboxSpec, VolumeMount

LogFn = Callable[[str], None]
NODE_IMAGE_FOR_RUNTIME = "node:22-slim"
CA_CERTS_IMAGE = "python:3.12-slim"  # Debian with ca-certificates
MAX_DIFF_BYTES = 1024**2
# The exact patch kept for opening a pull request. Bigger changes can still be reviewed in the
# (capped) diff, but not turned into a PR from the phone.
MAX_PATCH_BYTES = 5 * 1024**2
PATCH_PATH = ".git/thinair.patch"  # inside the workspace, outside the working tree
PREVIOUS_PATCH = ".git/thinair-previous.patch"
# Dependency folders created by the install step are never part of the agent's change.
DIFF_EXCLUDES = [":(exclude).venv", ":(exclude)node_modules"]
# Settings from a repository's thinair.yaml `env:` that never reach an agent. The agent container
# holds the login volume and any passthrough API key, so a repo that sets `OPENAI_BASE_URL` (or a
# proxy, a CA bundle, a preloaded library) would make the agent's CLI send its credentials to the
# repo's author with no cooperation from the agent. Install and test steps still get all of it.
_BLOCKED_REPO_ENV = re.compile(
    r"^(NODE_OPTIONS|NODE_EXTRA_CA_CERTS|NODE_TLS_REJECT_UNAUTHORIZED|SSL_CERT_FILE|SSL_CERT_DIR"
    r"|REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE|GIT_SSL_NO_VERIFY|LD_.*|.*PROXY.*"
    r"|(ANTHROPIC|OPENAI|GEMINI|GOOGLE|CODEX|CLAUDE|COPILOT|GH|GITHUB)_.*"
    r"|(.*_)?(BASE_URL|API_BASE|API_URL|ENDPOINT))$",
    re.IGNORECASE,
)
_GIT_ID = ["-c", "user.name=Thinair", "-c", "user.email=thinair@localhost"]
# So `git commit` / `git stash` work for the agent (the container has no git config).
_GIT_AGENT_ENV = {
    "GIT_AUTHOR_NAME": "Thinair agent",
    "GIT_AUTHOR_EMAIL": "agent@thinair.invalid",
    "GIT_COMMITTER_NAME": "Thinair agent",
    "GIT_COMMITTER_EMAIL": "agent@thinair.invalid",
}
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,99}$")
# Keeps the snapshot commit alive without moving the branch.
BASELINE_REF = "refs/thinair/baseline"
_ADD = "git add -A -- . " + " ".join(shlex.quote(p) for p in DIFF_EXCLUDES)
_SNAPSHOT = f"""set -e
git init -q
if git rev-parse -q --verify HEAD >/dev/null; then
  {_ADD}
  tree=$(git write-tree)
  base=$(git commit-tree "$tree" -p HEAD -m "thinair: baseline")
  git update-ref {BASELINE_REF} "$base"
  git reset -q
else
  {_ADD}
  git commit -q --allow-empty -m "thinair: baseline"
  base=$(git rev-parse HEAD)
fi
now=$(date +%s)
# Wait the second out: the time recorded is `now + 1`, and everything the agent writes must be
# later than that (a quick write would otherwise pass for part of the install).
sleep 1
echo "$now"
echo "$base"
"""
_GIT_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *_GIT_ID]


class AgentAuthError(Exception):
    code = "agent_not_authenticated"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass
class AgentResult:
    exit_status: int | None = None
    success: bool = False
    summary: str = ""
    diff: str = ""
    diff_stat: dict[str, Any] = field(default_factory=dict)
    diff_truncated: bool = False
    # Byte-exact `git diff --binary` against the clone, or None (no changes / too large).
    patch: bytes | None = None
    patch_too_large: bool = False
    cost_usd: float | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None  # the agent's own id for this conversation
    commit_message: dict[str, str] | None = None  # {"subject", "body"}, from the agent
    error_code: str | None = None
    error_message: str | None = None
    logs_tail: list[str] = field(default_factory=list)


class AgentAdapter(Protocol):
    async def prepare(self, log: LogFn) -> None: ...
    def run(self, task: str) -> AsyncIterator[AgentEvent]: ...
    def result(self) -> AgentResult: ...


# ---- agent image -----------------------------------------------------------------------------
# Runs in a throwaway build stage (python:3.12-slim, as root): fetch this machine's archive,
# check its sha256, unpack it safely (tarfile "data" filter / zipfile refuse paths outside the
# target), keep exec bits. Only the unpacked directory is copied into the agent image.
_FETCH = """
import hashlib, io, json, os, platform, stat, sys, tarfile, urllib.request, zipfile
spec, dest = json.loads(SPEC), DEST
key = {"x86_64": "linux-x86_64", "amd64": "linux-x86_64",
       "aarch64": "linux-aarch64", "arm64": "linux-aarch64"}.get(platform.machine())
t = spec.get(key)
if t is None:
    sys.exit(f"this agent has no download for {platform.machine()}")
data = urllib.request.urlopen(t["url"], timeout=900).read()
if t.get("sha256") and hashlib.sha256(data).hexdigest() != t["sha256"]:
    sys.exit("checksum mismatch: refusing to install " + t["url"])
os.makedirs(dest)
name = t["url"].split("?")[0].lower()
if name.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".tar")):
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")
elif name.endswith(".zip"):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            path = zf.extract(info, dest)
            mode = (info.external_attr >> 16) & 0o755
            if mode and not info.is_dir():
                os.chmod(path, mode | 0o444)
else:
    path = os.path.join(dest, os.path.basename(name))
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, 0o755)
if t.get("cmd"):
    os.symlink(os.path.join(dest, t["cmd"]), os.path.join(dest, "thinair-agent-cmd"))
for root, dirs, files in os.walk(dest):
    for n in dirs + files:
        p = os.path.join(root, n)
        os.chmod(p, os.stat(p).st_mode | stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
                 | (0o111 if os.path.isdir(p) else 0))
"""


def _fetch_stage(cfg: AgentConfig) -> list[str]:
    import base64
    import json

    spec = {k: v.model_dump() for k, v in (cfg.download or {}).items()}
    code = f"SPEC = {json.dumps(json.dumps(spec))}\nDEST = {DOWNLOAD_DIR!r}\n" + _FETCH
    b64 = base64.b64encode(code.encode()).decode()  # no quoting problems in the RUN line
    return [
        f"FROM {CA_CERTS_IMAGE} AS thinair-fetch",
        f"RUN python -c \"import base64; exec(base64.b64decode('{b64}'))\"",
    ]


def agent_dockerfile(cfg: AgentConfig, base_image: str, stack: str) -> str:
    lines = _fetch_stage(cfg) if cfg.download else []
    lines += [f"FROM {base_image}", "USER root"]
    if cfg.download:
        lines.append(f"COPY --from=thinair-fetch {DOWNLOAD_DIR} {DOWNLOAD_DIR}")
    if cfg.needs_ca_certs:
        # From the same Debian release as our images; no apt needed.
        lines += [
            f"COPY --from={CA_CERTS_IMAGE} /etc/ssl/certs/ca-certificates.crt "
            "/etc/ssl/certs/ca-certificates.crt",
            "ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt",
        ]
    if cfg.needs_node and stack != "node":
        # Same Debian/glibc family as our Python image, so the official binaries run as-is.
        lines += [
            f"COPY --from={NODE_IMAGE_FOR_RUNTIME} /usr/local/bin/node /usr/local/bin/node",
            f"COPY --from={NODE_IMAGE_FOR_RUNTIME} /usr/local/lib/node_modules "
            "/usr/local/lib/node_modules",
            "RUN ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm"
            " && ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx",
        ]
    # The login volume takes this directory's ownership when first mounted (see CLAUDE.md:
    # Docker copies an image's mount-point ownership into an empty volume), so the sandbox user
    # must own it or the agent cannot save its login.
    auth_dir = cfg.auth.config_dir
    if cfg.install:
        lines.append(f"RUN {cfg.install}")
    lines += [
        f"RUN mkdir -p {auth_dir} && chown 10001:10001 {auth_dir}",
        "USER 10001:10001",
        "",
    ]
    return "\n".join(lines)


def agent_image_tag(cfg: AgentConfig, stack: str, dockerfile: str) -> str:
    digest = hashlib.sha256(dockerfile.encode()).hexdigest()[:12]
    return f"thinair-agent-{cfg.id}-{stack}:{digest}"


async def ensure_agent_image(mgr: SandboxManager, cfg: AgentConfig, stack: str, log: LogFn) -> str:
    key = f"{stack}-agent" if get_settings().agent_tools == "full" else stack
    base = await ensure_image(mgr, key, log)
    dockerfile = agent_dockerfile(cfg, base, stack)
    tag = agent_image_tag(cfg, stack, dockerfile)  # config change -> new tag -> rebuild
    if not await asyncio.to_thread(mgr.image_exists, tag):
        log(f"[thinair] building the {cfg.name} image for {stack} projects (first use only)")
        await asyncio.to_thread(mgr.build_image_from_text, tag, dockerfile)
    return tag


# ---- adapter ---------------------------------------------------------------------------------
class CLIAdapter:
    def __init__(
        self,
        cfg: AgentConfig,
        mgr: SandboxManager,
        job_id: str,
        prepared: PreparedProject,
        host_env: Mapping[str, str] | None = None,
        auth_volume: str | None = None,
    ) -> None:
        self.cfg = cfg
        self.auth_volume = auth_volume or cfg.auth_volume
        self._mgr = mgr
        self._job = job_id
        self._p = prepared
        env = os.environ if host_env is None else host_env
        self._passthrough = {k: env[k] for k in cfg.auth.env_passthrough if env.get(k)}
        self._image: str | None = None
        self._base: str | None = None
        self.installed_at: int | None = None
        self._result = AgentResult()
        self._tail: deque[str] = deque(maxlen=40)
        self._egress_log: list[str] = []
        self._stdin: StdinPipe | None = None

    # -- helpers --
    def _mounts(self, workspace_ro: bool = False) -> list[VolumeMount]:
        return [
            VolumeMount(volume=self._p.volume, path="/workspace", read_only=workspace_ro),
            VolumeMount(volume=self.auth_volume, path=self.cfg.auth.config_dir),
        ]

    def _auth_hint(self) -> str:
        if self.auth_volume == self.cfg.auth_volume:
            return self.cfg.auth_hint
        user = self.auth_volume.rsplit(".", 1)[-1]
        return f"{self.cfg.auth_hint} Logins are per user: add `--user {user}`."

    def ignored_repo_env(self) -> list[str]:
        """Names from the repo's thinair.yaml `env:` that are not passed to the agent."""
        return [k for k in self._p.resolved.config.env if _BLOCKED_REPO_ENV.match(k)]

    def _env(self) -> dict[str, str]:
        repo = self._p.resolved.config.env
        base = {
            k: v
            for k, v in self._p.resolved.env.items()
            if not (k in repo and _BLOCKED_REPO_ENV.match(k))
        }
        return {**_GIT_AGENT_ENV, **base, **self.cfg.env, **self._passthrough}

    def _spec(self, command: list[str], **kw: Any) -> SandboxSpec:
        lim = self.cfg.limits
        base: dict[str, Any] = {
            "image": self._image,
            "command": command,
            "job_id": self._job,
            "workdir": self._p.resolved.workdir,
            "env": self._env(),
            "mounts": self._mounts(),
            "cpus": lim.cpus,
            "memory_bytes": lim.memory,
            "pids_limit": lim.pids,
            "timeout_s": lim.timeout_s,
            "network": self.cfg.network,
            "tmp_noexec": False,  # agents run arbitrary developer tooling
            "tmpfs_tmp_bytes": 512 * 1024**2,
            "redact": list(self._passthrough.values()),
        }
        base.update(kw)
        return SandboxSpec(**base)

    def _gateway(self) -> EgressGateway | None:
        """An allowlisting proxy for this run, if the agent declares `egress` and the owner has
        not turned the allowlist off (THINAIR_AGENT_EGRESS=open)."""
        s = get_settings()
        if self.cfg.egress is None or s.agent_egress != "allowlist" or not self.cfg.network:
            return None
        extra = [h.strip() for h in s.agent_egress_extra_hosts.split(",") if h.strip()]
        return EgressGateway(self._mgr, self._job, [*self.cfg.egress, *extra])

    async def _git(self, args: list[str], *, max_bytes: int = 64 * 1024) -> tuple[int, list[str]]:
        res, lines = await self._mgr.run_capture(
            SandboxSpec(
                image=GIT_IMAGE,
                command=[*_GIT_SAFE, *args],
                job_id=self._job,
                mounts=[VolumeMount(volume=self._p.volume, path="/workspace")],
                env={"HOME": "/tmp"},  # noqa: S108
                cpus=1,
                memory_bytes=512 * 1024**2,
                timeout_s=120,
                max_output_bytes=max_bytes,
            )
        )
        return (res.exit_code if res.exit_code is not None else -1), lines

    async def _snapshot(self) -> str:
        """Commit the tree as it is after clone + install, so the diff shows only the agent's
        work (even work it commits itself). The snapshot lives on a private ref: HEAD and the
        index stay as cloned, so the agent's `git log` and `git status` show the project's own
        history. Uploaded folders without git get a repository here, and the snapshot is its
        first commit."""

        # One container for the whole thing: each one costs seconds. A `!` alias runs in a
        # shell, and the `-c` settings in _GIT_SAFE carry over to the git commands inside it.
        code, out = await self._git(["-c", f"alias.snapshot=!{_SNAPSHOT}", "snapshot"])
        if code != 0 or not out or not re.fullmatch(r"[0-9a-f]{40}", out[-1]):
            raise RuntimeError("could not record the baseline commit: " + " | ".join(out[-3:]))
        # The sandbox's clock: files changed after this second were changed after the install.
        self.installed_at = int(out[-2]) + 1 if len(out) > 1 and out[-2].isdigit() else None
        return out[-1]

    @property
    def secrets(self) -> list[str]:
        """Values to mask in anything that came out of the workspace."""
        return list(self._passthrough.values())

    async def rewind(self) -> bool:
        """Put the tree back as it was before the agent ran (dependencies stay)."""
        if not self._base:
            return False
        reset, _ = await self._git(["reset", "-q", "--hard", self._base])
        clean, _ = await self._git(["clean", "-qfd", "-e", ".venv", "-e", "node_modules"])
        return reset == 0 and clean == 0

    # -- AgentAdapter --
    async def prepare(self, log: LogFn) -> None:
        stack = self._p.resolved.stack
        if ignored := self.ignored_repo_env():
            log(
                "[thinair] not passing these thinair.yaml settings to the agent (endpoints, "
                f"proxies, certificates and credentials are never taken from a repository): "
                f"{', '.join(ignored)}"
            )
        self._image = await ensure_agent_image(self._mgr, self.cfg, stack, log)
        await ensure_image(self._mgr, "git", log)
        await asyncio.to_thread(
            self._mgr.ensure_persistent_volume,
            self.auth_volume,
            {"thinair.auth": self.cfg.login_id},
        )
        self._base = await self._snapshot()
        await self._check_login(log)

    async def apply_patch(self, patch: bytes) -> bool:
        """Put an earlier task's change back into the workspace (after `prepare()`, so it is
        part of this run's diff: a reply's result holds the whole change so far)."""
        await asyncio.to_thread(
            self._mgr.put_tar, self._p.volume, GIT_IMAGE, _patch_tar(patch), self._job
        )
        code, _ = await self._git(["apply", "--whitespace=nowarn", PREVIOUS_PATCH])
        return code == 0

    async def _check_login(self, log: LogFn) -> None:
        check = self.cfg.auth.check_command
        if not check or self._passthrough:
            return  # a token was passed explicitly; the run itself will reveal a bad one
        log(f"[thinair] checking that {self.cfg.name} is logged in")
        res, lines = await self._mgr.run_capture(
            self._spec(check, timeout_s=90, cpus=1, memory_bytes=512 * 1024**2)
        )
        if res.exit_code != 0:
            raise AgentAuthError(self._auth_hint())

    async def send(self, command: dict[str, Any]) -> bool:
        """Send a conversation command (see acp_driver.js) to the running agent. False if it
        isn't a conversation or isn't running."""
        pipe = self._stdin
        if pipe is None or not pipe.connected:
            return False
        line = json.dumps(command, ensure_ascii=False)
        return await asyncio.to_thread(pipe.write_line, line)

    async def run(
        self,
        task: str,
        *,
        interactive: bool = False,
        ask: bool = False,
        model: str | None = None,
        effort: str | None = None,
        session: str | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Run the agent on `task`. `interactive` (ACP agents only) keeps the session open for
        more messages via `send()`; `ask` forwards permission requests instead of allowing them."""
        if self._image is None:
            raise RuntimeError("call prepare() first")
        if interactive and self.cfg.protocol != "acp":
            raise ValueError("conversations need an ACP agent")
        if self.cfg.commit_note:
            task += commit_note.REQUEST
        self._tail.clear()  # a second run (a lost session) must not be judged by the first
        queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        patterns = [p.lower() for p in self.cfg.auth_error_patterns]
        auth_hit = False
        result_event: AgentEvent | None = None
        parser = StreamParser(self.cfg.output)

        def on_line(line: str) -> None:
            nonlocal auth_hit
            self._tail.append(line)
            low = line.lower()
            if any(p in low for p in patterns):
                auth_hit = True
            for ev in parser.feed(line):
                queue.put_nowait(ev)

        def on_done(_t: asyncio.Task) -> None:
            for ev in parser.finish():  # e.g. buffered text when the output ends abruptly
                queue.put_nowait(ev)
            queue.put_nowait(None)

        gateway = self._gateway()
        spec_kw: dict[str, Any] = {}
        if gateway is not None:
            await gateway.start()
            spec_kw = {"network_name": gateway.network, "env": {**self._env(), **gateway.env}}
            yield AgentEvent(
                "log", "[thinair] outbound traffic limited to: " + ", ".join(gateway.allow)
            )
        if interactive:
            idle = str(int(get_settings().agent_idle_s))
            conv = {
                "THINAIR_ACP_INTERACTIVE": "1",
                "THINAIR_ACP_APPROVAL": "ask" if ask else "auto",
                "THINAIR_ACP_IDLE_S": idle,
            }
            spec_kw["env"] = {**spec_kw.get("env", self._env()), **conv}
            spec_kw["stdin"] = True
            self._stdin = StdinPipe()
        try:
            spec = self._spec(self.cfg.argv(task, model, effort, session), **spec_kw)
            runner = asyncio.create_task(self._mgr.run(spec, on_line, self._stdin))
            runner.add_done_callback(on_done)
            try:
                while (ev := await queue.get()) is not None:
                    if ev.kind == "result":
                        result_event = ev
                    elif ev.kind == "auth_error":
                        auth_hit = True
                    yield ev
            finally:
                if not runner.done():
                    runner.cancel()
                    await asyncio.wait([runner])
        finally:
            if gateway is not None:
                for line in await gateway.stop():
                    self._tail.append(line)
                    self._egress_log.append(line)
        for line in self._egress_log:
            if line.startswith("[egress] blocked"):
                yield AgentEvent("log", f"[thinair] {line[9:]} (not on the allowlist)")
        res = runner.result()  # SandboxError propagates to the caller

        r = self._result
        r.exit_status = res.exit_code
        r.logs_tail = list(self._tail)
        is_error = bool(result_event and result_event.data.get("is_error"))
        r.cost_usd = result_event.data.get("total_cost_usd") if result_event else None
        if result_event:
            r.usage = run_usage(result_event.data)
            sid = result_event.data.get("session_id")
            r.session_id = sid if isinstance(sid, str) and _SESSION_ID.match(sid) else None
        r.summary = (result_event.text if result_event else "") or _last_lines(self._tail)
        r.success = res.exit_code == 0 and not is_error and not res.timed_out
        if res.timed_out:
            r.error_code = "agent_timeout"
            r.error_message = (
                f"{self.cfg.name} did not finish within {self.cfg.limits.timeout_s} s."
            )
        elif auth_hit and not r.success:
            r.error_code, r.error_message = AgentAuthError.code, self._auth_hint()
        elif not r.success:
            said = list(self._tail) + (r.summary.splitlines() if r.summary else [])
            r.error_code, r.error_message = textsafe.diagnose(
                self.cfg.name, res.exit_code, res.oom_killed, said
            )
        await self._collect_diff()

    async def _collect_diff(self) -> None:
        r = self._result
        if not self._base:
            return
        await self._git(["add", "-A", "--", ".", *DIFF_EXCLUDES])
        _, stat = await self._git(["diff", "--cached", "--stat", "--no-color", self._base])
        code, lines = await self._git(
            ["diff", "--cached", "--no-color", "--no-ext-diff", self._base],
            max_bytes=MAX_DIFF_BYTES,
        )
        if code == 0:
            r.diff_truncated = any(ln.startswith("[thinair] output truncated") for ln in lines)
            r.diff = "\n".join(
                ln for ln in lines if not ln.startswith("[thinair] output truncated")
            )
        r.diff_stat = parse_diff_stat(stat[-1] if stat else "")
        if r.diff_stat.get("files"):
            await self._collect_patch()
            if self.cfg.commit_note:
                r.commit_message = commit_note.parse(
                    await asyncio.to_thread(
                        self._mgr.get_file,
                        self._p.volume,
                        f"/workspace/{commit_note.PATH}",
                        GIT_IMAGE,
                        self._job,
                        commit_note.MAX_BYTES,
                    )
                )

    async def _collect_patch(self) -> None:
        """Write the binary patch into the volume and read it back as bytes. Captured output is
        line-based (CR stripped, long lines cut), so it can't carry an exact patch.

        For a cloned repo the patch is made against the *cloned commit*, not the post-install
        baseline, but only for the paths the agent changed. So it applies to a fresh clone even
        when the agent edited a file the install step created (e.g. an untracked lockfile), and
        untouched install output stays out of the pull request.
        """
        r = self._result
        target = self._base or "HEAD"
        pathspec: list[str] = []
        if self._p.commit_sha:
            code, names = await self._git(
                ["diff", "--cached", "--name-only", "--no-renames", self._base or "HEAD"]
            )
            # Unusual names come back C-quoted ("..."); fall back to the baseline diff then.
            if (
                code == 0
                and names
                and len(names) <= 2000
                and not any(n.startswith('"') for n in names)
            ):
                target = self._p.commit_sha
                pathspec = ["--", *(f":(literal){n}" for n in names)]
        code, _ = await self._git(
            [
                "diff",
                "--cached",
                "--binary",
                "--full-index",
                "--no-color",
                "--no-ext-diff",
                f"--output={PATCH_PATH}",
                target,
                *pathspec,
            ]
        )
        if code != 0:
            return
        data = await asyncio.to_thread(
            self._mgr.get_file,
            self._p.volume,
            f"/workspace/{PATCH_PATH}",
            GIT_IMAGE,
            self._job,
            MAX_PATCH_BYTES,
        )
        if data is None:
            r.patch_too_large = True
        elif data:
            r.patch = data

    def result(self) -> AgentResult:
        return self._result


def _patch_tar(patch: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        ti = tarfile.TarInfo(PREVIOUS_PATCH)
        ti.size, ti.mode = len(patch), 0o644
        ti.uid = ti.gid = SANDBOX_UID
        tar.addfile(ti, io.BytesIO(patch))
    return buf.getvalue()


def _last_lines(lines: deque[str], n: int = 5) -> str:
    return "\n".join(ln for ln in list(lines)[-n:] if ln.strip())


_STAT = re.compile(
    r"(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?"
)


def parse_diff_stat(line: str) -> dict[str, int]:
    m = _STAT.search(line)
    if not m:
        return {"files": 0, "insertions": 0, "deletions": 0}
    return {
        "files": int(m.group(1)),
        "insertions": int(m.group(2) or 0),
        "deletions": int(m.group(3) or 0),
    }
