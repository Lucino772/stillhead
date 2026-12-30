from __future__ import annotations

from contextlib import closing
from dataclasses import FrozenInstanceError
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from sqlalchemy import MetaData, event, inspect

from stillhead import (
    MigrationStep,
    apply_pending,
    commands,
    define_module,
    iter_pending,
)
from stillhead.errors import (
    AutocommitConnection,
    BrokenForeignKeys,
    DatabaseAheadOfBuild,
    DuplicateModuleName,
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
        plans = apply_pending(modules, connection, dry_run=True)
        assert list(iter_pending(modules, connection, dry_run=True)) == [
            MigrationStep(plan=plans[0], state="skipped"),
            MigrationStep(plan=plans[1], state="skipped"),
            MigrationStep(plan=plans[2], state="planned"),
        ]
        assert commands.database_revision(sync, connection) is None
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


def test_apply_returns_one_original_plan_per_module(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine
) -> None:
    modules = [sync, notes]
    apply_pending([notes], prefix_engine)
    before = apply_pending(iter(modules), prefix_engine, dry_run=True)
    assert [p.module for p in before] == [notes, sync]
    assert [p.pending for p in before] == [(), ("0001_sync",)]
    with prefix_engine.connect() as connection:
        assert apply_pending(modules, connection) == before
        assert not connection.in_transaction()
        assert commands.database_revision(sync, connection) == "0001_sync"
    after = apply_pending(modules, prefix_engine)
    assert [p.current for p in after] == ["0001_notes", "0001_sync"]
    assert all(not p.pending for p in after)
    assert apply_pending([], prefix_engine) == ()


def test_validation_precedes_engine_creation_or_checkout(
    notes: ValidatedModule, sqlite_engine: Engine
) -> None:
    with (
        patch("stillhead._internal.boot.create_engine") as create,
        patch.object(sqlite_engine, "connect") as connect,
    ):
        for target in ("sqlite://", sqlite_engine):
            with pytest.raises(DuplicateModuleName):
                apply_pending([notes, notes], target)
            with pytest.raises(DuplicateModuleName):
                next(iter_pending([notes, notes], target, dry_run=True))
        create.assert_not_called()
        connect.assert_not_called()


@pytest.mark.parametrize("use_url", [False, True])
def test_closing_releases_only_owned_resources(
    notes: ValidatedModule, sqlite_engine: Engine, use_url: bool
) -> None:
    events: list[str] = []
    event.listen(sqlite_engine, "checkout", lambda *_: events.append("checkout"))
    event.listen(sqlite_engine, "checkin", lambda *_: events.append("checkin"))
    event.listen(sqlite_engine, "engine_disposed", lambda *_: events.append("disposed"))
    target = str(sqlite_engine.url) if use_url else sqlite_engine
    with patch("stillhead._internal.boot.create_engine", return_value=sqlite_engine):
        with closing(iter_pending([notes], target)) as steps:
            assert events == []
            for step in steps:
                assert step.state == "started"
                break
            assert events == ["checkout"]
        assert events == ["checkout", "checkin"] + (["disposed"] if use_url else [])
        assert list(steps) == []
    assert inspect(sqlite_engine).get_table_names() == []


def test_url_engine_is_disposed_even_when_checkout_fails(
    notes: ValidatedModule, sqlite_engine: Engine
) -> None:
    with (
        patch("stillhead._internal.boot.create_engine", return_value=sqlite_engine),
        patch.object(sqlite_engine, "connect", side_effect=RuntimeError("checkout")),
        patch.object(sqlite_engine, "dispose", wraps=sqlite_engine.dispose) as dispose,
        pytest.raises(RuntimeError, match="checkout"),
    ):
        apply_pending([notes], str(sqlite_engine.url))
    dispose.assert_called_once_with()


def test_url_dry_run_and_failure_release_resources(
    notes: ValidatedModule, sqlite_engine: Engine
) -> None:
    url = str(sqlite_engine.url)
    (plan,) = apply_pending([notes], url, dry_run=True)
    assert plan.pending == ("0001_notes",)
    assert inspect(sqlite_engine).get_table_names() == []
    assert apply_pending([notes], url) == (plan,)
    with sqlite_engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE notes_alembic_version SET version_num = 'bad'"
        )

    with (
        patch("stillhead._internal.boot.create_engine", return_value=sqlite_engine),
        patch.object(sqlite_engine, "dispose", wraps=sqlite_engine.dispose) as dispose,
        pytest.raises(DatabaseAheadOfBuild, match="bad"),
    ):
        apply_pending([notes], url)
    dispose.assert_called_once_with()


@pytest.mark.parametrize("dry_run", [False, True])
def test_bad_last_stamp_prevents_even_the_first_step(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine, dry_run: bool
) -> None:
    apply_pending([sync], prefix_engine)
    with prefix_engine.connect() as connection:
        connection.exec_driver_sql(
            "UPDATE sync_alembic_version SET version_num = 'bad'"
        )
        connection.commit()
        with pytest.raises(DatabaseAheadOfBuild, match="bad"):
            next(iter_pending([sync, notes], connection, dry_run=dry_run))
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
        assert next(iter_pending([notes], connection, dry_run=True)).state == "planned"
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

        with closing(
            iter_pending([notes], connection, schema="tenant_steps", dry_run=True)
        ) as preview:
            assert next(preview).state == "planned"
            assert_restored()
            transaction = connection.begin()
        assert connection.get_transaction() is transaction
        transaction.rollback()
        assert_restored()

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
        plans = apply_pending(
            [sync, other, notes], connection, schema="tenant_steps", dry_run=True
        )
        assert [p.current for p in plans] == ["0001_notes", None, None]

        steps = iter_pending([sync, notes], connection, schema="tenant_steps")
        assert next(steps).state == "skipped"
        assert_restored()
        assert next(steps).state == "started"
        assert_restored()
        transaction = connection.begin()
        with pytest.raises(OpenTransaction):
            next(steps)
        assert connection.get_transaction() is transaction
        transaction.rollback()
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
        assert apply_pending([bad], connection, dry_run=True)[0].current is None
