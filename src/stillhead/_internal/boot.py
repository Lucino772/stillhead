from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import Engine, create_engine

from stillhead._internal.commands import _pending_history, upgrade
from stillhead._internal.schemas import use_schema
from stillhead._internal.validation import validate_module_set

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy import Connection

    from stillhead._internal.module import ModuleMigrations, ValidatedModule


@dataclass(frozen=True, slots=True, kw_only=True)
class MigrationPlan:
    """One module's stamp, head and pending revisions in upgrade order."""

    module: ValidatedModule
    current: str | None
    head: str | None
    pending: tuple[str, ...]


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
    listed = _validated_modules(modules)
    with use_schema(connection, schema) if schema is not None else nullcontext():
        return _plans(listed, connection)


def _validated_modules(modules: Iterable[ModuleMigrations]) -> list[ValidatedModule]:
    return validate_module_set(sorted(modules, key=lambda module: module.name))


def _plans(
    modules: Iterable[ValidatedModule], connection: Connection
) -> tuple[MigrationPlan, ...]:
    plans = []
    for module in modules:
        # Like Alembic upgrade, include other branches needed to reach a merge.
        current, head, pending = _pending_history(
            module, connection, implicit_base=True
        )
        plans.append(
            MigrationPlan(
                module=module, current=current, head=head, pending=pending[::-1]
            )
        )
    return tuple(plans)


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
    listed = _validated_modules(modules)

    with ExitStack() as stack:
        engine = stack.enter_context(_with_engine(target))
        connection = stack.enter_context(engine.connect())
        if schema is not None:
            stack.enter_context(use_schema(connection, schema))

        for plan in _plans(listed, connection):
            if plan.pending:
                upgrade(plan.module, connection)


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
