from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, event, inspect, select, text

from stillhead import apply_pending, commands, use_schema
from stillhead._internal.cli import DATABASE_URL_VARIABLE, main
from stillhead.errors import (
    AutocommitConnection,
    DatabaseAheadOfBuild,
    InvalidSchemaName,
    OpenTransaction,
)
from stillhead.testing import (
    assert_migrations_match_models,
    empty_namespaces,
)

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine

    from stillhead import ValidatedModule

pytestmark = pytest.mark.integration


@pytest.fixture
def two_schemas(postgres: Engine) -> Engine:
    with postgres.begin() as connection:
        for schema in ("tenant_a", "tenant_b"):
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.execute(text(f"CREATE SCHEMA {schema}"))
    return postgres


def _search_path(connection: Connection) -> str:
    """Read the search path, and end the transaction that the read starts."""
    value = connection.execute(text("SHOW search_path")).scalar_one()
    connection.rollback()
    return value


def _tables_in(postgres: Engine, schema: str) -> set[str]:
    with postgres.connect() as connection:
        return set(inspect(connection).get_table_names(schema=schema))


# --- What it refuses --------------------------------------------------------


@pytest.mark.parametrize(
    "schema", ["Orders", "1orders", "or-ders", "", "a b", "orders\n"]
)
def test_refuses_a_name_that_is_not_safe_to_interpolate(
    schema: str, postgres: Engine
) -> None:
    with (
        postgres.connect() as connection,
        pytest.raises(InvalidSchemaName),
        use_schema(connection, schema),
    ):
        pass


def test_refuses_a_name_that_would_close_the_quoting(postgres: Engine) -> None:
    with (
        postgres.connect() as connection,
        pytest.raises(InvalidSchemaName),
        use_schema(connection, 'public"; DROP SCHEMA "orders'),
    ):
        pass


# --- What it does -----------------------------------------------------------


