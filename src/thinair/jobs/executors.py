"""Real job executors. Kept thin: they only translate between the job system and the
profiler/agent code, which have their own tests."""

import asyncio
import contextlib
import time

from sqlmodel import Session

from thinair.agents.cli_adapter import AgentAuthError, CLIAdapter
from thinair.agents.config import load_agents
from thinair.config import get_settings
from thinair.db.models import (
    EventType,
    Job,
    JobKind,
    JobResult,
    JobStatus,
    ProfileReport,
    ProfileRun,
)
from thinair.db.session import session_scope
from thinair.github import GitHubAccess
from thinair.github_app import has_own_installation
from thinair.jobs.cleancheck import clean_check, flagged
from thinair.jobs.service import ExecResult, Executor, JobContext
from thinair.jobs.verify import file_flags, verify_within
from thinair.profiler.models import ProfileResult
from thinair.profiler.report import to_markdown
from thinair.profiler.runner import profile_source
from thinair.project.prepare import GitSource, StepLine, prepare_workspace
from thinair.sandbox.manager import SandboxManager
from thinair.users import OWNER_NAME, auth_volume_name, github_token_allowed, job_user


def _owner(job: Job):  # noqa: ANN202
    with session_scope() as s:
        user = job_user(s, job)
        if user is not None:
            s.expunge(user)
        return user


def cache_scope(user) -> str:  # noqa: ANN001
    """Whose dependency cache a job uses: its user's (names never change; the owner is
    'admin', a name no member can have)."""
    return OWNER_NAME if user is None else user.name


def github_access_for(owner) -> "bool | GitHubAccess":  # noqa: ANN001
    """What a job's clone may use: True/False = the server's connection allowed or not (as before);
    a GitHubAccess when the person also has an installation of their own."""
    allowed = github_token_allowed(owner)
    if owner is not None and has_own_installation(owner.id):
        return GitHubAccess(user_id=owner.id, use_server=allowed)
    return allowed


def owner_github_auth(job: Job) -> bool:
    """May this job use a GitHub token (the server's, or a remote runner's own)?"""
    return github_token_allowed(_owner(job))


async def profile_executor(ctx: JobContext, mgr: SandboxManager | None) -> ExecResult:
    assert mgr is not None
    result, prepared = await profile_source(
        mgr,
        GitSource(ctx.repo.url, ctx.job.ref),
        ctx.job.id,
        log=ctx.log,
        on_run=lambda rec: ctx.emit(EventType.PROFILE_RUN, rec.model_dump(mode="json")),
        github_auth=github_access_for(_owner(ctx.job)),
        cache_scope=cache_scope(_owner(ctx.job)),
    )
    return save_profile_result(
        ctx.job.id, ctx.repo.name, result, prepared.commit_sha, prepared.resolved.stack
    )


def save_profile_result(
    job_id: str, repo_name: str, result: ProfileResult, commit_sha: str | None, stack: str | None
) -> ExecResult:
    """Store a finished profile (also used for results reported by remote runners)."""
    markdown = to_markdown(result, project=repo_name, commit=commit_sha, stack=stack)
    with session_scope() as s:
        _save_profile(s, job_id, result, markdown)
        job = s.get(Job, job_id)
        if job is not None:
            job.commit_sha = commit_sha
            s.add(job)
            s.commit()
    if result.status == "baseline_failed":
        return ExecResult(
            JobStatus.FAILED, "baseline_failed", result.notes[0] if result.notes else None
        )
    return ExecResult(JobStatus.SUCCEEDED)


def _save_profile(s: Session, job_id: str, result: ProfileResult, markdown: str) -> None:
    for rec in result.runs:
        s.add(
            ProfileRun(
                job_id=job_id,
                cpus=rec.cpus,
                mem_bytes=rec.mem_bytes,
                outcome=rec.outcome,
                exit_code=rec.exit_code,
                oom_killed=rec.oom_killed,
                peak_mem_bytes=rec.peak_mem_bytes,
                cpu_time_s=rec.cpu_time_s,
                wall_s=rec.wall_s,
                attempt=rec.attempt,
            )
        )
    s.add(
        ProfileReport(
            job_id=job_id,
            min_config=result.min_config.model_dump() if result.min_config else None,
            recommended=result.recommended.model_dump() if result.recommended else None,
            report=result.model_dump(mode="json"),
            report_md=markdown,
        )
    )
    s.commit()


def agents_dir():
    return get_settings().data_dir / "agents"


