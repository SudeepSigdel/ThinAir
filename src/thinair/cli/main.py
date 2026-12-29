"""`thinair` command line interface."""

import asyncio
import sys
from pathlib import Path

import typer
import uvicorn

from thinair import __version__
from thinair.agents.notices import DATA_NOTICES
from thinair.auth import create_token, generate_token, list_tokens, revoke_token
from thinair.config import get_settings
from thinair.db.migrate import upgrade
from thinair.db.models import new_id
from thinair.db.session import get_engine, session_scope
from thinair.profiler.report import to_json, to_markdown
from thinair.profiler.runner import profile_source
from thinair.project.prepare import DirSource, GitSource, PrepareError
from thinair.sandbox.manager import SandboxManager
from thinair.sandbox.spec import SandboxError
from thinair.timeago import relative_time
from thinair.users import (
    OWNER_NAME,
    UserError,
    create_user,
    disable_user,
    get_user,
    list_users,
)

app = typer.Typer(help="Thinair: run coding agents in sandboxes and profile resource needs.")
token_app = typer.Typer(help="Manage API tokens.")
app.add_typer(token_app, name="token")
user_app = typer.Typer(help="Manage users (admins see everything, members only their own jobs).")
app.add_typer(user_app, name="user")


@app.command()
def version() -> None:
    """Print the Thinair version."""
    typer.echo(__version__)


ENV_TEMPLATE = """# Created by `thinair init`. See .env.example for every option.
THINAIR_ADMIN_TOKEN={token}
THINAIR_MAX_CONCURRENT_JOBS=1
# Bind address on the host. 127.0.0.1 = this machine only (use a tunnel or the https profile).
THINAIR_BIND=127.0.0.1
"""


@app.command()
def init(
    path: Path = typer.Option(Path(".env"), "--path", help="Where to write the settings file"),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing file"),
) -> None:
    """Create a .env with a fresh admin token (the secret you log in to the phone UI with)."""
    if path.exists() and not force:
        typer.echo(f"{path} already exists. Use --force to replace it.", err=True)
        raise typer.Exit(1)
    token = generate_token()
    path.write_text(ENV_TEMPLATE.format(token=token), encoding="utf-8")
    typer.echo(f"Wrote {path}.")
    typer.echo("")
    typer.echo("Your admin token (keep it secret):")
    typer.echo(f"  {token}")
    typer.echo("")
    typer.echo("Next: docker compose up -d   then open http://localhost:8080")


def uvicorn_options() -> dict:
    """Server options shared by `serve` and the tests that start a real server."""
    s = get_settings()
    return {
        "log_level": s.log_level,
        # Believe X-Forwarded-For/-Proto only from THINAIR_TRUSTED_PROXIES (e.g. Caddy).
        "proxy_headers": True,
        "forwarded_allow_ips": s.effective_trusted_proxies,
    }


@app.command()
def serve() -> None:
    """Run the API server (one process, no background workers while idle)."""
    s = get_settings()
    uvicorn.run("thinair.api.app:app", host=s.host, port=s.port, **uvicorn_options())


def _user_id(session, name: str | None) -> str | None:  # noqa: ANN001
    """None for the owner (no --user, or --user admin)."""
    if not name or name == OWNER_NAME:
        return None
    user = get_user(session, name)
    if user is None or user.disabled_at is not None:
        typer.echo(f"No active user called {name!r} (see `thinair user list`).", err=True)
        raise typer.Exit(1)
    return user.id


@token_app.command("create")
def token_create(
    name: str = typer.Option(..., help="Label, e.g. 'phone'"),
    user: str | None = typer.Option(None, "--user", help="Owner of the token (default: you)"),
) -> None:
    """Create an API token. The plaintext is shown once."""
    upgrade(get_engine())
    with session_scope() as session:
        typer.echo(create_token(session, name, user_id=_user_id(session, user)))


