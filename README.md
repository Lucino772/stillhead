# stillhead

Run independent Alembic migrations for Python modules that share a database. Each module has its own tables, revisions and version table. You can upgrade one module or apply all pending revisions in one call.

## Install

```sh
pip install stillhead
```

Requires Python 3.10 or later. SQLite needs no extra driver. For PostgreSQL, also run `pip install 'psycopg[binary]'`.

## Create your first revision

Create `myapp/notes/versions/` in your Python package. Make sure the CLI can import `myapp.notes`. If you work from a source checkout, install your project with `pip install -e .` first.

```python
# myapp/notes/migrations.py
from sqlalchemy import Column, Integer, MetaData, Table
from stillhead import define_module, versions_dir

metadata = MetaData()
note = Table("notes_note", metadata, Column("id", Integer, primary_key=True))

NOTES = define_module(
    name="notes",
    metadata=metadata,
    versions_path=versions_dir("myapp.notes"),
)
```

The `notes` module owns every table whose name starts with `notes_`, including `notes_alembic_version`. To change these defaults, pass `table_prefix` or `version_table_suffix` to `define_module`.

- Give each module its own `MetaData` without a schema. Keep foreign keys within the module.
- Use distinct module names and prefixes. Prefixes such as `notes_` and `notes_admin_` overlap. stillhead can only check the modules you pass together.

Set the database URL for the CLI. Use `package.module:ATTRIBUTE` to select a module.

```sh
export STILLHEAD_DATABASE_URL=sqlite:///app.db
stillhead revision --module myapp.notes.migrations:NOTES -m "create notes" --autogenerate
```

Review the file in `myapp/notes/versions/` before you apply it. Use `stillhead` for autogeneration. Without its table filters, Alembic can propose dropping tables from other modules.

## Preview and apply migrations