def previous_run(job: Job) -> tuple[Job, JobResult] | None:
    """For a reply: the task it replies to, and that task's result."""
    if not job.parent_job_id:
        return None
    with session_scope() as s:
        parent = s.get(Job, job.parent_job_id)
        result = s.get(JobResult, job.parent_job_id)
        return (parent, result) if parent is not None and result is not None else None


def reply_prompt(earlier: Job, result: JobResult, message: str) -> str:
    """For agents that can't resume a session: say what happened before."""
    return (
        "You are continuing earlier work in this repository. Your earlier changes are already "
        f"applied.\n\nEarlier request:\n{(earlier.task or '')[:2000]}\n\n"
        f"Your summary then:\n{(result.summary or '')[:2000]}\n\nNew request:\n{message}"
    )


VERIFY_MARGIN_S = 30  # left for wrapping up before the whole-job limit
# What `claude --resume` prints for an unknown session id (2.1.358).
SESSION_GONE = "No conversation found with session ID"


async def agent_executor(ctx: JobContext, mgr: SandboxManager | None) -> ExecResult:
    """Clone + install the project, run the chosen agent CLI on the task, save summary + diff."""
    assert mgr is not None
    job = ctx.job
    cfg = load_agents(agents_dir())[0].get(job.agent_id or "")
    if cfg is None:
        return ExecResult(
            JobStatus.FAILED, "unknown_agent", f"No agent called {job.agent_id!r} is configured."
        )
    if not (job.task or "").strip():
        return ExecResult(JobStatus.FAILED, "missing_task", "Describe the task for the agent.")

    started = time.monotonic()
    earlier = previous_run(job)
    if job.parent_job_id and earlier is None:
        return ExecResult(
            JobStatus.FAILED, "earlier_task_gone", "The task this replies to was deleted."
        )
    owner = _owner(job)
    prepared = await prepare_workspace(
        mgr,
        GitSource(ctx.repo.url, job.ref, job.commit_sha if earlier else None),
        job.id,
        ctx.log,
        github_auth=github_access_for(owner),
        cache_scope=cache_scope(owner),
    )
    try:
        # Each user logs in to the agent in their own volume; API keys from Thinair's own
        # environment are the owner's, so only the owner's jobs get them.
        adapter = CLIAdapter(
            cfg,
            mgr,
            job.id,
            prepared,
            host_env=None if owner is None else {},
            auth_volume=auth_volume_name(cfg.login_id, owner),
        )
        try:
            ctx.log(StepLine("start", f"[thinair] starting {cfg.name}"))
            await adapter.prepare(ctx.log)
        except AgentAuthError as e:
            return ExecResult(JobStatus.FAILED, e.code, e.message)
        task, session = job.task or "", None
        if earlier:
            parent, before = earlier
            if before.patch and not await adapter.apply_patch(before.patch):
                return ExecResult(
                    JobStatus.FAILED,
                    "patch_failed",
                    "The earlier change could not be put back into a fresh copy of the project.",
                )
            session = (before.diff_stat or {}).get("session_id") if cfg.resume_args else None
            if parent.agent_id != job.agent_id:
                session = None  # another agent's session means nothing to this one
            if not session:
                task = reply_prompt(parent, before, task)
        ctx.log(StepLine("work", f"[thinair] {cfg.name} is working on the task"))
        conversation = job.interactive and cfg.protocol == "acp"
        if conversation:
            ctx.on_input = adapter.send
        while True:
            async for ev in adapter.run(
                task,
                session=session,
                interactive=conversation,
                ask=conversation and job.ask_permissions,
                model=job.model,
                effort=job.effort,
            ):
                if ev.kind == "log":
                    ctx.log(ev.text)
                else:
                    payload = {"kind": ev.kind, "text": ev.text}
                    if ev.data:
                        payload["data"] = ev.data
                    ctx.emit(EventType.AGENT_MSG, payload)
                    if ev.kind in ("permission_request", "waiting") and ctx.attention:
                        ctx.attention(ev.kind)
            r = adapter.result()
            if not (session and not r.success and SESSION_GONE in "\n".join(r.logs_tail)):
                break
            # The saved conversation is gone (the login volume was reset): start a new one.
            ctx.log("[thinair] the earlier conversation is gone; starting a new one with a summary")
            task, session = reply_prompt(earlier[0], earlier[1], job.task or ""), None
        with session_scope() as s:
            s.add(
                JobResult(
                    job_id=job.id,
                    exit_status=r.exit_status,
                    summary=r.summary,
                    diff_text=r.diff,
                    diff_stat={
                        **r.diff_stat,
                        "truncated": r.diff_truncated,
                        "patch_too_large": r.patch_too_large,
                        "cost_usd": r.cost_usd,
                        "usage": r.usage,
                        "session_id": r.session_id,
                        "commit_message": r.commit_message,
                        "step_seconds": ctx.step_seconds(),
                    },
                    patch=r.patch,
                )
            )
            row = s.get(Job, job.id)
            if row is not None:
                row.commit_sha = prepared.commit_sha
                s.add(row)
            s.commit()
        # The result is saved first: tests that hang, a cancel or a time limit during them must
        # not throw away the agent's work.
        if r.success and r.diff_stat.get("files") and get_settings().verify_tests:
            ctx.log(StepLine("check", "[thinair] running the project's tests on the change"))
            left = get_settings().job_timeout_s - (time.monotonic() - started) - VERIFY_MARGIN_S
            tests = await verify_within(
                max(left, 0),
                mgr,
                job.id,
                prepared.volume,
                prepared.resolved,
                r.diff,
                adapter.rewind,
                since=adapter.installed_at,
                secrets=adapter.secrets,
            )
            ctx.log(f"[thinair] tests: {tests['state'].replace('_', ' ')}")
            save_stat(job.id, tests=tests, step_seconds=ctx.step_seconds())
            left = get_settings().job_timeout_s - (time.monotonic() - started) - VERIFY_MARGIN_S
            if get_settings().auto_clean_check and flagged(tests) and r.patch and left > 0:
                ctx.log(StepLine("check", "[thinair] testing again in a clean copy"))
                try:
                    clean = await asyncio.wait_for(
                        clean_check(
                            mgr,
                            f"{job.id}-clean",
                            ctx.repo.url,
                            job.ref,
                            prepared.commit_sha,
                            r.patch,
                            ctx.log,
                            github_auth=github_access_for(owner),
                        ),
                        left,
                    )
                except TimeoutError:
                    clean = {"state": "timed_out", "output": []}
                ctx.log(f"[thinair] clean copy: {clean['state'].replace('_', ' ')}")
                save_stat(job.id, clean=clean)
        if r.success:
            return ExecResult(JobStatus.SUCCEEDED)
        return ExecResult(JobStatus.FAILED, r.error_code, r.error_message)
    finally:
        with contextlib.suppress(Exception):
            await asyncio.shield(asyncio.to_thread(mgr.remove_volume, prepared.volume))


