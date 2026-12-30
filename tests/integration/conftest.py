from __future__ import annotations

import os
from typing import TYPE_CHECKING, NoReturn

import pytest
from docker.errors import DockerException
from sqlalchemy import create_engine, event, inspect, text
from testcontainers.community.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy import Engine

POSTGRES_IMAGE = "postgres:18-alpine"


def unavailable(reason: str) -> NoReturn:
    if os.environ.get("STILLHEAD_STRICT_INTEGRATION") == "1":
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)


def pytest_itemcollected(item: pytest.Item) -> None:
    """Label JUnit cases before setup so skips and fixture errors count too."""
    if not isinstance(item, pytest.Function):
        return
    # prefix_engine requests its backend dynamically via getfixturevalue.
    callspec = getattr(item, "callspec", None)
    if "postgres" in item.fixturenames or (
        callspec and callspec.params.get("prefix_engine") == "postgres"
    ):
        item.user_properties.append(("integration", "postgres"))
    if "frozen_application" in item.fixturenames:
        item.user_properties.append(("integration", "frozen"))


@pytest.fixture(scope="session")
def postgres() -> Iterator[Engine]:
    """Start Postgres 18 in Docker."""
    try:
        container = PostgresContainer(POSTGRES_IMAGE, driver="psycopg")
        container.start()
    except (DockerException, OSError) as error:
        unavailable(f"Cannot start {POSTGRES_IMAGE}. Check Docker. {error}")

    started = create_engine(container.get_connection_url())
    try:
        yield started
    finally:
        started.dispose()
        container.stop()


def enforcing_foreign_keys(engine: Engine) -> Engine:
    """Turn SQLite foreign key checks on for each connection, as an application does."""

    @event.listens_for(engine, "connect")
    def _enable(dbapi_connection: object, _record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine


@pytest.fixture
def sqlite_engine(tmp_path: Path) -> Iterator[Engine]:
    """An engine on a new SQLite file."""
    started = create_engine(f"sqlite+pysqlite:///{tmp_path / 'local.db'}")
    try:
        yield started
    finally:
        started.dispose()


@pytest.fixture(params=["sqlite", "postgres"])
def prefix_engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    """An engine on the default schema, of SQLite or of Postgres."""
    if request.param == "sqlite":
        yield request.getfixturevalue("sqlite_engine")
        return

    engine: Engine = request.getfixturevalue("postgres")
    _empty_the_default_schema(engine)
    try:
        yield engine
    finally:
        _empty_the_default_schema(engine)


@pytest.fixture
def schema_engine(postgres: Engine) -> Engine:
    """An engine on Postgres."""
    return postgres


def _empty_the_default_schema(engine: Engine) -> None:
    """Drop each table in the public schema."""
    with engine.connect() as connection:
        for table in inspect(connection).get_table_names(schema="public"):
            connection.execute(text(f'DROP TABLE IF EXISTS public."{table}" CASCADE'))
        connection.commit()