@token_app.command("list")
def token_list() -> None:
    """List tokens (never shows secrets)."""
    upgrade(get_engine())
    with session_scope() as session:
        names = {u.id: u.name for u in list_users(session)}
        for t in list_tokens(session):
            state = "revoked" if t.revoked_at else "active"
            owner = names.get(t.user_id, "?") if t.user_id else OWNER_NAME
            used = f"last used {relative_time(t.last_used_at)}"
            typer.echo(f"{t.id}  {t.name:<16} {owner:<16} {state:<8} {used}")


@user_app.command("add")
def user_add(
    name: str = typer.Argument(..., help="Lowercase name, e.g. alice"),
    admin: bool = typer.Option(False, "--admin", help="Can see all jobs and manage users"),
) -> None:
    """Add a user and print their first token (shown once)."""
    upgrade(get_engine())
    with session_scope() as session:
        try:
            u = create_user(session, name, admin=admin)
        except UserError as e:
            typer.echo(f"error: {e.message}", err=True)
            raise typer.Exit(1) from None
        token = create_token(session, "first", user_id=u.id)
    typer.echo(f"Added {u.name} ({'admin' if u.is_admin else 'member'}). Their token:")
    typer.echo(f"  {token}")
    typer.echo(f"They log in to agents with: thinair auth <agent> --user {u.name}")


@user_app.command("list")
def user_list() -> None:
    """List users."""
    upgrade(get_engine())
    with session_scope() as session:
        from thinair.users import job_limit

        typer.echo(f"{OWNER_NAME:<16} admin   active    (owner)")
        for u in list_users(session):
            role = "admin" if u.is_admin else "member"
            state = "disabled" if u.disabled_at else "active"
            limit = job_limit(u)
            jobs = "" if u.is_admin else f"max {limit} unfinished jobs" if limit else "no job limit"
            if not u.is_admin and u.max_active_jobs is None:
                jobs += " (default)"
            typer.echo(f"{u.name:<16} {role:<7} {state:<9} {jobs}")


@user_app.command("limit")
def user_limit(
    name: str,
    limit: str = typer.Argument(..., help="A number (0 = no limit) or 'default'"),
) -> None:
    """How many unfinished jobs a member may have at once (admins are never limited)."""
    from thinair.users import set_job_limit

    value: int | None
    if limit == "default":
        value = None
    elif limit.isdigit():
        value = int(limit)
    else:
        typer.echo("Give a number (0 = no limit) or 'default'.", err=True)
        raise typer.Exit(2)
    upgrade(get_engine())
    with session_scope() as session:
        try:
            set_job_limit(session, name, value)
        except UserError as e:
            typer.echo(e.message, err=True)
            raise typer.Exit(1) from e
    default = get_settings().member_job_limit
    shown = (
        f"the server default ({default or 'no limit'})" if value is None else value or "no limit"
    )
    typer.echo(f"{name}: {shown}")


@user_app.command("disable")
def user_disable(name: str) -> None:
    """Disable a user and revoke their tokens (their jobs stay)."""
    upgrade(get_engine())
    with session_scope() as session:
        try:
            disable_user(session, name)
        except UserError as e:
            typer.echo(f"error: {e.message}", err=True)
            raise typer.Exit(1) from None
    typer.echo(f"Disabled {name}.")


@token_app.command("revoke")
def token_revoke(token_id: str) -> None:
    """Revoke a token by id."""
    upgrade(get_engine())
    with session_scope() as session:
        if not revoke_token(session, token_id):
            typer.echo("No active token with that id.", err=True)
            raise typer.Exit(1)
    typer.echo("Revoked.")


