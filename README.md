# stillhead

stillhead runs Alembic migrations for a database that several modules share.

Each module owns its tables, revisions and version table. You can add revisions to different
modules independently. See the [glossary](CONTEXT.md) for the terms used here.

## Install

```console
$ pip install stillhead
```

Use Python 3.10 or later. For Postgres, install `psycopg[binary]`. SQLite needs no extra driver.

## Define a module

A module has three parts: its tables, its revisions and its definition.

```python
# myapp/notes/models.py
from sqlalchemy import Column, MetaData, String, Table

metadata = MetaData()

note = Table(
    "notes_note",
    metadata,
    Column("id", String(36), primary_key=True),
)
```

```python
# myapp/notes/migrations.py
from stillhead import define_module, versions_dir

from myapp.notes.models import metadata

NOTES = define_module(
    name="notes",
    metadata=metadata,
    versions_path=versions_dir("myapp.notes"),
)
```

Put the revisions in `myapp/notes/versions/`. Create that directory before the first revision.

The default version table combines the module prefix with `alembic_version`, giving
`notes_alembic_version` here. Use `version_table_suffix` to change the suffix.

### Rules

- Start each table name with the module prefix. By default this is the module name followed
  by an underscore, for example `notes_`.
- Give each module its own `MetaData` with no schema.
- Keep foreign keys within a module. Use an event, a call or a copy to share data across modules.

stillhead calls `validate_module` to check these rules before migration.

## Inspect pending migrations

Use `dry_run=True` to inspect the database without running any revisions.

```python
from sqlalchemy import create_engine
from stillhead import apply_pending

engine = create_engine("sqlite:///app.db")
plans = apply_pending([SYNC, NOTES], engine, dry_run=True)
for plan in plans:
    print(plan.module.name, plan.current, plan.head, plan.pending)
```

`apply_pending` returns a tuple of frozen `MigrationPlan` objects in module name order.
Each plan describes the module before any upgrades. Missing stamps and heads are `None`.
`pending` is a tuple of revision IDs in upgrade order. It is empty at head or without revisions.
To read the stamps after upgrading, call again with `dry_run=True`.

## Apply migrations

If only one instance starts at a time, call `apply_pending([NOTES, SYNC], engine)` at startup.
Both `apply_pending` and `iter_pending` accept an engine, a connection or a URL. They check
every stamp before the first step and apply modules in name order.

Use `iter_pending` to follow progress. If you might stop early, use `closing` to release the
connection opened for an engine or URL, even if you keep a reference to the iterator.

```python
from contextlib import closing
from stillhead import iter_pending

with closing(iter_pending([NOTES, SYNC], engine)) as steps:
    for step in steps:
        print(step.module.name, step.state, step.plan.pending)
        if step.module.name == "sync" and step.state == "started":
            break  # Leave sync pending.
```

Each frozen `MigrationStep` keeps the original plan.

- `started` pauses before the upgrade. Resuming runs it.
- `completed` means the upgrade succeeded. It does not confirm an outer transaction committed.
- `planned` is the only step for a pending module with `dry_run=True`.
- `skipped` is the only step for a module with no pending revisions.

Both functions leave your connection open and dispose only of engines they create from URLs.
They read no environment variables.

Use an idle connection with autocommit off for upgrades and for Postgres schema selection.
A dry run without a schema leaves any open transaction untouched. With a schema, stillhead
restores the original search path before each step.

Errors propagate. Earlier modules may already have committed.

**Run migrations from one process at a time.** Neither the Python API nor the CLI prevents
concurrent runs. If several instances can start together, run migrations once with the CLI
in a release step before starting them.

## Use a schema

On Postgres, pass the schema when you run migrations. Modules have no schema of their own.
SQLite does not support `--schema`.

```python
apply_pending([NOTES, SYNC], engine, schema="orders")
```

Use `use_schema` to run individual commands on an open connection.

