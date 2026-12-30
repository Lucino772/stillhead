from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import MetaData

from stillhead import (
    MigrationStep,
    apply_pending,
    commands,
    define_module,
    iter_pending,
    plan_pending,
)
from stillhead.errors import (
    AutocommitConnection,
    BrokenForeignKeys,
    DatabaseAheadOfBuild,
    OpenTransaction,
)
from tests.integration.conftest import enforcing_foreign_keys

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from stillhead import ValidatedModule

pytestmark = pytest.mark.integration


def test_steps_keep_the_original_plan_in_name_order(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine, tmp_path: Path
) -> None:
    empty = define_module(name="empty", metadata=MetaData(), versions_path=tmp_path)
    modules = [sync, notes, empty]
    apply_pending([notes], prefix_engine)
    with prefix_engine.connect() as connection:
        plans = plan_pending(modules, connection)
        steps = list(iter_pending(iter(modules), connection))
        assert steps == [
            MigrationStep(plan=plans[0], state="skipped"),
            MigrationStep(plan=plans[1], state="skipped"),
            MigrationStep(plan=plans[2], state="started"),
            MigrationStep(plan=plans[2], state="completed"),
        ]
        assert steps[2].plan is steps[3].plan
        assert steps[3].module is sync
        with pytest.raises(FrozenInstanceError):
            steps[3].state = "started"  # pyright: ignore[reportAttributeAccessIssue]
        assert [s.state for s in iter_pending(modules, connection)] == ["skipped"] * 3
        assert list(iter_pending([], connection)) == []
        assert not connection.in_transaction()


def test_bad_last_stamp_prevents_even_the_first_step(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine
) -> None:
    apply_pending([sync], prefix_engine)
    with prefix_engine.connect() as connection:
        connection.exec_driver_sql(
            "UPDATE sync_alembic_version SET version_num = 'bad'"
        )
        connection.commit()
        with pytest.raises(DatabaseAheadOfBuild, match="bad"):
            next(iter_pending([sync, notes], connection))
        assert not connection.in_transaction()
        assert commands.database_revision(notes, connection) is None


def test_break_resume_and_close(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine
) -> None:
    with prefix_engine.connect() as connection:
        steps = iter_pending([sync, notes], connection)
        for step in steps:
            assert (step.module, step.state) == (notes, "started")
            break
        assert not connection.in_transaction()
        assert commands.database_revision(notes, connection) is None
        assert next(steps).state == "completed"
        assert not connection.in_transaction()
        assert commands.database_revision(notes, connection) == "0001_notes"
        assert next(steps).state == "started"
        steps.close()
        assert not connection.in_transaction()
        assert commands.database_revision(sync, connection) is None
        assert list(steps) == []


@pytest.mark.parametrize("paused", [False, True])
def test_caller_transaction_is_untouched(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine, paused: bool
) -> None:
    apply_pending([notes], prefix_engine)
    with prefix_engine.connect() as connection:
        steps = iter_pending([sync], connection)
        if paused:
            assert next(steps).state == "started"
        transaction = connection.begin()
        connection.exec_driver_sql("INSERT INTO notes_note VALUES ('id', 'draft')")
        with pytest.raises(OpenTransaction):
            next(steps)
        assert connection.get_transaction() is transaction
        assert (
            connection.exec_driver_sql("SELECT body FROM notes_note").scalar_one()
            == "draft"
        )
        transaction.rollback()
        assert connection.exec_driver_sql("SELECT * FROM notes_note").all() == []
        assert commands.database_revision(sync, connection) is None


def test_autocommit_fails_before_started(
    notes: ValidatedModule, prefix_engine: Engine
) -> None:
    with prefix_engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as connection:
        with pytest.raises(AutocommitConnection):
            next(iter_pending([notes], connection))
        assert not connection.in_transaction()


def test_postgres_restores_the_path_at_every_step_and_on_failure(
    notes: ValidatedModule, sync: ValidatedModule, postgres: Engine, tmp_path: Path
) -> None:
    (tmp_path / "fail.py").write_text("""
revision = "fail"
down_revision = None

def upgrade():
    raise RuntimeError("revision failed")
""")
    other = define_module(name="other", metadata=MetaData(), versions_path=tmp_path)
    with postgres.connect() as connection:
        before = connection.exec_driver_sql("SHOW search_path").scalar_one()
        connection.exec_driver_sql("CREATE SCHEMA tenant_steps")
        connection.commit()

        def assert_restored() -> None:
            assert not connection.in_transaction()
            assert connection.exec_driver_sql("SHOW search_path").scalar_one() == before
            connection.rollback()

        steps = iter_pending([sync, other, notes], connection, schema="tenant_steps")
        for step in steps:
            assert (step.module, step.state) == (notes, "started")
            break
        assert_restored()
        assert next(steps).state == "completed"
        assert_restored()
        assert next(steps).state == "started"
        assert_restored()
        with pytest.raises(RuntimeError, match="revision failed"):
            next(steps)
        assert_restored()
        assert commands.database_revision(notes, connection) is None
        plans = plan_pending([sync, other, notes], connection, schema="tenant_steps")
        assert [p.current for p in plans] == ["0001_notes", None, None]

        steps = iter_pending([sync, notes], connection, schema="tenant_steps")
        assert next(steps).state == "skipped"
        assert_restored()
        assert next(steps).state == "started"
        steps.close()
        assert_restored()
        connection.exec_driver_sql("DROP SCHEMA tenant_steps CASCADE")
        connection.commit()


def test_sqlite_checks_foreign_keys_and_restores_enforcement(
    notes: ValidatedModule, sqlite_engine: Engine, tmp_path: Path
) -> None:
    (tmp_path / "orphan.py").write_text("""
from alembic import op

revision = "orphan"
down_revision = None

def upgrade():
    op.execute("CREATE TABLE bad_parent (id INTEGER PRIMARY KEY)")
    op.execute("CREATE TABLE bad_child (id INTEGER REFERENCES bad_parent(id))")
    op.execute("INSERT INTO bad_child VALUES (1)")
""")
    bad = define_module(name="bad", metadata=MetaData(), versions_path=tmp_path)
    enforcing_foreign_keys(sqlite_engine)
    with sqlite_engine.connect() as connection:
        steps = iter_pending([notes], connection)
        for state in ("started", "completed"):
            assert next(steps).state == state
            assert not connection.in_transaction()
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            connection.rollback()
        steps.close()
        steps = iter_pending([bad], connection)
        assert next(steps).state == "started"
        with pytest.raises(BrokenForeignKeys, match="bad_child -> bad_parent"):
            next(steps)
        assert not connection.in_transaction()
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        connection.rollback()
        assert plan_pending([bad], connection)[0].current is None