def _utf8_output() -> None:
    """Reports and sandbox output contain non-ASCII (emoji, test-runner symbols); legacy Windows
    consoles default to cp1252 and would crash on them. Replace unprintable characters instead."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


@app.command()
def profile(
    target: str = typer.Argument(
        ..., help="GitHub URL (private repos need THINAIR_GITHUB_TOKEN), or a local directory"
    ),
    json_out: Path | None = typer.Option(None, "--json", help="Also write the JSON report here"),
    md_out: Path | None = typer.Option(None, "--md", help="Also write the Markdown report here"),
) -> None:
    """Find the minimum CPU/RAM a project needs to pass its tests (runs in Docker sandboxes)."""
    _utf8_output()
    path = Path(target)
    source = DirSource(path) if path.is_dir() else GitSource(target)

    def log(line: str) -> None:
        typer.echo(line, err=True)

    try:
        result, prepared = asyncio.run(profile_source(SandboxManager(), source, new_id(), log=log))
    except (PrepareError, SandboxError) as e:
        typer.echo(f"Error: {getattr(e, 'message', e)}", err=True)
        raise typer.Exit(1) from e
    meta = {
        "project": path.name if path.is_dir() else target.rstrip("/").split("/")[-1],
        "commit": prepared.commit_sha,
        "stack": prepared.resolved.stack,
    }
    markdown = to_markdown(result, **meta)
    typer.echo(markdown)
    if md_out:
        md_out.write_text(markdown, encoding="utf-8")
    if json_out:
        json_out.write_text(to_json(result, **meta), encoding="utf-8")
    if result.status == "baseline_failed":
        raise typer.Exit(2)


@app.command()
def agents() -> None:
    """List configured coding agents (and any agent YAML files with errors)."""
    from thinair.agents.config import load_agents
    from thinair.jobs.executors import agents_dir

    found, errors = load_agents(agents_dir())
    for a in found.values():
        typer.echo(f"{a.id:<14} {a.name} {a.version or ''}".rstrip())
    for e in errors:
        typer.echo(f"error: {e}", err=True)
    if errors:
        raise typer.Exit(1)


agent_app = typer.Typer(help="Add coding agents from the ACP registry (about 45 agents).")
app.add_typer(agent_app, name="agent")


def _registry():  # noqa: ANN202
    from thinair.agents.registry import RegistryError, fetch_registry

    try:
        return fetch_registry()
    except RegistryError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e


@agent_app.command("search")
def agent_search(query: str = typer.Argument("", help="Filter by id or name")) -> None:
    """List agents in the ACP registry and whether Thinair can install them."""
    from thinair.agents.config import load_agents
    from thinair.agents.registry import how
    from thinair.jobs.executors import agents_dir

    have = load_agents(agents_dir())[0]
    q = query.lower().strip()
    for e in _registry():
        if q and q not in e["id"] and q not in str(e.get("name", "")).lower():
            continue
        mark = "added" if e["id"] in have else how(e)
        typer.echo(f"{e['id']:<20} {e.get('name', ''):<24} {e.get('version', ''):<12} {mark}")
    typer.echo("Add one with: thinair agent add <id>")


@agent_app.command("add")
def agent_add(
    agent_id: str = typer.Argument(..., help="Registry id, e.g. github-copilot-cli"),
    force: bool = typer.Option(False, "--force", help="Replace an agent with the same id"),
) -> None:
    """Write an agent config for a registry agent into $THINAIR_DATA_DIR/agents/."""
    from thinair.agents.config import BUILTIN_DIR, load_agents
    from thinair.agents.registry import RegistryError, config_for, to_yaml
    from thinair.jobs.executors import agents_dir

    entry = next((e for e in _registry() if e["id"] == agent_id), None)
    if entry is None:
        typer.echo(
            f"No agent {agent_id!r} in the ACP registry: see thinair agent search.", err=True
        )
        raise typer.Exit(1)
    builtin = (BUILTIN_DIR / f"{agent_id}.yaml").exists()
    target = agents_dir() / f"{agent_id}.yaml"
    if (builtin or agent_id in load_agents(agents_dir())[0]) and not force:
        what = "a built-in agent" if builtin else "an agent you already added"
        typer.echo(f"{agent_id!r} is {what}. Use --force to replace it.", err=True)
        raise typer.Exit(1)
    try:
        cfg = config_for(entry)
    except RegistryError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(to_yaml(cfg, entry), encoding="utf-8")
    typer.echo(f"Added {cfg['name']} {cfg.get('version') or ''} as {target}")
    typer.echo(f"Next: log it in with `thinair auth {agent_id}` (its own login and volume).")
    typer.echo("Its image is built on its first job (or now, with `thinair auth`).")
    if agent_id in DATA_NOTICES:
        typer.echo(f"\nBefore you use it: {DATA_NOTICES[agent_id]}")
        typer.echo("The app asks you to agree before its first task.")


@agent_app.command("remove")
def agent_remove(agent_id: str) -> None:
    """Delete an agent you added (built-in agents can't be removed). Its login volume is kept."""
    from thinair.jobs.executors import agents_dir

    target = agents_dir() / f"{agent_id}.yaml"
    if not target.exists():
        typer.echo(f"No added agent {agent_id!r} in {agents_dir()}.", err=True)
        raise typer.Exit(1)
    target.unlink()
    typer.echo(f"Removed {agent_id}. Its login is kept in volume thinair-auth-{agent_id}.")


@app.command("notify-test")
def notify_test() -> None:
    """Send a test notification with the configured Telegram settings."""
    from thinair.notify import NotifyConfigError, TelegramNotifier, notifier_from_settings

    _utf8_output()
    try:
        notifier = notifier_from_settings()
    except NotifyConfigError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    if not isinstance(notifier, TelegramNotifier):
        typer.echo("Notifications are off: set THINAIR_TELEGRAM_BOT_TOKEN and _CHAT_ID.", err=True)
        raise typer.Exit(1)
    try:
        notifier.send_text("👋 Thinair test notification: notifications work.")
    except RuntimeError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    typer.echo("Sent. Check Telegram.")


def login_command(cfg, image: str, volume: str | None = None) -> list[str]:  # noqa: ANN001
    """`docker run` for an interactive login, hardened like every sandbox. Only the agent's own
    login volume is mounted; tokens from Thinair's environment are deliberately NOT passed."""
    argv = ["docker", "run", "-it", "--rm", "--user", "10001:10001", "--cap-drop", "ALL"]
    argv += ["--security-opt", "no-new-privileges:true", "--pids-limit", "512"]
    argv += ["-v", f"{volume or cfg.auth_volume}:{cfg.auth.config_dir}", "-e", "HOME=/tmp"]
    for key, value in cfg.env.items():
        argv += ["-e", f"{key}={value}"]
    return [*argv, image, *cfg.auth.login_command]


@app.command()
def auth(
    agent_id: str = typer.Argument(..., help="Agent id, e.g. claude (see `thinair agents`)"),
    check: bool = typer.Option(False, "--check", help="Only report whether it is logged in"),
    print_command: bool = typer.Option(
        False, "--print-command", help="Print the docker command instead of running it"
    ),
    stack: str = typer.Option("node", help="Which project image to base the agent on"),
    user: str | None = typer.Option(
        None, "--user", help="Log in for this Thinair user (default: the owner)"
    ),
) -> None:
    """Log a coding agent in once, with YOUR account, inside its own Docker volume.

    Thinair never reads or copies the login; it is mounted only into that agent's sandboxes.
    Every user has their own login volume: jobs never run on someone else's account.
    """
    import shlex
    import shutil
    import subprocess

    from thinair.agents.cli_adapter import ensure_agent_image
    from thinair.agents.config import load_agents
    from thinair.jobs.executors import agents_dir
    from thinair.sandbox.spec import SandboxSpec, VolumeMount
    from thinair.users import auth_volume_name

    _utf8_output()
    owner = None
    if user and user != OWNER_NAME:
        upgrade(get_engine())
        with session_scope() as session:
            owner = get_user(session, user)
        if owner is None or owner.disabled_at is not None:
            typer.echo(f"No active user called {user!r} (see `thinair user list`).", err=True)
            raise typer.Exit(1)
    found, _ = load_agents(agents_dir())
    cfg = found.get(agent_id)
    if cfg is None:
        typer.echo(
            f"Unknown agent {agent_id!r}. Configured: {', '.join(found) or 'none'}", err=True
        )
        raise typer.Exit(1)
    mgr = SandboxManager()
    try:
        image = asyncio.run(
            ensure_agent_image(mgr, cfg, stack, lambda line: typer.echo(line, err=True))
        )
        volume = auth_volume_name(cfg.login_id, owner)
        mgr.ensure_persistent_volume(volume, {"thinair.auth": cfg.login_id})
    except SandboxError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e

    if check:
        if not cfg.auth.check_command:
            typer.echo(f"{cfg.name} has no login check configured.")
            raise typer.Exit(0)
        spec = SandboxSpec(
            image=image,
            command=cfg.auth.check_command,
            job_id="auth-check",
            env={**cfg.env, "HOME": "/tmp"},  # noqa: S108
            mounts=[VolumeMount(volume=volume, path=cfg.auth.config_dir)],
            network=True,
            timeout_s=90,
            tmp_noexec=False,
        )
        res, _ = asyncio.run(mgr.run_capture(spec))
        ok = res.exit_code == 0
        typer.echo(f"{cfg.name}: {'logged in' if ok else 'NOT logged in'}")
        raise typer.Exit(0 if ok else 1)

    argv = login_command(cfg, image, volume)
    if print_command or shutil.which("docker") is None:
        typer.echo("Run this on the Docker host (it needs an interactive terminal):")
        typer.echo("")
        typer.echo("  " + shlex.join(argv))
        typer.echo("")
        typer.echo(cfg.auth.login_help)
        return
    typer.echo(cfg.auth.login_help)
    raise typer.Exit(subprocess.call(argv))  # noqa: S603


# ---- remote runners -------------------------------------------------------------------------
runner_app = typer.Typer(help="Other machines that run profile jobs for this server.")
app.add_typer(runner_app, name="runner")


@runner_app.command("add")
def runner_add(name: str) -> None:
    """Register a runner (on the server). Prints its secret once."""
    from thinair.runners import RunnerError, create_runner

    upgrade(get_engine())
    with session_scope() as session:
        try:
            _, token = create_runner(session, name)
        except RunnerError as e:
            typer.echo(e.message, err=True)
            raise typer.Exit(1) from e
    typer.echo(f"Runner {name!r} registered. Its secret (shown once):")
    typer.echo(f"  {token}")
    typer.echo("")
    typer.echo("On the runner machine, put it in THINAIR_RUNNER_TOKEN and run:")
    typer.echo("  thinair runner start --server https://<this server>")


@runner_app.command("list")
def runner_list() -> None:
    """List runners (never shows secrets)."""
    from thinair.runners import list_runners

    upgrade(get_engine())
    with session_scope() as session:
        for r in list_runners(session):
            state = "disabled" if r.disabled_at else "active"
            seen = r.last_seen_at.strftime("%Y-%m-%d %H:%M") if r.last_seen_at else "never"
            cpus = (r.info or {}).get("cpus")
            typer.echo(f"{r.name:<16} {state:<9} last seen {seen}  cpus {cpus or '?'}")


@runner_app.command("disable")
def runner_disable(name: str) -> None:
    """Stop accepting a runner's secret (its current job is lost)."""
    from thinair.runners import RunnerError, disable_runner

    upgrade(get_engine())
    with session_scope() as session:
        try:
            disable_runner(session, name)
        except RunnerError as e:
            typer.echo(e.message, err=True)
            raise typer.Exit(1) from e
    typer.echo(f"Runner {name!r} disabled.")


@runner_app.command("start")
def runner_start(
    server: str = typer.Option(
        ..., "--server", envvar="THINAIR_SERVER_URL", help="The Thinair server, https://..."
    ),
    token_file: Path | None = typer.Option(
        None, "--token-file", help="Read the runner secret from this file"
    ),
    allow_http: bool = typer.Option(
        False,
        "--allow-http",
        envvar="THINAIR_RUNNER_ALLOW_HTTP",
        help="Allow http:// (only on a private network you trust)",
    ),
) -> None:
    """Run profile jobs for a server (on the runner machine). Needs Docker here.

    The secret comes from THINAIR_RUNNER_TOKEN or --token-file, never the command line.
    """
    import contextlib
    import logging
    import os

    from thinair.runner_client import (
        RunnerClient,
        RunnerSetupError,
        check_server_url,
        check_token,
    )

    _utf8_output()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        raw = (
            token_file.read_text(encoding="utf-8")
            if token_file
            else os.environ.get("THINAIR_RUNNER_TOKEN")
        )
        token = check_token(raw)
        url = check_server_url(server, allow_http)
        mgr = SandboxManager()
        info = {"cpus": mgr.host_cpus() or None}
        with contextlib.suppress(Exception):  # only informational
            info["memory_bytes"] = int(mgr.client.info().get("MemTotal") or 0) or None
        typer.echo(f"Runner started; waiting for profile jobs from {url}")
        asyncio.run(RunnerClient(url, token, info=info).run_forever())
    except RunnerSetupError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e
    except OSError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e
    except KeyboardInterrupt:
        typer.echo("Runner stopped.")


@app.command()
def doctor(
    offline: bool = typer.Option(False, "--offline", help="Skip the GitHub token check online"),
) -> None:
    """Check this install (Docker, database, disk, login, phone access, ...) and suggest fixes."""
    from thinair.doctor import render, run_checks

    _utf8_output()
    checks = run_checks(online=not offline)
    typer.echo(render(checks))
    raise typer.Exit(1 if any(c.status == "fail" for c in checks) else 0)


cache_app = typer.Typer(help="Per-project dependency caches (package downloads kept between jobs).")
app.add_typer(cache_app, name="cache")


@cache_app.command("list")
def cache_list() -> None:
    """Show the dependency cache volumes and whose they are."""
    from thinair.project.prepare import CACHE_LABEL

    try:
        vols = SandboxManager().volumes_with_label(CACHE_LABEL)
    except SandboxError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e
    for name, labels in sorted(vols):
        typer.echo(f"{name}  user={labels.get('thinair.cache.scope', '?')}")
    typer.echo(f"{len(vols)} cache volume(s). Sizes: docker system df -v")


@cache_app.command("clear")
def cache_clear() -> None:
    """Delete every dependency cache. The next job on each project downloads its packages again."""
    from thinair.project.prepare import CACHE_LABEL

    mgr = SandboxManager()
    try:
        vols = mgr.volumes_with_label(CACHE_LABEL)
    except SandboxError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e
    kept = 0
    for name, _ in vols:
        try:
            mgr.remove_volume(name)
        except Exception:  # noqa: BLE001 - in use by a running install: keep it
            kept += 1
    note = f" {kept} in use, kept." if kept else ""
    typer.echo(f"Removed {len(vols) - kept} cache volume(s).{note}")


@app.command()
def images() -> None:
    """Prepare the sandbox images now (the first job would otherwise do it)."""
    from thinair.project.prepare import ensure_image, wanted_images

    _utf8_output()
    mgr = SandboxManager()

    async def _all() -> None:
        for stack in wanted_images():
            tag = await ensure_image(mgr, stack, typer.echo)
            typer.echo(f"ready: {tag}")

    try:
        asyncio.run(_all())
    except SandboxError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e


@app.command()
def qr(
    user: str | None = typer.Option(None, "--user", help="Sign the phone in as this user"),
    url: str | None = typer.Option(
        None, "--url", help="Address the phone opens (default: THINAIR_PUBLIC_URL)"
    ),
    ttl: int = typer.Option(10, "--ttl", min=1, max=60, help="Minutes the code stays valid"),
    short: bool = typer.Option(
        False, "--short", help="Also print a short code to type when the phone has no camera"
    ),
) -> None:
    """Show a QR code that signs a phone in: scan it with the phone's camera.

    It holds a one-time code (valid 10 minutes unless --ttl), never your token; the phone gets a
    new token of its own, which `thinair token list` shows and `thinair token revoke` removes.
    """
    from datetime import timedelta
    from urllib.parse import urlsplit

    import segno

    from thinair.pairing import create_pairing, pairing_url

    _utf8_output()
    base = (url or get_settings().public_url or "").strip()
    if not base.startswith(("https://", "http://")):
        typer.echo(
            "Set up phone access first (THINAIR_PUBLIC_URL, e.g. with the installer's "
            "THINAIR_PHONE=tailscale), or pass --url https://...",
            err=True,
        )
        raise typer.Exit(1)
    if base.startswith("http://") and urlsplit(base).hostname not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        typer.echo(
            "WARNING: this address is not encrypted (http://). Anyone on the network in "
            "between can read the code and your sign-in. On a public address use HTTPS. "
            "The phone can't install the app over http:// either.",
            err=True,
        )
    upgrade(get_engine())
    with session_scope() as session:
        code, short_code = create_pairing(
            session, _user_id(session, user), timedelta(minutes=ttl), short=short
        )
    link = pairing_url(base, code)
    qr_code = segno.make(link, error="m")
    qr_code.terminal(compact=True, border=2)
    typer.echo("")
    typer.echo(f"Scan it with the phone's camera (works once, for {ttl} minutes).")
    typer.echo("It is drawn for a dark terminal; if it won't scan, open the link below instead.")
    typer.echo(f"Or open: {link}")
    if short_code:
        typer.echo("")
        typer.echo(f"No camera? Open {base} and enter the code from `thinair qr`:  {short_code}")
        typer.echo(f"(Valid {ttl} minutes, works once. At most 20 wrong guesses are allowed.)")


net_app = typer.Typer(help="Phone access helpers (used by the installer and for troubleshooting).")
app.add_typer(net_app, name="net")


@net_app.command("detect")
def net_detect(
    local_ip: str = typer.Option("", "--local-ip", help="This machine's primary IPv4 address"),
    dmi_vendor: str = typer.Option("", "--dmi-vendor", help="/sys/class/dmi/id/sys_vendor"),
    dmi_product: str = typer.Option("", "--dmi-product", help="/sys/class/dmi/id/product_name"),
    dmi_asset: str = typer.Option("", "--dmi-asset", help="/sys/class/dmi/id/chassis_asset_tag"),
    public_ip: str = typer.Option(
        "", "--public-ip", help="Skip the lookup and use this address (THINAIR_PUBLIC_IP)"
    ),
) -> None:
    """Print how this machine can be reached (KEY=value lines for the installer).

    Without --public-ip it asks https://ipv4.icanhazip.com once for this machine's address.
    """
    from thinair.netinfo import detect

    try:
        found = detect(
            local_ip,
            vendor=dmi_vendor,
            product=dmi_product,
            asset=dmi_asset,
            public_ip=public_ip or None,
        )
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2) from None
    typer.echo(found.as_env())


