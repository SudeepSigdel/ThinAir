"""Upgrading from 0.4.0 and going back, on a database with task history (log lines and results
that point at tasks). Rebuilding the `job` table fails on such a database."""

from alembic import command
from sqlalchemy import text

from thinair.db.migrate import _config, upgrade
from thinair.db.session import make_engine

SHIPPED = "0013"  # what 0.4.0 has

ROWS = (
    "INSERT INTO repo (id, url, name, private, created_at) VALUES "
    "('r1', 'https://github.com/o/r', 'r', 0, '2026-01-01')",
    "INSERT INTO job (id, repo_id, kind, status, limits, interactive, ask_permissions, "
    "created_at) VALUES ('j1', 'r1', 'AGENT', 'SUCCEEDED', '{}', 0, 0, '2026-01-01')",
    "INSERT INTO job (id, repo_id, kind, status, limits, interactive, ask_permissions, "
    "parent_job_id, created_at) VALUES "
    "('j2', 'r1', 'PR', 'SUCCEEDED', '{}', 0, 0, 'j1', '2026-01-02')",
    "INSERT INTO jobevent (job_id, seq, type, data, ts) VALUES "
    "('j1', 1, 'LOG', '{}', '2026-01-01')",
    "INSERT INTO jobresult (job_id, exit_status, diff_stat) VALUES ('j1', 0, '{}')",
)


def _used_database(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'used.db'}")
    upgrade(engine, SHIPPED)
    with engine.begin() as c:
        for sql in ROWS:
            c.execute(text(sql))
    return engine


def _count(engine, table: str) -> int:
    with engine.connect() as c:
        return c.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608


def test_a_used_database_upgrades_rolls_back_and_upgrades_again(tmp_path) -> None:
    engine = _used_database(tmp_path)
    for step in ("up", "down", "up"):
        if step == "up":
            upgrade(engine)
        else:
            command.downgrade(_config(engine), SHIPPED)
        assert [_count(engine, t) for t in ("job", "jobevent", "jobresult")] == [2, 1, 1], step


def test_check_jobs_are_removed_by_a_rollback_and_new_columns_filled(tmp_path) -> None:
    engine = _used_database(tmp_path)
    upgrade(engine)
    with engine.begin() as c:
        assert c.execute(text("SELECT sum(new_dependencies) FROM job")).scalar_one() == 0
        c.execute(
            text(
                "INSERT INTO job (id, repo_id, kind, status, limits, interactive, "
                "ask_permissions, new_dependencies, parent_job_id, created_at) VALUES "
                "('j3', 'r1', 'CHECK', 'SUCCEEDED', '{}', 0, 0, 0, 'j1', '2026-01-03')"
            )
        )
        c.execute(
            text(
                "INSERT INTO jobevent (job_id, seq, type, data, ts) VALUES "
                "('j3', 1, 'LOG', '{}', '2026-01-03')"
            )
        )
    command.downgrade(_config(engine), SHIPPED)
    assert [_count(engine, t) for t in ("job", "jobevent", "jobresult")] == [2, 1, 1]
