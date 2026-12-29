from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from stillhead.testing import empty_namespaces

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy import Engine

    from stillhead import ValidatedModule

pytestmark = pytest.mark.integration


@pytest.fixture
def database(postgres: Engine) -> Iterator[Engine]:
    with postgres.begin() as connection:
        connection.execute(text("CREATE SCHEMA cleanup"))
    try:
        yield postgres
    finally:
        with postgres.begin() as connection:
            connection.execute(text("DROP SCHEMA cleanup CASCADE"))


def _create_dependency(database: Engine, dependent: str) -> None:
    with database.begin() as connection:
        connection.execute(text("CREATE TABLE cleanup.notes_extra (id int)"))
        connection.execute(text("CREATE TABLE cleanup.notes_item (id int PRIMARY KEY)"))
        connection.execute(text("INSERT INTO cleanup.notes_item VALUES (42)"))
        if dependent == "report":
            connection.execute(
                text("CREATE VIEW cleanup.report AS SELECT * FROM cleanup.notes_item")
            )
        else:
            connection.execute(
                text(
                    "CREATE TABLE cleanup.orders (item int REFERENCES cleanup.notes_item)"
                )
            )


@pytest.mark.parametrize("dependent", ["report", "orders"])
@pytest.mark.parametrize("phase", ["entry", "exit", "failure"])
def test_external_dependency_blocks_cleanup(
    database: Engine,
    notes: ValidatedModule,
    dependent: str,
    phase: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    if phase == "entry":
        _create_dependency(database, dependent)

    entered = False
    failure = RuntimeError("test failed")
    error = None
    try:
        with empty_namespaces([notes], database, "cleanup"):
            entered = True
            if phase != "entry":
                _create_dependency(database, dependent)
            if phase == "failure":
                raise failure
    except (DBAPIError, RuntimeError) as caught:
        error = caught

    inspector = inspect(database)
    if dependent == "report":
        assert inspector.get_view_names(schema="cleanup") == ["report"]
        with database.connect() as connection:
            assert connection.scalar(text("SELECT id FROM cleanup.report")) == 42
    else:
        keys = inspector.get_foreign_keys("orders", schema="cleanup")
        assert [key["referred_table"] for key in keys] == ["notes_item"]
    assert inspector.has_table("notes_extra", schema="cleanup")
    with database.connect() as connection:
        assert connection.scalar(text("SELECT id FROM cleanup.notes_item")) == 42
    assert entered == (phase != "entry")
    if phase == "failure":
        assert error is failure
        assert dependent in caplog.text
    else:
        assert isinstance(error, DBAPIError)
        assert dependent in str(error.orig)


def test_internal_foreign_keys_and_empty_selection(
    database: Engine, notes: ValidatedModule
) -> None:
    with database.begin() as connection:
        connection.execute(
            text('CREATE TABLE cleanup."notes_A""B" (id int PRIMARY KEY)')
        )
        connection.execute(
            text(
                'CREATE TABLE cleanup.notes_child (id int REFERENCES cleanup."notes_A""B")'
            )
        )
    with empty_namespaces([], database, "cleanup"):
        pass
    assert len(inspect(database).get_table_names(schema="cleanup")) == 2
    with empty_namespaces([notes], database, "cleanup"):
        assert inspect(database).get_table_names(schema="cleanup") == []


def test_failure_still_cleans_up(prefix_engine: Engine, notes: ValidatedModule) -> None:
    with (
        pytest.raises(RuntimeError, match="test failed"),
        empty_namespaces([notes], prefix_engine),
    ):
        with prefix_engine.begin() as connection:
            connection.execute(text("CREATE TABLE notes_item (id int)"))
        raise RuntimeError("test failed")
    assert not inspect(prefix_engine).has_table("notes_item")