```python
from stillhead import commands, use_schema, validate_module

with engine.connect() as connection, use_schema(connection, "orders"):
    commands.upgrade(validate_module(NOTES), connection)
```

`use_schema` sets the search path to one schema during the block. After the block, it sets the
previous search path again. `use_schema(connection, None)` leaves the connection untouched.

With a live connection, `use_schema` checks the server’s identifier length limit and verifies that
Postgres selects the exact schema for the current role. Offline, `upgrade --sql` checks only
the name’s syntax and the default 63-byte limit. It cannot check existence or access.

- Select a single schema. A search path such as `orders, public` can cause autogenerate to
  include drops for tables in `public`.
- End your transactions inside the block. See [Transactions](#transactions).

For one schema per tenant, apply the migrations once for each schema:

```python
for tenant in tenants:
    apply_pending(MODULES, engine, schema=tenant)
```

Each schema then has its own version tables.

## Use the CLI

Set the database URL in `STILLHEAD_DATABASE_URL`.

```console
$ export STILLHEAD_DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/app
```

Pass each module definition as `package.module:ATTRIBUTE`. Repeat `--module` for `status`
or `plan`. `status` counts pending revisions for each module independently. `plan` validates
the modules together and lists the IDs in upgrade order without running migrations.

```console
$ stillhead status --module myapp.notes.migrations:NOTES --module myapp.sync.migrations:SYNC
notes        db=0002_tags        head=0002_tags        up to date
sync         db=(none)           head=0001_initial     1 pending

$ stillhead plan --module myapp.sync.migrations:SYNC --module myapp.notes.migrations:NOTES
notes        db=0002_tags        head=0002_tags        up to date
sync         db=(none)           head=0001_initial     1 pending
  0001_initial

$ stillhead upgrade   --module myapp.notes.migrations:NOTES
$ stillhead upgrade   --module myapp.notes.migrations:NOTES --revision 0001_initial
$ stillhead upgrade   --module myapp.notes.migrations:NOTES --sql
$ stillhead current   --module myapp.notes.migrations:NOTES
$ stillhead revision  --module myapp.notes.migrations:NOTES -m "add tags" --autogenerate
$ stillhead downgrade --module myapp.notes.migrations:NOTES --revision base
```

- All commands accept `--schema`.
- `plan --json` prints an array in module name order. Each object has `module`, `current`,
  `head` and `pending`. Missing stamps and heads are `null`. Modules at head have an empty
  `pending` array.
- `upgrade --sql` prints SQL without changing the database.
- `revision --autogenerate` writes a revision from the differences between models and database.
- The CLI writes errors to stderr. Exit codes are `0` for success, `1` for command failure
  and `2` for argument parsing errors. Pending revisions count as success for `status` and `plan`.

Use `stillhead` for migrations. The `alembic` command lacks the module configuration and
table filters, so autogenerate can propose dropping other modules’ tables.

## Use `commands`

Use `commands` for one module on your own connection. Pass the `ValidatedModule` returned by
`validate_module`.

```python
from stillhead import commands, validate_module

notes = validate_module(NOTES)

with engine.connect() as connection:
    current, head, pending = commands.pending_revisions(notes, connection)
    print(current, head, pending)  # 0001_notes 0002_tags ('0002_tags',)
    commands.upgrade(notes, connection)  # to head
    commands.database_revision(notes, connection)  # '0002_tags', or None
    commands.downgrade(notes, connection, "base")

commands.script_head(notes)  # '0002_tags', or None
```

`commands.pending_revisions` returns `(current, head, pending)`. The pending IDs are newest
first. For upgrade order, use `apply_pending(modules, connection, dry_run=True)`.

### Transactions

- Commit or roll back before upgrading or selecting a schema. Even a read can start a
  transaction. If one is open, stillhead raises `OpenTransaction` and changes nothing.
- Read functions such as `commands.pending_revisions` end only the transactions they start.
- End transactions inside a `use_schema` block. If a transaction is still open on exit,
  `use_schema` rolls it back to restore the search path and raises `OpenTransaction`.
- Disable autocommit for upgrades and schema selection. A failed revision cannot be rolled
  back in autocommit mode, so stillhead raises `AutocommitConnection`.

```python
with engine.connect() as connection:
    connection.execute(orders.insert(), rows)
    connection.commit()  # without this line, the next call raises OpenTransaction
    commands.upgrade(notes, connection)
```

## Test a module

```python
import pytest
from stillhead import validate_module, validate_module_set
from stillhead.testing import assert_migrations_match_models, empty_namespaces

MODULES = [NOTES, SYNC]


@pytest.mark.parametrize("module", MODULES)
def test_module_is_valid(module):
    validate_module(module)


def test_modules_can_share_a_database():
    validate_module_set(MODULES)


def test_revisions_match_models(engine):
    with empty_namespaces(MODULES, engine):
        for module in validate_module_set(MODULES):
            assert_migrations_match_models(module, engine)
```

- `validate_module` checks the rules of one module. It needs no database.
- `validate_module_set` checks each module. It also checks that no two modules have the same name,
  and that no prefix starts another prefix.
- `empty_namespaces` drops the tables of the modules before the block and after it.
  If a view or foreign key outside the selected modules depends on one of these tables,
  Postgres refuses the whole drop. The error detail identifies the dependency.
- `assert_migrations_match_models` applies all the revisions, then compares the database with the
  models.

Alembic does not compare row-level security policies, views, functions or triggers. The test
cannot find a difference in them.

## Errors

Import stillhead errors from `stillhead.errors`.

### `DatabaseAheadOfBuild`

The stamp must exactly match a revision ID in this build. An abbreviation or an alias such
as `head` is invalid as a stamp. A revision can be missing for two common reasons:

- **A newer build migrated the database.** Install that build or a newer one. Do not move the
  stamp back. Newer revisions may have removed columns that the older build needs.
- **A branch changed a revision that the database already applied.** This usually happens to a
  development database. Make a backup. Then set the stamp to the last revision that the two
  branches share, or delete the database.

```sql
UPDATE notes_alembic_version SET version_num = '0006_last_shared';
```

The error exposes `module`, `stamped`, `head` and `version_table`. A module with no revisions
in this build has `head=None`.

### `IrreversibleRevision`

Raise it in `downgrade()` when you cannot undo the revision without losing data.

Do not write a `downgrade()` that does nothing. Alembic then changes the stamp, but not the tables,
and the next upgrade fails.

## SQLite

Enable SQLite foreign key checks on each connection. Add this listener to your engine.

```python
from sqlalchemy import event


@event.listens_for(engine, "connect")
def _check_foreign_keys(dbapi_connection, _record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
```

Use the `connect` event. Inside a transaction, SQLite ignores the pragma.

During a migration, stillhead turns the foreign key checks off, and then sets your value again.
After each revision, it checks the foreign keys of the module. If a row points to a missing row,
it raises `BrokenForeignKeys`, and the stamp stays at the previous revision.

When a revision fails on SQLite, its data changes are rolled back. Its table changes can stay,
because the SQLite driver commits a table change before the transaction starts. Make a backup
before you migrate a SQLite database, and restore it if a revision fails.

## Several services in one database

`validate_module_set` sees only the modules that you give it. It does not see the modules of
another service in the same database.

Give each service its own schema. If services share a schema, include the service name in
each table prefix. For example, pass `table_prefix="orders_notes_"` to `define_module` and
name the table `orders_notes_note`.

Avoid overlapping service names. The `admin_users` module of `auth` and the `users` module of
`auth_admin` would both use `auth_admin_users_`.

## PyInstaller

Add the `versions/` directory of each module to the `datas` of your `.spec` file:

```python
a = Analysis(
    ["boot.py"],
    datas=[("src/myapp/notes/versions", "myapp/notes/versions")],
)
```

The destination must match the import path of the module. stillhead adds its own files with its
PyInstaller hook.
