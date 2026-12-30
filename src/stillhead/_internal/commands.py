from __future__ import annotations

import os
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError
from sqlalchemy.engine import make_url

from stillhead._internal.schemas import check_schema
from stillhead.errors import DatabaseAheadOfBuild

if TYPE_CHECKING:
    from sqlalchemy import Connection

    from stillhead._internal.module import ValidatedModule

# The shared Alembic environment and revision template, inside this package.
TEMPLATE_LOCATION = "stillhead:_template"


def upgrade(
    module: ValidatedModule,
    connection: Connection,
    revision: str = "head",
) -> None:
    """Upgrade the module to a revision. The default is head."""
    config = _build_config(module, connection)
    _checked_history(module, connection, config)
    command.upgrade(config, revision)


def downgrade(
    module: ValidatedModule,
    connection: Connection,
    revision: str,
) -> None:
    """Downgrade the module to a revision."""
    config = _build_config(module, connection)
    _checked_history(module, connection, config)
    command.downgrade(config, revision)


def emit_upgrade_sql(
    module: ValidatedModule,
    url: str,
    revision: str,
    schema: str | None = None,
) -> None:
    """Print the upgrade as SQL, and do not change the database.

    With a schema, the SQL starts by setting the search path. Offline names
    must fit PostgreSQL's default 63-byte limit. Checking the actual server
    limit and whether the role can select the schema requires a live connection.
    """
    if schema is not None:
        check_schema(schema, make_url(url).get_backend_name())
    command.upgrade(_build_config(module, url=url, schema=schema), revision, sql=True)


def create_revision(
    module: ValidatedModule,
    message: str,
    connection: Connection | None = None,
    autogenerate: bool = False,
) -> None:
    """Write a new revision file. Autogenerate needs a connection."""
    command.revision(
        _build_config(module, connection),
        message=message,
        autogenerate=autogenerate,
    )


def database_revision(module: ValidatedModule, connection: Connection) -> str | None:
    """Return the stamp of the module, or None when the database has none.

    Ends the transaction that the read starts. Leaves an open transaction open.
    """
    started = not connection.in_transaction()
    try:
        context = MigrationContext.configure(
            connection=connection,
            opts={
                "version_table": module.version_table,
                "version_table_schema": None,
            },
        )
        return context.get_current_revision()
    finally:
        if started and connection.in_transaction():
            connection.rollback()


def script_head(module: ValidatedModule) -> str | None:
    """Return the head of the module, or None when it has no revisions."""
    scripts = ScriptDirectory.from_config(_build_config(module))
    return scripts.get_current_head()


def pending_revisions(
    module: ValidatedModule,
    connection: Connection,
) -> tuple[str, ...]:
    """Return the pending revisions of the module, newest first.

    Raises an error when the stamp is not a revision of this build.
    """
    _, _, pending = _pending_history(module, connection, implicit_base=False)
    return pending


def _pending_history(
    module: ValidatedModule, connection: Connection, *, implicit_base: bool
) -> tuple[str | None, str | None, tuple[str, ...]]:
    """Read the stamp, head and newest-first revisions from one history."""
    scripts, head, current = _checked_history(module, connection, _build_config(module))
    if head is None:
        return current, head, ()
    revisions = scripts.iterate_revisions(head, current, implicit_base=implicit_base)
    return current, head, tuple(script.revision for script in revisions)


def _checked_history(
    module: ValidatedModule, connection: Connection, config: Config
) -> tuple[ScriptDirectory, str | None, str | None]:
    """Only explicit command targets may use Alembic aliases or prefixes."""
    scripts = ScriptDirectory.from_config(config)
    head = scripts.get_current_head()
    current = database_revision(module, connection)
    if current is not None:
        try:
            resolved = scripts.revision_map.get_revision(current)
        except ResolutionError:
            resolved = None
        if resolved is None or resolved.revision != current:
            raise DatabaseAheadOfBuild(module.name, current, head, module.version_table)
    return scripts, head, current


def _build_config(
    module: ValidatedModule,
    connection: Connection | None = None,
    url: str | None = None,
    schema: str | None = None,
) -> Config:
    """Build the Alembic configuration of one module.

    Without a connection, Alembic runs offline.
    """
    config = Config()
    config.set_main_option("script_location", TEMPLATE_LOCATION)
    versions = str(module.versions_path)
    if os.pathsep in versions:
        message = (
            f"module {module.name!r}: Alembic splits versions_path {versions} "
            f"at the path separator {os.pathsep!r}. Choose a directory without it."
        )
        raise ValueError(message)
    config.set_main_option("version_locations", versions.replace("%", "%%"))
    # Alembic before 1.16 reads only the legacy option.
    config.set_main_option("version_path_separator", "os")
    config.set_main_option("path_separator", "os")
    # Option values are interpolated, so a literal percent sign is doubled.
    config.set_main_option("file_template", "%%(rev)s_%%(slug)s")

    if url is not None:
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

    config.attributes["connection"] = connection
    config.attributes["module"] = module
    config.attributes["schema"] = schema
    return config
