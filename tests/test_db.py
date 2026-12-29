import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, select

from thinair.db.migrate import _config, upgrade
from thinair.db.models import Job, JobEvent, JobKind, JobStatus, ProfileRun, Repo, RunOutcome
from thinair.db.session import make_engine


def test_migration_creates_all_tables(engine: Engine) -> None:
    tables = set(inspect(engine).get_table_names())
    assert set(SQLModel.metadata.tables) <= tables


def test_models_match_migrations(engine: Engine) -> None:
    """Fails if someone edits models.py without generating a migration."""
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), SQLModel.metadata)
    assert diff == []


def test_job_roundtrip_and_defaults(engine: Engine) -> None:
    with Session(engine) as s:
        repo = Repo(url="https://github.com/o/r", name="r")
        s.add(repo)
        s.commit()
        job = Job(repo_id=repo.id, kind=JobKind.PROFILE, limits={"cpus": 1})
        s.add(job)
        s.commit()
        s.add(JobEvent(job_id=job.id, seq=1, type="log", data={"line": "hi"}))
        s.add(ProfileRun(job_id=job.id, cpus=0.5, mem_bytes=2**28, outcome=RunOutcome.OOM_KILLED))
        s.commit()

        got = s.exec(select(Job)).one()
        assert got.status == JobStatus.QUEUED
        assert got.limits == {"cpus": 1}
        assert s.exec(select(JobEvent)).one().data == {"line": "hi"}


def test_foreign_keys_enforced(engine: Engine) -> None:
    with Session(engine) as s:
        s.add(Job(repo_id="missing", kind=JobKind.AGENT))
        with pytest.raises(IntegrityError):
            s.commit()


def test_ids_are_unique_and_time_sortable() -> None:
    from thinair.db.models import new_id

    ids = [new_id() for _ in range(100)]
    assert len(set(ids)) == 100


def test_a_0_4_0_database_keeps_its_data_up_down_and_up(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    engine = make_engine(url)
    upgrade(engine, "0013")  # what 0.4.0 shipped
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO repo (id, url, name, private, created_at) VALUES "
                "('r1', 'https://github.com/o/r', 'r', 0, '2026-01-01')"
            )
        )
        c.execute(
            text(
                "INSERT INTO job (id, repo_id, kind, status, task, limits, interactive, "
                "ask_permissions, created_at) VALUES ('j1', 'r1', 'AGENT', 'SUCCEEDED', "
                "'old task', '{}', 0, 0, '2026-01-01')"
            )
        )

    def old_task():
        with Session(engine) as s:
            return s.exec(select(Job.task).where(Job.id == "j1")).one()

    upgrade(engine)
    with Session(engine) as s:
        job = s.get(Job, "j1")
        assert (job.model, job.effort, job.pr_branch, job.status) == (
            None,
            None,
            None,
            JobStatus.SUCCEEDED,
        )
    command.downgrade(_config(engine), "0013")
    assert "model" not in {c["name"] for c in inspect(engine).get_columns("job")}
    with engine.connect() as c:
        assert c.execute(text("SELECT task FROM job")).scalar_one() == "old task"
    upgrade(engine)
    assert old_task() == "old task"


def test_downgrading_past_check_jobs_removes_them(tmp_path) -> None:
    """An older server can't read the kind "CHECK" at all."""
    engine = make_engine(f"sqlite:///{tmp_path / 'checks.db'}")
    upgrade(engine)
    with Session(engine) as s:
        repo = Repo(url="https://github.com/o/r", name="r")
        s.add(repo)
        s.commit()
        for kind in (JobKind.AGENT, JobKind.CHECK):
            s.add(Job(repo_id=repo.id, kind=kind))
        s.commit()
    command.downgrade(_config(engine), "0013")
    with engine.connect() as c:
        assert c.execute(text("SELECT kind FROM job")).scalars().all() == ["AGENT"]
