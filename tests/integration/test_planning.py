from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, replace
from typing import TYPE_CHECKING
from unittest.mock import ANY, patch

import pytest
from sqlalchemy import MetaData, event, inspect, text

from stillhead import (
    MigrationPlan,
    apply_pending,
    commands,
    define_module,
    validate_module,
)
from stillhead._internal.cli import DATABASE_URL_VARIABLE, main
from stillhead.errors import (
    DatabaseAheadOfBuild,
    DuplicateModuleName,
    DuplicateNamespace,
    SchemaNotSupported,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from stillhead import ValidatedModule

pytestmark = pytest.mark.integration

NOTES = "mod_local.notes.module:MODULE"
SYNC = "mod_local.sync.module:MODULE"


def test_planning_reads_each_module_once_without_writing(
    notes: ValidatedModule, sync: ValidatedModule, prefix_engine: Engine, tmp_path: Path
) -> None:
    empty = define_module(name="empty", metadata=MetaData(), versions_path=tmp_path)
    apply_pending([notes], prefix_engine)

    with prefix_engine.connect() as connection:
        statements: list[str] = []

        @event.listens_for(connection, "before_cursor_execute")
        def record(_conn: object, _cursor: object, statement: str, *_: object) -> None:
            statements.append(statement)

        with patch.object(
            commands, "database_revision", wraps=commands.database_revision
        ) as read:
            plans = apply_pending(iter([sync, notes, empty]), connection, dry_run=True)
        assert [call.args[0] for call in read.call_args_list] == [empty, notes, sync]
        assert all(sql.startswith(("SELECT", "PRAGMA")) for sql in statements)
        assert not connection.in_transaction()
        assert plans == (
            MigrationPlan(
                module=validate_module(empty), current=None, head=None, pending=()
            ),
            MigrationPlan(
                module=notes, current="0001_notes", head="0001_notes", pending=()
            ),
            MigrationPlan(
                module=sync, current=None, head="0001_sync", pending=("0001_sync",)
            ),
        )
        with pytest.raises(FrozenInstanceError):
            plans[0].pending = ("another",)  # pyright: ignore[reportAttributeAccessIssue]
        assert set(inspect(connection).get_table_names()) == {
            "notes_note",
            notes.version_table,
        }
        assert commands.database_revision(notes, connection) == "0001_notes"


def test_a_stamp_requires_revisions_on_disk(
    notes: ValidatedModule, prefix_engine: Engine, tmp_path: Path
) -> None:
    apply_pending([notes], prefix_engine)
    with prefix_engine.connect() as connection:
        with pytest.raises(DatabaseAheadOfBuild) as raised:
            apply_pending(
                [replace(notes, versions_path=tmp_path)], connection, dry_run=True
            )
        assert raised.value.head is None
        assert raised.value.stamped == "0001_notes"
        assert not connection.in_transaction()


def test_pending_revisions_reads_the_stamp_once_per_call(
    notes: ValidatedModule, prefix_engine: Engine
) -> None:
    with (
        prefix_engine.connect() as connection,
        patch.object(
            commands, "database_revision", wraps=commands.database_revision
        ) as read,
    ):
        assert commands.pending_revisions(notes, connection) == (
            None,
            "0001_notes",
            ("0001_notes",),
        )
        read.assert_called_once_with(notes, connection)
        assert not connection.in_transaction()


def test_status_uses_one_inspection_per_module(
    notes: ValidatedModule,
    sqlite_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    apply_pending([notes], sqlite_engine)
    monkeypatch.setenv(DATABASE_URL_VARIABLE, str(sqlite_engine.url))
    arguments = ["status", "--module", SYNC, "--module", NOTES]
    with (
        patch.object(
            commands, "database_revision", wraps=commands.database_revision
        ) as read,
        patch.object(commands, "script_head") as head,
    ):
        assert main(arguments) == 0
    assert [call.args[0].name for call in read.call_args_list] == ["notes", "sync"]
    head.assert_not_called()
    lines = capsys.readouterr().out.splitlines()
    assert [" ".join(line.split()) for line in lines] == [
        "notes db=0001_notes head=0001_notes up to date",
        "sync db=(none) head=0001_sync 1 pending",
    ]


def test_cli_plan_includes_current_pending_and_empty_modules(
    notes: ValidatedModule,
    sync: ValidatedModule,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = define_module(name="empty", metadata=MetaData(), versions_path=tmp_path)
    monkeypatch.setattr("mod_local.notes.module.EMPTY", empty, raising=False)
    database = tmp_path / "plan.db"
    url = f"sqlite:///{database}"
    monkeypatch.setenv(DATABASE_URL_VARIABLE, url)
    apply_pending([notes], url)
    before = database.read_bytes()

    arguments = ["plan", "--module", SYNC, "--module", NOTES]
    arguments.extend(["--module", "mod_local.notes.module:EMPTY"])
    with patch("stillhead._internal.cli.apply_pending", wraps=apply_pending) as planner:
        assert main(arguments) == 0
        planner.assert_called_once_with([sync, notes, empty], ANY, dry_run=True)
    lines = capsys.readouterr().out.splitlines()
    assert [" ".join(line.split()) for line in lines] == [
        "empty db=(none) head=(none) up to date",
        "notes db=0001_notes head=0001_notes up to date",
        "sync db=(none) head=0001_sync 1 pending",
        "0001_sync",
    ]

    assert main([*arguments, "--json"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == [
        {"module": "empty", "current": None, "head": None, "pending": []},
        {
            "module": "notes",
            "current": "0001_notes",
            "head": "0001_notes",
            "pending": [],
        },
        {
            "module": "sync",
            "current": None,
            "head": "0001_sync",
            "pending": ["0001_sync"],
        },
    ]
    assert database.read_bytes() == before


def test_only_plan_validates_the_modules_together(
    sqlite_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(DATABASE_URL_VARIABLE, str(sqlite_engine.url))
    repeated = ["--module", NOTES] * 2
    assert main(["plan", "--json", *repeated]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "two modules have the name 'notes'" in output.err

    assert main(["status", *repeated]) == 0
    assert capsys.readouterr().out.count("1 pending") == 2


def test_cli_plan_prints_no_partial_json_on_an_incompatible_stamp(
    sync: ValidatedModule,
    sqlite_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(DATABASE_URL_VARIABLE, str(sqlite_engine.url))
    apply_pending([sync], sqlite_engine)
    with sqlite_engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE sync_alembic_version SET version_num = 'future'"
        )

    arguments = ["plan", "--json", "--module", NOTES, "--module", SYNC]
    assert main(arguments) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "module 'sync' has the stamp 'future'" in output.err


def test_pending_revisions_and_plan_include_the_other_branch_alembic_upgrades(
    prefix_engine: Engine, tmp_path: Path
) -> None:
    # The IDs deliberately sort in a different order from the upgrades.
    for revision, parent in [
        ("start", None),
        ("zulu", "start"),
        ("alpha", "start"),
        ("joined", ("zulu", "alpha")),
        ("finish", "joined"),
    ]:
        (tmp_path / f"{revision}.py").write_text(f"""
from alembic import op

revision = {revision!r}
down_revision = {parent!r}

def upgrade():
    op.get_bind().info["applied"].append(revision)

def downgrade():
    raise AssertionError("unexpected downgrade")
""")
    module = validate_module(
        define_module(name="example", metadata=MetaData(), versions_path=tmp_path)
    )
    with prefix_engine.connect() as connection:
        applied: list[str] = []
        connection.info["applied"] = applied
        (fresh,) = apply_pending([module], connection, dry_run=True)
        _, _, pending = commands.pending_revisions(module, connection)
        assert pending == fresh.pending[::-1]
        commands.upgrade(module, connection, "zulu")
        applied.clear()

        current, head, pending = commands.pending_revisions(module, connection)
        assert pending == ("finish", "joined", "alpha")
        (plan,) = apply_pending([module], connection, dry_run=True)
        assert applied == []
        assert current == plan.current == "zulu"
        assert head == plan.head == "finish"
        assert plan.pending == ("alpha", "joined", "finish")
        commands.upgrade(module, connection)
        assert tuple(applied) == plan.pending
        assert tuple(reversed(applied)) == pending
        del connection.info["applied"]
        assert commands.database_revision(module, connection) == plan.head


@pytest.mark.parametrize("stamp", ["missing", "head", "0001"])
def test_planning_preserves_the_callers_transaction_even_on_error(
    notes: ValidatedModule, prefix_engine: Engine, stamp: str
) -> None:
    apply_pending([notes], prefix_engine)
    with prefix_engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql("DELETE FROM notes_alembic_version")
        (plan,) = apply_pending([notes], connection, dry_run=True)
        assert plan.current is None
        assert plan.pending == ("0001_notes",)
        assert connection.get_transaction() is transaction

        connection.execute(
            text("INSERT INTO notes_alembic_version VALUES (:stamp)"), {"stamp": stamp}
        )
        with pytest.raises(DatabaseAheadOfBuild) as raised:
            apply_pending([notes], connection, dry_run=True)
        assert raised.value.stamped == stamp
        assert raised.value.module == "notes"
        assert connection.get_transaction() is transaction
        assert commands.database_revision(notes, connection) == stamp
        transaction.rollback()
        assert commands.database_revision(notes, connection) == "0001_notes"


def test_invalid_module_sets_fail_before_inspection(
    notes: ValidatedModule, sqlite_engine: Engine
) -> None:
    with sqlite_engine.connect() as connection:
        assert apply_pending([], connection, dry_run=True) == ()
        with pytest.raises(DuplicateModuleName):
            apply_pending([notes, notes], connection, schema="orders", dry_run=True)
        with pytest.raises(DuplicateNamespace):
            apply_pending(
                [notes, replace(notes, name="other")],
                connection,
                schema="orders",
                dry_run=True,
            )
        with pytest.raises(SchemaNotSupported):
            apply_pending([notes], connection, schema="orders", dry_run=True)
    with pytest.raises(DuplicateModuleName):
        apply_pending([notes, notes], "invalid URL")