**SQLite:** [Enable foreign keys](#sqlite) before the first connection. Back up an existing database before migrating.

```python
from sqlalchemy import create_engine
from stillhead import apply_pending
from myapp.notes.migrations import NOTES

engine = create_engine("sqlite:///app.db")
modules = [NOTES]  # Add other modules here.

for plan in apply_pending(modules, engine, dry_run=True):
    print(plan.module.name, plan.current, plan.head, plan.pending)

apply_pending(modules, engine)
```

A dry run reads the database without applying revisions. Both calls return a tuple of `MigrationPlan` objects in module name order. Each plan describes the module **before** the upgrade.

| Field | Value |
| --- | --- |
| `module` | The module definition |
| `current` | Revision ID stored in the database (the stamp), or `None` |
| `head` | Latest revision ID in this build, or `None` |
| `pending` | Revision IDs in upgrade order, or `()` if the module is up to date |

**Run migrations from one process at a time.** If several instances can start together, run migrations once before starting them. stillhead checks every stamp before the first upgrade. If a revision fails, earlier modules may already have committed.

### Follow progress

Use `iter_pending` instead of `apply_pending` to follow each module. Use `closing` if you might stop early.

```python
from contextlib import closing
from stillhead import iter_pending

with closing(iter_pending(modules, engine)) as steps:
    for step in steps:
        print(step.module.name, step.state, step.plan.pending)
```

Each `MigrationStep` includes the original plan. Its `state` tells you what happened.

| State | Meaning |
| --- | --- |
| `started` | Continue to run the upgrade. Break here to leave this module pending. |
| `completed` | The upgrade succeeded. This does not confirm that an outer transaction committed. |
| `planned` | A dry run found pending revisions. |
| `skipped` | The module has no pending revisions. |

## Coding agents

Run `stillhead onboard` and copy its output into your project's `AGENTS.md` or
`CLAUDE.md`. It tells agents to run `stillhead guide` before working on migrations.
Both commands print Markdown without editing files or connecting to a database.

For schema changes, edit the models first, then use `stillhead revision` with
`--autogenerate`. Review and edit the generated file. For example, replace a
drop and add with a rename to preserve existing values.

## CLI

```sh
stillhead status --module myapp.notes.migrations:NOTES
stillhead plan --module myapp.notes.migrations:NOTES --json
stillhead upgrade --module myapp.notes.migrations:NOTES
stillhead current --module myapp.notes.migrations:NOTES
```

- Repeat `--module` with `status` or `plan`. `status` counts pending revisions per module. `plan` checks the modules together and lists revisions in upgrade order.
- `plan --json` returns an array in module name order. Each entry has `module` (the name), `current`, `head` and `pending`. Missing IDs are `null`.
- `upgrade` applies revisions up to head. Use `--revision ID` to stop earlier or `--sql` to print SQL without applying it.
- `downgrade` requires `--revision ID`. Use `--revision base` to undo all revisions.
- Exit codes are `0` for success, `1` for command errors and `2` for invalid arguments. Pending revisions count as success for `status` and `plan`.

## Connections and transactions

`apply_pending` and `iter_pending` accept a SQLAlchemy engine, a connection or a database URL. They leave connections you supply open. Only the CLI reads `STILLHEAD_DATABASE_URL`.

For one module, pass a validated definition to `commands`.

```python
from stillhead import commands, validate_module

notes = validate_module(NOTES)
with engine.connect() as connection:
    current, head, pending = commands.pending_revisions(notes, connection)
    commands.upgrade(notes, connection)
```

`commands.pending_revisions` lists IDs **newest first**. Use a dry run for upgrade order.

Before an upgrade or schema selection, disable autocommit and end any open transaction. Even a read can start one. Otherwise, stillhead raises `AutocommitConnection` or `OpenTransaction`. A dry run without a schema leaves an existing transaction open.

### PostgreSQL schemas

Pass `schema="orders"` to `apply_pending` or `iter_pending`, or `--schema orders` to the CLI. For one schema per tenant, call the function once per schema. Each has its own version tables.

Use `use_schema` for individual commands on a PostgreSQL connection.

```python
from stillhead import use_schema

with postgres_engine.connect() as connection, use_schema(connection, "orders"):
    commands.upgrade(notes, connection)
```

Give one schema name, such as `orders`. Use lowercase letters, digits and underscores. The first character cannot be a digit. The current role must have access to that exact schema. Offline, `upgrade --sql` checks only the name and the 63-byte limit. It cannot verify existence or access.

End transactions inside `use_schema`. On exit, it restores the previous search path. If you leave a transaction open, it rolls it back and raises `OpenTransaction`.

### SQLite

Enable foreign keys on **each connection**. Register this listener immediately after you create the engine. SQLite ignores the setting inside a transaction.

```python
from sqlalchemy import event


@event.listens_for(engine, "connect")
def enable_foreign_keys(dbapi_connection, _record):
    dbapi_connection.execute("PRAGMA foreign_keys=ON")
```

stillhead temporarily disables enforcement during migrations and restores your setting afterwards. It checks the module’s foreign keys after each revision. A missing parent row raises `BrokenForeignKeys` and leaves the stamp unchanged.

**Back up the database before migrating.** If a revision fails, SQLite can keep table changes even when it rolls back data changes. Restore the backup before you retry. SQLite does not support `--schema`.

## Test migrations

Use a disposable test database. **`empty_namespaces` drops the modules’ tables before and after the block.** PostgreSQL refuses the entire drop if an outside view or foreign key depends on a selected table.

```python
from stillhead import validate_module_set
from stillhead.testing import assert_migrations_match_models, empty_namespaces


def test_migrations(test_engine):
    modules = validate_module_set([NOTES])
    with empty_namespaces(modules, test_engine):
        for module in modules:
            assert_migrations_match_models(module, test_engine)
```

`validate_module_set` checks the definitions without a database. The assertion applies the revisions and compares the tables with the models. It cannot detect changes to views, functions, triggers or row-level security policies.

## Migration errors

Import exceptions from `stillhead.errors`.

- **`DatabaseAheadOfBuild`** means the stamp does not exactly match a revision ID in this build. Abbreviations and `head` are invalid stamps. If a newer build migrated the database, use that build or a later one. Moving the stamp back cannot restore a removed column.
- **`IrreversibleRevision`** is for downgrades that would lose data. Raise it in `downgrade()`. An empty function lets Alembic move the stamp without undoing the revision.

## PyInstaller

Add each module’s `versions/` directory to `datas` in your `.spec` file. Match the destination to the Python import path.

```python
datas = [("src/myapp/notes/versions", "myapp/notes/versions")]
```