@net_app.command("https-check")
def net_https_check(
    host: str = typer.Argument(..., help="Host name the certificate must be valid for"),
    via: str | None = typer.Option(
        None, "--via", help="Connect here instead (e.g. caddy:443 inside Compose)"
    ),
) -> None:
    """Exit 0 when https://HOST/healthz answers with a valid certificate."""
    from thinair.netinfo import https_ready

    res = https_ready(host, via=via)
    typer.echo(res.reason)
    raise typer.Exit(0 if res.ok else 1)


@net_app.command("firewall-hint")
def net_firewall_hint(
    cloud: str = typer.Option("", "--cloud", help="oracle, gcp, azure, ... (from `net detect`)"),
) -> None:
    """Print where to open ports 80 and 443 (the step only the machine's owner can do)."""
    from thinair.netinfo import firewall_hint

    for line in firewall_hint(cloud or None):
        typer.echo(line)


github_app_cli = typer.Typer(help="The GitHub connection (Connect GitHub in the app).")
app.add_typer(github_app_cli, name="github")


@github_app_cli.command("status")
def github_status() -> None:
    """Show how Thinair reaches GitHub: the app, a token in .env, or neither."""
    from thinair.db.session import session_scope
    from thinair.github import GitHubAPIError, GitHubTokenError, github_token
    from thinair.github_app import active_installations, load_credentials, manage_url

    try:
        creds = load_credentials()
    except GitHubAPIError as e:
        typer.echo(f"GitHub App: problem: {e.message}")
        creds = None
    if creds is not None:
        typer.echo(f"GitHub App: {creds.slug} (owner {creds.owner_login})")
        try:
            with session_scope() as s:
                rows = active_installations(s)
        except Exception:  # noqa: BLE001 - no database yet
            rows = []
        for r in rows:
            typer.echo(
                f"  installed on {r.account_login} ({r.repository_selection}): {manage_url(r)}"
            )
        if not rows:
            typer.echo("  not installed on any repository yet: open Connect GitHub in the app")
    else:
        typer.echo("GitHub App: not connected (open Connect GitHub in the app)")
    try:
        typer.echo("Token in .env: " + ("set" if github_token() else "not set"))
    except GitHubTokenError as e:
        typer.echo(f"Token in .env: problem: {e}")