def test_planning_restores_the_search_path_even_on_a_bad_stamp(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    apply_pending([notes], two_schemas, schema="tenant_a")
    with two_schemas.connect() as connection:
        before = _search_path(connection)
        (tenant_a,) = apply_pending(
            [notes], connection, schema="tenant_a", dry_run=True
        )
        assert tenant_a.current == "0001_notes"
        assert tenant_a.pending == ()
        assert not connection.in_transaction()
        assert _search_path(connection) == before

        (tenant_b,) = apply_pending(
            [notes], connection, schema="tenant_b", dry_run=True
        )
        assert tenant_b.current is None
        assert tenant_b.pending == ("0001_notes",)

        with connection.begin() as transaction:
            assert inspect(connection).get_table_names(schema="tenant_b") == []
            connection.exec_driver_sql(
                "UPDATE tenant_a.notes_alembic_version SET version_num = 'unknown'"
            )
            with pytest.raises(OpenTransaction):
                apply_pending([notes], connection, schema="tenant_b", dry_run=True)
            assert connection.get_transaction() is transaction

        with pytest.raises(DatabaseAheadOfBuild, match="unknown"):
            apply_pending([notes], connection, schema="tenant_a", dry_run=True)
        assert not connection.in_transaction()
        assert _search_path(connection) == before


def test_cli_plan_reads_only_the_selected_schema(
    notes: ValidatedModule,
    two_schemas: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    apply_pending([notes], two_schemas, schema="tenant_a")
    monkeypatch.setenv(
        DATABASE_URL_VARIABLE, two_schemas.url.render_as_string(hide_password=False)
    )
    arguments = [
        "plan",
        "--json",
        "--module",
        "mod_local.notes.module:MODULE",
        "--schema",
    ]
    assert main([*arguments, "tenant_a"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["current"] == "0001_notes"
    assert main([*arguments, "tenant_b"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["pending"] == ["0001_notes"]
    assert _tables_in(two_schemas, "tenant_b") == set()


def test_migrations_land_in_the_schema_the_block_names(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    apply_pending([notes], two_schemas, schema="tenant_a")

    assert _tables_in(two_schemas, "tenant_a") == {
        "notes_note",
        "notes_alembic_version",
    }
    assert _tables_in(two_schemas, "tenant_b") == set()


def test_the_same_modules_serve_two_schemas_independently(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    for schema in ("tenant_a", "tenant_b"):
        apply_pending([notes], two_schemas, schema=schema)

    for schema in ("tenant_a", "tenant_b"):
        assert "notes_note" in _tables_in(two_schemas, schema)

    with two_schemas.connect() as connection, use_schema(connection, "tenant_a"):
        assert commands.database_revision(notes, connection) == "0001_notes"


def test_the_setting_is_restored_and_siblings_are_untouched(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    with two_schemas.connect() as connection:
        before = _search_path(connection)

        with use_schema(connection, "tenant_a"):
            assert _search_path(connection) == "tenant_a"

        assert _search_path(connection) == before

    with two_schemas.connect() as sibling:
        assert _search_path(sibling) != "tenant_a"


def test_the_setting_is_restored_after_a_failure(two_schemas: Engine) -> None:
    with two_schemas.connect() as connection:
        before = _search_path(connection)

        with pytest.raises(ZeroDivisionError), use_schema(connection, "tenant_a"):
            _ = 1 / 0

        assert _search_path(connection) == before


def test_the_setting_survives_the_commits_a_migration_makes(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    with two_schemas.connect() as connection, use_schema(connection, "tenant_a"):
        commands.upgrade(notes, connection)
        connection.commit()

        assert _search_path(connection) == "tenant_a"

    assert "notes_note" in _tables_in(two_schemas, "tenant_a")


def test_autogenerate_agrees_with_the_models_inside_the_schema(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    with empty_namespaces([notes], two_schemas, "tenant_a"):
        assert_migrations_match_models(notes, two_schemas, "tenant_a")


def test_a_table_outside_the_schema_is_invisible(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    with two_schemas.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS public.notes_note"))
        connection.execute(
            text("CREATE TABLE public.notes_note (id varchar(36) primary key)")
        )

    try:
        apply_pending([notes], two_schemas, schema="tenant_a")
        assert_migrations_match_models(notes, two_schemas, "tenant_a")
    finally:
        with two_schemas.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS public.notes_note"))


def test_a_command_refuses_an_uncommitted_search_path(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    """Ending that transaction would undo the search path, and migrate the wrong schema."""
    with two_schemas.connect() as connection:
        connection.execute(text("SET search_path TO tenant_a"))

        with pytest.raises(OpenTransaction):
            commands.upgrade(notes, connection)

        assert connection.execute(text("SHOW search_path")).scalar_one() == "tenant_a"

    assert _tables_in(two_schemas, "tenant_a") == set()
    assert "notes_note" not in _tables_in(two_schemas, "public")


def test_the_block_refuses_a_connection_with_an_open_transaction(
    two_schemas: Engine,
) -> None:
    with two_schemas.connect() as connection:
        connection.execute(text("SELECT 1"))

        with pytest.raises(OpenTransaction), use_schema(connection, "tenant_a"):
            pass

        assert connection.in_transaction()


def test_the_block_rolls_back_and_reports_an_open_transaction(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    apply_pending([notes], two_schemas, schema="tenant_a")
    note = notes.metadata.tables["notes_note"]

    with two_schemas.connect() as connection:
        before = _search_path(connection)

        with pytest.raises(OpenTransaction), use_schema(connection, "tenant_a"):
            connection.execute(note.insert(), [{"id": "n1", "body": "left open"}])

        assert _search_path(connection) == before
        with use_schema(connection, "tenant_a"):
            assert connection.execute(select(note.c.id)).all() == []
            connection.rollback()


def test_the_block_reports_a_read_that_is_left_open(
    notes: ValidatedModule, two_schemas: Engine
) -> None:
    apply_pending([notes], two_schemas, schema="tenant_a")
    note = notes.metadata.tables["notes_note"]

    with (
        two_schemas.connect() as connection,
        pytest.raises(OpenTransaction),
        use_schema(connection, "tenant_a"),
    ):
        connection.execute(select(note.c.id)).all()


def test_only_the_exact_limit_name_can_write_to_its_schema(postgres: Engine) -> None:
    with postgres.connect() as connection:
        limit = int(
            connection.exec_driver_sql("SHOW max_identifier_length").scalar_one()
        )
        prefix = "t" * limit
        connection.exec_driver_sql(f"CREATE SCHEMA {prefix}")
        connection.commit()

        with use_schema(connection, prefix):
            connection.exec_driver_sql("CREATE TABLE entries (tenant text)")
            connection.commit()

        rejected = []
        for name in (prefix + "a", prefix + "b"):
            try:
                with use_schema(connection, name):
                    connection.execute(
                        text("INSERT INTO entries VALUES (:name)"), {"name": name}
                    )
                    connection.commit()
            except InvalidSchemaName as error:
                assert f"{limit} bytes" in str(error)
                rejected.append(name)
            assert not connection.in_transaction()

        assert (
            connection.exec_driver_sql(f"SELECT tenant FROM {prefix}.entries").all()
            == []
        )
        assert rejected == [prefix + "a", prefix + "b"]


@pytest.mark.parametrize("denied", [False, True], ids=["missing", "no_usage"])
def test_unavailable_schema_rolls_back_before_yielding(
    two_schemas: Engine, denied: bool
) -> None:
    pool = create_engine(two_schemas.url, pool_size=1, max_overflow=0)
    schema = "tenant_a" if denied else "missing_tenant"
    try:
        with pool.connect() as connection:
            if denied:
                connection.exec_driver_sql("CREATE ROLE restricted_tenant")
                connection.exec_driver_sql("SET ROLE restricted_tenant")
            connection.exec_driver_sql("SET search_path TO public, tenant_b")
            pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            connection.commit()
            before = _search_path(connection)
            commits = []
            event.listen(connection, "commit", commits.append)

            with (
                pytest.raises(ValueError, match=schema),
                use_schema(connection, schema),
            ):
                selected = connection.exec_driver_sql(
                    "SELECT current_schema()"
                ).scalar_one()
                pytest.fail(f"yielded with current_schema() = {selected!r}")

            assert not connection.in_transaction()
            assert not commits
            assert _search_path(connection) == before

        with pool.connect() as borrower:
            assert (
                borrower.exec_driver_sql("SELECT pg_backend_pid()").scalar_one() == pid
            )
            assert _search_path(borrower) == before
    finally:
        pool.dispose()


def test_refuses_autocommit_before_changing_the_path(two_schemas: Engine) -> None:
    engine = two_schemas.execution_options(isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        before = _search_path(connection)
        with pytest.raises(AutocommitConnection), use_schema(connection, "tenant_a"):
            pass
        assert _search_path(connection) == before
