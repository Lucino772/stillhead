from __future__ import annotations

from contextlib import ExitStack, closing
from typing import TYPE_CHECKING

from sqlalchemy import Connection, Engine, create_engine

from stillhead._internal.commands import pending_revisions, upgrade
from stillhead._internal.module import MigrationPlan, MigrationStep
from stillhead._internal.schemas import use_schema
from stillhead._internal.validation import validate_module_set
from stillhead.env import _is_autocommit
from stillhead.errors import AutocommitConnection, OpenTransaction

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from stillhead._internal.module import ModuleMigrations


def apply_pending(
    modules: Iterable[ModuleMigrations],
    target: Engine | Connection | str,
    *,
    schema: str | None = None,
    dry_run: bool = False,
) -> tuple[MigrationPlan, ...]:
    """Return each module's original plan in name order and apply it unless dry_run.

    Check every stamp before upgrading. A later failure can leave earlier modules
    committed. Only one process should run migrations at a time.
    """
    with closing(
        iter_pending(modules, target, schema=schema, dry_run=dry_run)
    ) as steps:
        return tuple(
            step.plan
            for step in steps
            if step.state in ("completed", "skipped", "planned")
        )


def iter_pending(
    modules: Iterable[ModuleMigrations],
    target: Engine | Connection | str,
    *,
    schema: str | None = None,
    dry_run: bool = False,
) -> Generator[MigrationStep]:
    """Yield progress for each module, keeping the original plan at every step.

    Resume after "started" to upgrade. Dry runs yield "planned" for pending
    modules. Close the iterator if stopping early to release resources it owns.
    A dry run without a schema can use an existing transaction.
    """
    listed = validate_module_set(sorted(modules, key=lambda module: module.name))
    with ExitStack() as stack:
        if isinstance(target, Connection):
            conn = target
        else:
            if isinstance(target, str):
                engine = create_engine(target)
                stack.callback(engine.dispose)
            else:
                engine = target
            conn = stack.enter_context(engine.connect())

        if not dry_run:
            if conn.in_transaction():
                raise OpenTransaction(at_end_of_block=False)
            if _is_autocommit(conn):
                raise AutocommitConnection

        # Check every stamp and restore the search path before the first yield.
        plans: list[MigrationPlan] = []
        with use_schema(conn, schema):
            for module in listed:
                current, head, pending = pending_revisions(module, conn)
                plans.append(
                    MigrationPlan(
                        module=module,
                        current=current,
                        head=head,
                        pending=pending[::-1],
                    )
                )

        for plan in plans:
            if not plan.pending:
                yield MigrationStep(plan=plan, state="skipped")
            elif dry_run:
                yield MigrationStep(plan=plan, state="planned")
            else:
                yield MigrationStep(plan=plan, state="started")
                with use_schema(conn, schema):
                    upgrade(plan.module, conn)
                yield MigrationStep(plan=plan, state="completed")
