from __future__ import annotations

from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING

from sqlalchemy import Engine, create_engine

from stillhead._internal.commands import pending_revisions, upgrade
from stillhead._internal.module import MigrationPlan, MigrationStep
from stillhead._internal.schemas import use_schema
from stillhead._internal.validation import validate_module_set
from stillhead.env import _is_autocommit
from stillhead.errors import AutocommitConnection, OpenTransaction

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from sqlalchemy import Connection

    from stillhead._internal.module import ModuleMigrations, ValidatedModule


def _validate_in_order(modules: Iterable[ModuleMigrations]) -> list[ValidatedModule]:
    return validate_module_set(sorted(modules, key=lambda module: module.name))


def plan_pending(
    modules: Iterable[ModuleMigrations],
    connection: Connection,
    *,
    schema: str | None = None,
) -> tuple[MigrationPlan, ...]:
    """Inspect every module in name order without running migrations.

    A missing stamp or head is None. A stamp absent from this build raises
    DatabaseAheadOfBuild. The connection stays open. Without a schema, any
    existing transaction stays open too. A schema requires an idle connection.
    """
    return _plans(_validate_in_order(modules), connection, schema)


def _plans(
    modules: Iterable[ValidatedModule], connection: Connection, schema: str | None
) -> tuple[MigrationPlan, ...]:
    plans = []
    with use_schema(connection, schema) if schema is not None else nullcontext():
        for module in modules:
            current, head, pending = pending_revisions(module, connection)
            plans.append(
                MigrationPlan(
                    module=module, current=current, head=head, pending=pending[::-1]
                )
            )
    return tuple(plans)


def iter_pending(
    modules: Iterable[ModuleMigrations],
    connection: Connection,
    *,
    schema: str | None = None,
) -> Generator[MigrationStep]:
    """Check every stamp, then apply modules in name order on an idle connection.

    Resume after "started" to run the upgrade. A successful upgrade yields
    "completed". A module with no pending revisions yields only "skipped".
    Errors propagate and the caller keeps the connection.
    """
    listed = _validate_in_order(modules)
    if connection.in_transaction():
        raise OpenTransaction(at_end_of_block=False)
    if _is_autocommit(connection):
        raise AutocommitConnection
    yield from _iter_pending(listed, connection, schema)


def _iter_pending(
    modules: Iterable[ValidatedModule], connection: Connection, schema: str | None
) -> Generator[MigrationStep]:
    for plan in _plans(modules, connection, schema):
        if not plan.pending:
            yield MigrationStep(plan=plan, state="skipped")
            continue

        yield MigrationStep(plan=plan, state="started")
        # A caller can keep the iterator suspended indefinitely at either yield.
        with use_schema(connection, schema) if schema is not None else nullcontext():
            upgrade(plan.module, connection)
        yield MigrationStep(plan=plan, state="completed")


def apply_pending(
    modules: Iterable[ModuleMigrations],
    target: Engine | str,
    *,
    schema: str | None = None,
) -> None:
    """Apply the pending revisions of each module, up to head.

    Checks all module stamps in name order before the first upgrade. Does nothing
    when no revision is pending. Accepts an engine or a URL, and disposes of
    the engine that it makes from a URL.

    Upgrades are not atomic across modules. A failure inside a revision
    can leave earlier modules committed.

    Does not lock the database: only one process can apply migrations at a
    time. Raises an error when a stamp is not a revision of this build.
    """
    listed = _validate_in_order(modules)
    with _with_engine(target) as engine, engine.connect() as connection:
        for _ in _iter_pending(listed, connection, schema):
            pass


@contextmanager
def _with_engine(target: Engine | str):
    if isinstance(target, Engine):
        yield target
    else:
        engine = create_engine(target)
        try:
            yield engine
        finally:
            engine.dispose()
