from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture
def notes_package(tmp_path: Path) -> Path:
    fixture = tmp_path / "50% complete" / "mod_local"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "mod_local", fixture)
    return fixture


@pytest.fixture
def cli() -> Path:
    return Path(sys.executable).with_name(
        "stillhead.exe" if os.name == "nt" else "stillhead"
    )


@pytest.mark.parametrize("command", ["onboard", "guide"])
def test_offline_instructions(
    command: str, cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("STILLHEAD_DATABASE_URL", raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    result = subprocess.run(
        [cli, command], cwd=tmp_path, check=True, text=True, capture_output=True
    )
    assert result.stderr == ""
    if command == "onboard":
        assert "stillhead guide" in result.stdout
        assert "--autogenerate" not in result.stdout
    else:
        assert "stillhead revision --autogenerate" in result.stdout
        assert "stillhead plan --module" in result.stdout
        assert "STILLHEAD_DATABASE_URL" in result.stdout
    assert not list(tmp_path.iterdir())


@pytest.fixture
def run(
    cli: Path, tmp_path: Path, notes_package: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., str]:
    monkeypatch.setenv("PYTHONPATH", str(notes_package.parent))
    monkeypatch.setenv("STILLHEAD_DATABASE_URL", "sqlite:///test.db")

    def invoke(command: str, *args: str) -> str:
        result = subprocess.run(
            [cli, command, "--module", "mod_local.notes.module:MODULE", *args],
            cwd=tmp_path,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        )
        print(result.stdout, end="", flush=True)
        return " ".join(result.stdout.split())

    return invoke


def test_revision_and_repeat_upgrade(
    run: Callable[..., str], notes_package: Path, tmp_path: Path
) -> None:
    assert run("status") == "notes db=(none) head=0001_notes 1 pending"
    versions = notes_package / "notes" / "versions"
    before = set(versions.glob("*.py"))
    run("revision", "-m", "smoke")
    (generated,) = set(versions.glob("*.py")) - before
    head = generated.name.split("_", 1)[0]
    assert run("status") == f"notes db=(none) head={head} 2 pending"
    assert run("plan") == f"notes db=(none) head={head} 2 pending 0001_notes {head}"
    assert json.loads(run("plan", "--json")) == [
        {
            "module": "notes",
            "current": None,
            "head": head,
            "pending": ["0001_notes", head],
        }
    ]
    for _ in range(2):
        run("upgrade")
        with closing(sqlite3.connect(tmp_path / "test.db")) as db:
            db.execute("SELECT id, body FROM notes_note")
            stamps = db.execute("SELECT version_num FROM notes_alembic_version")
            assert stamps.fetchall() == [(head,)]
        assert run("status") == f"notes db={head} head={head} up to date"
