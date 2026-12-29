"""Run one hardened container per call and always clean it up.

Hardening applied to every container (see `build_container_args`): non-root user, all Linux
capabilities dropped, no-new-privileges, read-only root filesystem, CPU/memory/pids limits,
swap disabled (memswap == memory, so OOM is not hidden), network off by default, and no
host mounts. The Docker socket is never exposed.

Cleanup: the container is removed in `finally`; cancellation kills it; the janitor
(`thinair.sandbox.janitor`) catches anything left behind by a crash.
"""

import asyncio
import contextlib
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import docker
import requests
from docker.errors import APIError, DockerException, ImageNotFound
from docker.models.containers import Container

from thinair.config import get_settings
from thinair.sandbox.spec import (
    LABEL_JOB,
    LABEL_MANAGED,
    SANDBOX_USER,
    SandboxError,
    SandboxResult,
    SandboxSpec,
)

LineCallback = Callable[[str], None]
STATS_GRACE_S = 0.2
MAX_LINE_CHARS = 8192
# Most of one unfinished line kept in memory (4 bytes per shown character, plus room for a secret).
MAX_LINE_BYTES = 64 * 1024


def build_container_args(spec: SandboxSpec) -> dict[str, Any]:
    """Translate a spec into docker-py `containers.create` kwargs (pure; unit-tested)."""
    return {
        "image": spec.image,
        "command": spec.command,
        "working_dir": spec.workdir,
        "environment": spec.env,
        "user": SANDBOX_USER,
        "labels": {LABEL_MANAGED: "true", LABEL_JOB: spec.job_id},
        "detach": True,
        "tty": spec.tty,
        "stdin_open": spec.stdin,
        "privileged": False,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "read_only": spec.read_only_rootfs,
        "tmpfs": {
            "/tmp": f"rw,{'noexec,' if spec.tmp_noexec else ''}nosuid,size={spec.tmpfs_tmp_bytes}"  # noqa: S108
        },
        "nano_cpus": int(spec.cpus * 1_000_000_000),
        "mem_limit": spec.memory_bytes,
        "memswap_limit": spec.memory_bytes,
        "pids_limit": spec.pids_limit,
        "network_mode": spec.network_name or ("bridge" if spec.network else "none"),
        "volumes": {
            m.volume: {"bind": m.path, "mode": "ro" if m.read_only else "rw"} for m in spec.mounts
        },
    }


class StdinPipe:
    """Send lines to a running sandbox's stdin (only for specs with `stdin=True`).

    `run()` connects it (Docker attach, stdin only) before the container starts, so nothing
    written is lost; `write_line` returns False when the container isn't running (yet/anymore).
    Works through docker-socket-proxy with the CONTAINERS + POST permissions Thinair already has.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sock: Any = None
        self._closed = False

    def _connect(self, container: Container) -> None:
        sock = container.attach_socket(params={"stdin": 1, "stream": 1})
        raw = getattr(sock, "_sock", sock)
        with self._lock:
            if self._closed:
                with contextlib.suppress(OSError):
                    raw.close()
                return
            self._sock = raw

    def write_line(self, text: str) -> bool:
        if "\n" in text or "\r" in text:
            raise ValueError("one line at a time")
        with self._lock:
            if self._sock is None or self._closed:
                return False
            try:
                self._sock.sendall(text.encode() + b"\n")
                return True
            except OSError:
                return False

    @property
    def connected(self) -> bool:
        return self._sock is not None and not self._closed

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._sock is not None:
                with contextlib.suppress(OSError):
                    self._sock.close()
            self._sock = None


class Terminal:
    """A running sandbox with a terminal (from `SandboxManager.open_terminal`).

    Docker attach with a TTY is one raw byte stream in each direction (no stdout/stderr
    framing). Connected before the container starts, so nothing printed is missed. A daemon
    thread does the blocking reads (socket timeouts are ignored by Docker Desktop's named pipe
    on Windows), so `read(timeout_s)` never hangs. Blocking calls: use them from a thread.
    `close()` kills and removes the container (idempotent).
    """

    def __init__(self, container: Container, sock: Any) -> None:
        self.container = container
        self._sock = sock
        self._lock = threading.Lock()
        self._closed = False
        self._chunks: queue.Queue[bytes] = queue.Queue()
        self._ended = False
        threading.Thread(target=self._pump, daemon=True, name="thinair-terminal").start()

    def _pump(self) -> None:
        try:
            while True:
                chunk = self._sock.recv(65536)
                if not chunk:
                    break
                self._chunks.put(chunk)
        except Exception:  # noqa: S110, BLE001 - socket closed or broken: the stream ended
            pass
        self._chunks.put(b"")

    def read(self, timeout_s: float = 1.0) -> bytes | None:
        """Up to 64 KiB of output; None if nothing arrived in time; b"" once the stream ended."""
        if self._ended:
            return b""
        try:
            chunk = self._chunks.get(timeout=timeout_s)
        except queue.Empty:
            return None
        if not chunk:
            self._ended = True
        return chunk

    def write(self, data: bytes) -> bool:
        with self._lock:
            if self._closed:
                return False
            try:
                self._sock.sendall(data)
                return True
            except OSError:
                return False

    def exit_code(self) -> int | None:
        """The process's exit code once it has stopped, else None."""
        try:
            self.container.reload()
        except (DockerException, requests.exceptions.RequestException):
            return None
        state = self.container.attrs.get("State", {})
        return None if state.get("Running") else state.get("ExitCode")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        with contextlib.suppress(OSError):
            self._sock.close()
        with contextlib.suppress(DockerException, requests.exceptions.RequestException):
            self.container.remove(force=True, v=True)


