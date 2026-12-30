"""Offline instructions for projects using Stillhead."""

ONBOARD = """## Database migrations

This project uses Stillhead for SQLAlchemy migrations. Run `stillhead guide`
before changing models, tables, columns, indexes or modules, or checking
migration state."""

GUIDE = """# Stillhead migrations

Find the project's `define_module` calls and where the app registers modules.
Each module owns its metadata, versions directory and tables. The default
table prefix is the module name followed by an underscore. Replace the example
references below with the import paths of the module definitions.

## Check pending revisions

Use the project's Python environment. Confirm that `STILLHEAD_DATABASE_URL`
points to the intended database before running database commands.

```sh
stillhead plan --module myapp.notes.migrations:NOTES --module myapp.users.migrations:USERS --json
```

Check `current`, `head` and `pending` for each module. An empty `pending` list
means all known revisions are applied. This check does not compare models.

## Change a table

Edit the owning module's model first. Always generate the revision against an
up-to-date local database with `stillhead revision --autogenerate`, even for
renames. Do not create the file by hand or start with a blank revision.
Running Alembic directly can propose dropping other modules' tables.

```sh
stillhead revision --module myapp.notes.migrations:NOTES -m "add title" --autogenerate
```

Review `upgrade()` and `downgrade()` in the generated file and edit them as
needed. For renames, replace destructive drop/add pairs with a rename that
preserves data. For new required columns, provide a server default or backfill
existing rows. Preserve prior revisions.

Point `STILLHEAD_DATABASE_URL` at a disposable copy and test the upgrade and
downgrade there. Leave the original database unchanged unless asked to migrate it.

## Add a module

Follow a sibling module's layout. Give it its own `MetaData()`, a distinct
non-overlapping table prefix and a versions directory. Use `define_module`
with `versions_dir`, keep foreign keys within the module, register it with
the app and generate its first revision with `--autogenerate`.

Run `stillhead <command> --help` for flags and examples."""
