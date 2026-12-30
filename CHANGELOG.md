# Changelog

## Unreleased

- Added links to the repository, issue tracker and changelog in the package metadata.

## [0.3.0](https://github.com/Lucino772/stillhead/releases/tag/v0.3.0) · 2026-12-30

- Run `stillhead guide` for instructions on checking pending revisions, changing a table and adding a module.
- Run `stillhead onboard` to print a short note for your project's `AGENTS.md` or `CLAUDE.md`. Both commands work offline and leave your files unchanged.
- Added examples to the CLI help for migration commands.

## [0.2.0](https://github.com/Lucino772/stillhead/releases/tag/v0.2.0) · 2026-12-30

- Preview migrations with `stillhead plan` or `apply_pending(..., dry_run=True)`. Add `--json` to the CLI command for machine-readable output.
- Follow progress with `iter_pending()`. Stop at the `started` step to leave that module pending.
- Both Python functions accept a SQLAlchemy connection, an engine or a database URL.

### Changes for callers upgrading from 0.1.x

- `apply_pending()` previously returned `None`. It now returns a tuple of `MigrationPlan` objects describing each module before the upgrade. To check for pending work, use `any(plan.pending for plan in plans)`.
- `commands.pending_revisions()` now returns `(current, head, pending)`. Unpack the third value to get the revision IDs, still newest first. For upgrade order, use `MigrationPlan.pending`.

## [0.1.2](https://github.com/Lucino772/stillhead/releases/tag/v0.1.2) · 2026-12-30

- PostgreSQL migrations now check the schema name, identifier length and access for the current role. Offline SQL generation checks the name and the default 63-byte limit.
- `apply_pending()` checks every module's stamp before the first upgrade. Stored stamps must match revision IDs exactly. If a revision fails, earlier modules may already have committed.
- Fixed revision discovery in paths containing spaces or percent signs.
- On PostgreSQL, `empty_namespaces()` refuses to drop tables when an outside view or foreign key depends on them.

## [0.1.1](https://github.com/Lucino772/stillhead/releases/tag/v0.1.1) · 2026-12-29

- Added the MIT licence and included it in the package metadata.

## [0.1.0](https://github.com/Lucino772/stillhead/releases/tag/v0.1.0) · 2026-09-27

- Initial release. Run Alembic migrations for modules that share a database. Each module owns its tables, revisions and version table.