class _Handle:
    """Lets another thread/task abort a run, even before the container exists."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._container: Container | None = None
        self.aborted = False

    def attach(self, container: Container) -> None:
        with self._lock:
            self._container = container
            if self.aborted:
                self._kill()

    def abort(self) -> None:
        with self._lock:
            self.aborted = True
            self._kill()

    def _kill(self) -> None:
        if self._container is not None:
            with contextlib.suppress(DockerException):
                self._container.kill()


class SandboxManager:
    def __init__(self, client: docker.DockerClient | None = None) -> None:
        self._client = client
        self._host_cpus: int | None = None

    def host_cpus(self) -> int:
        """How many CPUs the Docker host offers (0 if unknown). Read once and cached.

        Docker refuses to create a container whose `--cpus` exceeds this ("range of CPUs is from
        0.01 to N"), so every limit is capped to it (see `fit`).
        """
        if self._host_cpus is None:
            try:
                self._host_cpus = max(0, int(self.client.info().get("NCPU") or 0))
            except (DockerException, requests.exceptions.RequestException, TypeError, ValueError):
                self._host_cpus = 0
        return self._host_cpus

    def fit(self, spec: SandboxSpec) -> SandboxSpec:
        """Cap the CPU limit at what the host has, so default limits (2 CPUs for installs and
        agents) also work on a 1-CPU VM. A limit is a ceiling, so nothing else changes."""
        host = self.host_cpus()
        if host and spec.cpus > host:
            return spec.model_copy(update={"cpus": float(host)})
        return spec

    @property
    def client(self) -> docker.DockerClient:
        if self._client is None:
            host = get_settings().docker_host
            try:
                self._client = docker.DockerClient(base_url=host) if host else docker.from_env()
            except DockerException as e:
                raise SandboxError(_docker_down_message(e)) from e
        return self._client

    # ---- volumes -------------------------------------------------------------------------
    def create_volume(self, name: str, job_id: str) -> None:
        self.client.volumes.create(name=name, labels={LABEL_MANAGED: "true", LABEL_JOB: job_id})

    def ensure_persistent_volume(self, name: str, labels: dict[str, str]) -> None:
        """Get or create a volume that must survive jobs (agent logins). It deliberately has no
        `thinair.managed` label, so the janitor never removes it."""
        try:
            self.client.volumes.get(name)
        except docker.errors.NotFound:
            self.client.volumes.create(name=name, labels=labels)

    # ---- networks and service containers (egress proxy) ---------------------------------
    def create_internal_network(self, name: str, job_id: str) -> None:
        """A network with no route out: its containers reach only each other."""
        self.client.networks.create(
            name, driver="bridge", internal=True, labels={LABEL_MANAGED: "true", LABEL_JOB: job_id}
        )

    def remove_network(self, name: str) -> None:
        with contextlib.suppress(docker.errors.NotFound):
            self.client.networks.get(name).remove()

    def start_service(
        self, spec: SandboxSpec, name: str, also_on: list[str] | None = None
    ) -> Container:
        """Start a long-running, hardened container (same limits as `run`) and return it.
        `also_on` connects it to more networks (e.g. "bridge" for a way out) before it starts."""
        args = build_container_args(self.fit(spec))
        try:
            c = self.client.containers.create(name=name, **args)
        except (APIError, requests.exceptions.RequestException) as e:
            raise SandboxError(f"Could not create {name}: {e}") from e
        try:
            for net in also_on or []:
                self.client.networks.get(net).connect(c)
            c.start()
        except (APIError, requests.exceptions.RequestException) as e:
            with contextlib.suppress(DockerException):
                c.remove(force=True)
            raise SandboxError(f"Could not start {name}: {e}") from e
        return c

    def stop_service(self, container: Container) -> list[str]:
        """Remove a service container and return its output lines."""
        lines: list[str] = []
        with contextlib.suppress(DockerException, requests.exceptions.RequestException):
            raw = container.logs(stdout=True, stderr=True)
            lines = raw.decode("utf-8", errors="replace").splitlines()[-500:]
        with contextlib.suppress(DockerException, requests.exceptions.RequestException):
            container.remove(force=True, v=True)
        return lines

    def build_image_from_text(self, tag: str, dockerfile: str) -> None:
        """Build from Dockerfile text with no build context (only FROM/RUN/COPY --from)."""
        import io

        try:
            self.client.images.build(
                fileobj=io.BytesIO(dockerfile.encode()), tag=tag, rm=True, forcerm=True
            )
        except (docker.errors.BuildError, APIError, requests.exceptions.RequestException) as e:
            raise SandboxError(f"Could not build image {tag}: {e}") from e

    def volumes_with_label(self, label: str) -> list[tuple[str, dict[str, str]]]:
        """(name, labels) of every volume carrying `label`."""
        vols = self.client.volumes.list(filters={"label": label})
        return [(v.name, v.attrs.get("Labels") or {}) for v in vols]

    def remove_volume(self, name: str) -> None:
        with contextlib.suppress(docker.errors.NotFound):
            self.client.volumes.get(name).remove(force=True)

    # ---- images and volume contents --------------------------------------------------------
    def image_exists(self, tag: str) -> bool:
        try:
            self.client.images.get(tag)
        except ImageNotFound:
            return False
        return True

    def build_image(self, tag: str, dockerfile: Path) -> None:
        """Build a sandbox base image from one of our own Dockerfiles (never a user's)."""
        try:
            self.client.images.build(
                path=str(dockerfile.parent), dockerfile=dockerfile.name, tag=tag, rm=True
            )
        except (docker.errors.BuildError, APIError, requests.exceptions.RequestException) as e:
            raise SandboxError(f"Could not build sandbox image {tag}: {e}") from e

    def put_tar(self, volume: str, image: str, tar_bytes: bytes, job_id: str) -> None:
        """Extract a tar archive into the root of a named volume (mounted at /workspace).

        A never-started helper container is used, so no code runs while the files land.
        """
        c = self.client.containers.create(
            image,
            ["true"],
            volumes={volume: {"bind": "/workspace", "mode": "rw"}},
            labels={LABEL_MANAGED: "true", LABEL_JOB: job_id},
            network_mode="none",
        )
        try:
            if not c.put_archive("/workspace", tar_bytes):
                raise SandboxError("Docker refused the workspace upload")
        finally:
            with contextlib.suppress(DockerException):
                c.remove(force=True, v=True)

    def get_file(
        self, volume: str, path: str, image: str, job_id: str, max_bytes: int
    ) -> bytes | None:
        """Read one regular file from a named volume (mounted at /workspace), byte for byte.

        Like `put_tar`, a never-started helper container is used. Returns None if the file is
        missing, is not a regular file, or is larger than `max_bytes`.
        """
        import io
        import tarfile

        if not path.startswith("/workspace/") or ".." in path.split("/"):
            raise ValueError(f"invalid workspace path {path!r}")
        c = self.client.containers.create(
            image,
            ["true"],
            volumes={volume: {"bind": "/workspace", "mode": "ro"}},
            labels={LABEL_MANAGED: "true", LABEL_JOB: job_id},
            network_mode="none",
        )
        try:
            try:
                stream, stat = c.get_archive(path)
            except docker.errors.NotFound:
                return None
            if int(stat.get("size", 0)) > max_bytes:
                return None
            buf = io.BytesIO()
            for chunk in stream:
                buf.write(chunk)
                if buf.tell() > max_bytes + 64 * 1024:  # tar headers + padding
                    return None
            buf.seek(0)
            with tarfile.open(fileobj=buf) as tar:
                member = tar.next()
                if member is None or not member.isfile():
                    return None
                f = tar.extractfile(member)
                return f.read() if f else None
        finally:
            with contextlib.suppress(DockerException):
                c.remove(force=True, v=True)

    async def run_capture(self, spec: SandboxSpec) -> tuple[SandboxResult, list[str]]:
        """Run to completion and return the output lines alongside the result."""
        lines: list[str] = []
        res = await self.run(spec, lines.append)
        await asyncio.sleep(0)  # let queued line callbacks flush
        return res, lines

    # ---- terminals (agent logins) ----------------------------------------------------------
    def open_terminal(self, spec: SandboxSpec) -> Terminal:
        """Create a hardened container with a TTY, attach to it, then start it (blocking).

        Same hardening and limits as `run`. Uses the attach call `StdinPipe` uses, so the socket
        proxy needs no new permission (EXEC stays denied). The caller must `close()` it; the
        janitor removes leftovers by their `thinair.managed` label after a crash.
        """
        if not (spec.tty and spec.stdin):
            raise ValueError("open_terminal needs a spec with tty=True and stdin=True")
        spec = self.fit(spec)
        try:
            container = self.client.containers.create(**build_container_args(spec))
        except ImageNotFound as e:
            raise SandboxError(f"Image {spec.image!r} not found. Build or pull it first.") from e
        except (APIError, requests.exceptions.RequestException) as e:
            raise SandboxError(f"Could not create sandbox: {e}") from e
        try:
            sock = container.attach_socket(
                params={"stdin": 1, "stdout": 1, "stderr": 1, "stream": 1}
            )
            term = Terminal(container, getattr(sock, "_sock", sock))
            container.start()
        except (APIError, requests.exceptions.RequestException, OSError) as e:
            with contextlib.suppress(DockerException, requests.exceptions.RequestException):
                container.remove(force=True, v=True)
            raise SandboxError(f"Could not start the sandbox's terminal: {e}") from e
        return term

    # ---- running -------------------------------------------------------------------------
    async def run(
        self,
        spec: SandboxSpec,
        on_line: LineCallback | None = None,
        stdin: StdinPipe | None = None,
    ) -> SandboxResult:
        """Run to completion. Cancelling the awaiting task kills and removes the container."""
        loop = asyncio.get_running_loop()
        handle = _Handle()
        cb = (lambda line: loop.call_soon_threadsafe(on_line, line)) if on_line else None
        fut = asyncio.ensure_future(asyncio.to_thread(self.run_blocking, spec, cb, handle, stdin))
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            handle.abort()
            with contextlib.suppress(Exception):
                await asyncio.shield(fut)  # let the thread finish its cleanup
            raise

    def run_blocking(
        self,
        spec: SandboxSpec,
        on_line: LineCallback | None = None,
        handle: _Handle | None = None,
        stdin: StdinPipe | None = None,
    ) -> SandboxResult:
        if stdin is not None and not spec.stdin:
            raise ValueError("a StdinPipe needs a spec with stdin=True")
        if spec.tty:
            raise ValueError("specs with tty=True run through open_terminal()")
        spec = self.fit(spec)
        handle = handle or _Handle()
        container: Container | None = None
        timed_out = threading.Event()
        timer: threading.Timer | None = None
        threads: list[threading.Thread] = []
        stats: dict[str, float] = {}
        truncated = threading.Event()
        try:
            try:
                container = self.client.containers.create(**build_container_args(spec))
            except ImageNotFound as e:
                raise SandboxError(
                    f"Image {spec.image!r} not found. Build or pull it first."
                ) from e
            except (APIError, requests.exceptions.RequestException) as e:
                raise SandboxError(f"Could not create sandbox: {e}") from e
            handle.attach(container)
            if stdin is not None:
                try:
                    stdin._connect(container)
                except (APIError, requests.exceptions.RequestException, OSError) as e:
                    raise SandboxError(f"Could not connect to the sandbox's input: {e}") from e

            t0 = time.monotonic()
            try:
                container.start()
            except (APIError, requests.exceptions.RequestException) as e:
                if handle.aborted:
                    return SandboxResult(cancelled=True, wall_s=time.monotonic() - t0)
                raise SandboxError(f"Could not start sandbox: {e}") from e

            threads = [
                threading.Thread(
                    target=_stream_logs, args=(container, spec, on_line, truncated), daemon=True
                ),
                threading.Thread(target=_sample_stats, args=(container, stats), daemon=True),
            ]
            for t in threads:
                t.start()

            def _timeout() -> None:
                timed_out.set()
                handle.abort()

            timer = threading.Timer(spec.timeout_s, _timeout)
            timer.daemon = True
            timer.start()

            _wait_until_exited(container)
            wall = time.monotonic() - t0
            container.reload()
            state = container.attrs.get("State", {})
            if state.get("ExitCode") == 137 and not state.get("OOMKilled") and not handle.aborted:
                # Docker sets OOMKilled from a separate cgroup event that can land a moment
                # after the exit (seen in CI: exit 137 with the flag still false). Look again
                # briefly before reporting a plain kill.
                for _ in range(10):
                    time.sleep(0.2)
                    container.reload()
                    state = container.attrs.get("State", {})
                    if state.get("OOMKilled"):
                        break
            # The output must be complete, so wait for it. The statistics are only a fallback for
            # profiles and Docker ends that stream seconds after the container has exited:
            # waiting for it added 5 s to every container of every job.
            logs, sampler = threads
            logs.join(timeout=5)
            sampler.join(timeout=STATS_GRACE_S)
            return SandboxResult(
                exit_code=state.get("ExitCode"),
                oom_killed=bool(state.get("OOMKilled")),
                timed_out=timed_out.is_set(),
                cancelled=handle.aborted and not timed_out.is_set(),
                wall_s=wall,
                peak_mem_bytes=int(stats["peak_mem"]) if "peak_mem" in stats else None,
                cpu_time_s=stats.get("cpu_time_s"),
                output_truncated=truncated.is_set(),
            )
        finally:
            if stdin is not None:
                stdin.close()
            if timer is not None:
                timer.cancel()
            if container is not None:
                with contextlib.suppress(DockerException, requests.exceptions.RequestException):
                    container.remove(force=True, v=True)


def _docker_down_message(err: Exception) -> str:
    return (
        "Cannot reach the Docker daemon. Is Docker running, and is THINAIR_DOCKER_HOST "
        f"correct? ({err})"
    )


def _wait_until_exited(container: Container) -> None:
    """Block until the container stops. Polls in slices because docker-py's HTTP timeout
    (60 s by default) is shorter than a job."""
    while True:
        try:
            container.wait(timeout=30)
            return
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
            try:
                container.reload()
            except DockerException:
                return
            if container.status != "running":
                return


def _stream_logs(
    container: Container,
    spec: SandboxSpec,
    on_line: LineCallback | None,
    truncated: threading.Event,
) -> None:
    """Split the merged stdout/stderr stream into lines, redact secrets, cap total size."""
    # Longest first, so a secret that contains another one is masked whole.
    secrets_ = sorted({s for s in spec.redact if s}, key=len, reverse=True)
    buf = bytearray()
    discarding = False
    total = 0

    def emit(raw: bytes) -> None:
        nonlocal total
        if on_line is None:
            return
        total += len(raw) + 1
        if total > spec.max_output_bytes:
            if not truncated.is_set():
                truncated.set()
                on_line(f"[thinair] output truncated after {spec.max_output_bytes} bytes")
            return
        line = raw.decode("utf-8", errors="replace")
        # Mask BEFORE cutting the line: a cut through a secret would leave its start visible
        # (GitHub App tokens are ~520 characters, their Basic-auth form ~715).
        for s in secrets_:
            line = line.replace(s, "***")
        on_line(line[:MAX_LINE_CHARS])

    # A process can print forever without a newline (a progress bar, `yes | tr -d '\n'`). Keep at
    # most MAX_LINE_BYTES of such a line: show its start, drop the rest up to the next newline.
    # The window is far larger than what is shown (MAX_LINE_CHARS), so a secret that starts in the
    # visible part is inside it and is masked whole.
    with contextlib.suppress(DockerException, requests.exceptions.RequestException):
        for chunk in container.logs(stream=True, follow=True, stdout=True, stderr=True):
            pos, end = 0, len(chunk)
            while pos < end:
                nl = chunk.find(b"\n", pos)
                stop = end if nl < 0 else nl
                if not discarding:
                    buf += chunk[pos:stop]
                    if len(buf) > MAX_LINE_BYTES:
                        emit(bytes(buf[:MAX_LINE_BYTES]))
                        buf.clear()
                        discarding = True
                pos = end if nl < 0 else nl + 1
                if nl >= 0:  # a newline ends the line
                    if not discarding:
                        emit(bytes(buf).rstrip(b"\r"))
                        buf.clear()
                    discarding = False
    if buf and not discarding:
        emit(bytes(buf))


def _sample_stats(container: Container, out: dict[str, float]) -> None:
    """Track peak memory and CPU time from Docker's ~1 Hz stats stream (job-lifetime only)."""
    with contextlib.suppress(DockerException, requests.exceptions.RequestException, KeyError):
        for s in container.stats(stream=True, decode=True):
            mem = s.get("memory_stats", {})
            usage = mem.get("usage")
            if usage is not None:
                st = mem.get("stats", {})
                cache = st.get("inactive_file", st.get("total_inactive_file", 0))
                out["peak_mem"] = max(out.get("peak_mem", 0), usage - cache)
            cpu = s.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage")
            if cpu is not None:
                out["cpu_time_s"] = cpu / 1e9
