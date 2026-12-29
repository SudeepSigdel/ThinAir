"""What agent runs used, summed for the Usage screen. Members see their own runs, admins all.

Read from `JobResult.diff_stat` (see thinair/agents/usage.py). Costs are the agents' own
estimates; runs that reported none count as zero."""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlmodel import select

from thinair.api.auth import require_auth
from thinair.db.models import Job, JobResult, Repo
from thinair.db.session import session_scope
from thinair.users import Principal

router = APIRouter(prefix="/api", tags=["usage"])
TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _empty() -> dict[str, Any]:
    return {"runs": 0, "cost_usd": 0.0, "seconds": 0.0, **{k: 0 for k in TOKEN_KEYS}}


def _add(total: dict[str, Any], usage: dict[str, Any], cost: float, seconds: float) -> None:
    total["runs"] += 1
    total["cost_usd"] = round(total["cost_usd"] + cost, 6)
    total["seconds"] = round(total["seconds"] + seconds, 1)
    for k in TOKEN_KEYS:
        total[k] += usage.get(k, 0)


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


@router.get("/usage")
def usage(
    days: int = Query(30, ge=1, le=365), who: Principal = Depends(require_auth)
) -> dict[str, Any]:
    """Totals for the last `days` days, split by agent/model and by project."""
    since = datetime.now(UTC) - timedelta(days=days)
    total = _empty()
    by_model: dict[str, dict[str, Any]] = {}
    by_project: dict[str, dict[str, Any]] = {}
    with session_scope() as s:
        q = (
            select(Job, Repo.name, JobResult.diff_stat)
            .join(Repo, Repo.id == Job.repo_id)  # type: ignore[arg-type]
            .join(JobResult, JobResult.job_id == Job.id)  # type: ignore[arg-type]
            .where(Job.created_at >= since)
        )
        if not who.is_admin:
            q = q.where(Job.user_id == who.user_id)
        for job, repo_name, stat in s.exec(q):
            stat = stat or {}
            if "cost_usd" not in stat and "usage" not in stat:
                continue  # a pull-request job, or a run from before usage was recorded
            u = stat.get("usage") or {}
            cost = stat.get("cost_usd") or 0.0
            seconds = 0.0
            if job.started_at and job.finished_at:
                seconds = (_aware(job.finished_at) - _aware(job.started_at)).total_seconds()
            label = ", ".join(u.get("models") or []) or job.model or job.agent_id or "unknown"
            _add(total, u, cost, seconds)
            _add(by_model.setdefault(label, _empty()), u, cost, seconds)
            _add(by_project.setdefault(repo_name, _empty()), u, cost, seconds)

    def ranked(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        rows = [{"name": name, **t} for name, t in groups.items()]
        return sorted(
            rows, key=lambda r: (r["cost_usd"], r["output_tokens"], r["runs"]), reverse=True
        )

    return {
        "days": days,
        "total": total,
        "models": ranked(by_model),
        "projects": ranked(by_project),
    }