@github_app_cli.command("disconnect")
def github_disconnect(
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask"),
) -> None:
    """Uninstall the app, delete its key and forget its installations. GitHub has no API to
    delete the app registration itself, so this prints where to do that last step."""
    from thinair.db.session import session_scope
    from thinair.github_app import app_connected, disconnect

    if not app_connected():
        typer.echo("No GitHub App is connected.")
        return
    if not yes and not typer.confirm(
        "Thinair will lose access to your repositories (open pull requests stay). Continue?"
    ):
        raise typer.Exit(1)
    with session_scope() as s:
        delete_url = disconnect(s)
    typer.echo("Disconnected. The app's key was deleted from this server.")
    if delete_url:
        typer.echo(f"To remove the app registration from GitHub too: {delete_url}")


def _fmt_delta(seconds: int | None) -> str:
    if seconds is None:
        return ""
    if seconds < 90:
        return f"+{seconds} s"
    if seconds < 5400:
        return f"+{seconds // 60} min"
    return f"+{seconds / 3600:.1f} h"


@app.command()
def stats(
    user: str | None = typer.Option(None, "--user", help="A member (default: the owner)"),
) -> None:
    """Show how far first-run setup got and how long each step took.

    These timestamps live only in your own database. Thinair never sends them anywhere: if you
    want to share them, copy this output into an issue yourself."""
    from thinair import setup_state

    upgrade(get_engine())
    with session_scope() as session:
        uid = _user_id(session, user)
        rows = setup_state.funnel(session, uid)
    who = user or OWNER_NAME
    typer.echo(f"First run for {who} (local only, never sent anywhere):")
    if not rows:
        typer.echo("  nothing recorded yet")
        return
    for r in rows:
        typer.echo(
            f"  {r['at'][:19].replace('T', ' ')}  {r['name']:<22} {_fmt_delta(r['after_s'])}"
        )
    missing = [e for e in setup_state.FUNNEL if e not in {r["name"] for r in rows}]
    if missing:
        typer.echo("  not yet: " + ", ".join(missing))