def save_stat(job_id: str, **values) -> None:  # noqa: ANN003
    """Add to a stored result's statistics (the dict is replaced, so the change is saved)."""
    with session_scope() as s:
        row = s.get(JobResult, job_id)
        if row is not None:
            row.diff_stat = {**(row.diff_stat or {}), **values}
            s.add(row)
            s.commit()


async def check_executor(ctx: JobContext, mgr: SandboxManager | None) -> ExecResult:
    """ "Check in a clean copy", asked for on a finished agent task."""
    assert mgr is not None
    job = ctx.job
    with session_scope() as s:
        result = s.get(JobResult, job.parent_job_id or "")
        patch, diff = (result.patch, result.diff_text) if result else (None, None)
    if not patch or not job.commit_sha:
        return ExecResult(
            JobStatus.FAILED, "earlier_task_gone", "The change to check is no longer stored."
        )
    clean = await clean_check(
        mgr,
        job.id,
        ctx.repo.url,
        job.ref,
        job.commit_sha,
        patch,
        ctx.log,
        github_auth=github_access_for(_owner(job)),
        new_dependencies=job.new_dependencies,
    )
    clean.update(file_flags(diff))
    ctx.log(f"[thinair] clean copy: {clean['state'].replace('_', ' ')}")
    save_stat(job.parent_job_id or "", clean=clean)
    if clean["state"] == "passed":
        return ExecResult(JobStatus.SUCCEEDED)
    said = {
        "failed": "The tests failed in a clean copy.",
        "no_tests": "No tests were found, so nothing was checked.",
        "timed_out": "The tests took too long, so nothing was checked.",
        "no_summary": "The test run ended without its own summary, so nothing was checked.",
    }
    why = clean.get("why") or said.get(clean["state"], "The tests could not run.")
    return ExecResult(JobStatus.FAILED, "check_failed", why)


def default_executors() -> dict[JobKind, Executor]:
    from thinair.jobs.pr import pr_executor

    return {
        JobKind.PROFILE: profile_executor,
        JobKind.AGENT: agent_executor,
        JobKind.PR: pr_executor,
        JobKind.CHECK: check_executor,
    }
