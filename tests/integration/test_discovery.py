from __future__ import annotations

import os
import shutil
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import inspect

from stillhead import commands, validate_module

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from stillhead import ValidatedModule

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("directory", ["release build", "100%ready", "50% complete"])
def test_single_versions_directory(
    notes: ValidatedModule, sqlite_engine: Engine, tmp_path: Path, directory: str
) -> None:
    path = shutil.copytree(notes.versions_path, tmp_path / directory / "versions")
    module = validate_module(replace(notes, versions_path=path))
    assert commands.script_head(module) == "0001_notes"
    with sqlite_engine.connect() as connection:
        commands.upgrade(module, connection, "head")
        assert commands.database_revision(module, connection) == "0001_notes"
        assert "notes_note" in inspect(connection).get_table_names()


def test_unrepresentable_versions_separator(
    notes: ValidatedModule, tmp_path: Path
) -> None:
    path = tmp_path / f"first{os.pathsep}second"
    path.mkdir()
    module = validate_module(replace(notes, versions_path=path))
    with pytest.raises(ValueError, match="separator") as raised:
        commands.script_head(module)
    assert str(path) in str(raised.value)
    assert repr(os.pathsep) in str(raised.value)
