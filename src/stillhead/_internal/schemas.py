from __future__ import annotations

import re
from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy import text

from stillhead.env import _is_autocommit
from stillhead.errors import (
    AutocommitConnection,
    InvalidSchemaName,
    OpenTransaction,
    SchemaNotSupported,
    SchemaUnavailable,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy import Connection

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")

_UNSUPPORTED = "sqlite"


def check_schema(schema: str, dialect: str) -> None:
    """Validate offline SQL against PostgreSQL's default 63-byte limit."""
    _check_identifier(schema, dialect)
    _check_length(schema, 63)


def _check_length(schema: str, limit: int) -> None:
    if len(schema.encode()) > limit:
        raise InvalidSchemaName(schema, _IDENTIFIER.pattern, limit)


def _check_identifier(schema: str, dialect: str) -> None:
    if dialect == _UNSUPPORTED:
        raise SchemaNotSupported(schema)

    if not _IDENTIFIER.fullmatch(schema):
        raise InvalidSchemaName(schema, _IDENTIFIER.pattern)


@contextmanager
def use_schema(connection: Connection, schema: str | None) -> Generator[None]:
    """Set the search path of the connection to one schema, during the block.

    None leaves the connection and any transaction untouched. Otherwise,
    the connection must have no open transaction when the block starts. End
    your transactions inside the block: a transaction that is still open when
    the block ends is rolled back, and an error is raised. After the block, sets
    the previous search path again.

    Requires a transactional connection. PostgreSQL supplies the identifier
    byte limit and must resolve the name exactly for the current role before
    the search path is committed.
    """
    if schema is None:
        yield
        return

    _check_identifier(schema, connection.dialect.name)
    if connection.in_transaction():
        raise OpenTransaction(at_end_of_block=False)
    if _is_autocommit(connection):
        raise AutocommitConnection()

    with connection.begin():
        limit = connection.execute(text("SHOW max_identifier_length")).scalar_one()
        _check_length(schema, int(limit))
        previous = connection.execute(text("SHOW search_path")).scalar_one()
        connection.execute(text(f'SET search_path TO "{schema}"'))
        current = connection.execute(text("SELECT current_schema()")).scalar_one()
        if current != schema:
            raise SchemaUnavailable(schema, current)

    try:
        yield
    finally:
        left_open = connection.in_transaction()
        connection.rollback()
        with connection.begin():
            connection.execute(
                text("SELECT set_config('search_path', :previous, false)"),
                {"previous": previous},
            )

    if left_open:
        raise OpenTransaction(at_end_of_block=True)
