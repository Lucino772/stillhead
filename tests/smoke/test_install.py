from __future__ import annotations

import sys
from importlib.metadata import version
from pathlib import Path

import stillhead


def test_import_from_installed_distribution() -> None:
    path = Path(stillhead.__file__).resolve()
    print(sys.version, path)
    for package in ("stillhead", "alembic", "sqlalchemy"):
        print(package, version(package))
    assert sys.prefix != sys.base_prefix
    assert path.is_relative_to(Path(sys.prefix).resolve())
