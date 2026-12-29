"""Run after mise run build: python -I tests/smoke.py wheel|sdist|minimum."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

TESTS = Path(__file__).resolve().parent
DIST = TESTS.parent / "dist"
MINIMUM = ["alembic==1.13.0", "sqlalchemy==2.0.0"]


def install(work: Path, mode: str) -> Path:
    pattern = "stillhead-*.tar.gz" if mode == "sdist" else "stillhead-*.whl"
    (archive,) = DIST.glob(pattern)
    target = "3.10" if mode == "minimum" else "3.12"
    venv = work / "venv"
    subprocess.run(
        ["uv", "venv", "--no-project", "--python", target, venv],
        cwd=work,
        check=True,
    )
    windows = os.name == "nt"
    scripts = venv / ("Scripts" if windows else "bin")
    python = scripts / ("python.exe" if windows else "python")
    pip = ["uv", "pip", "install", "--python", str(python)]
    if mode == "minimum":
        # The integration conftest imports testcontainers even for SQLite.
        requirements = MINIMUM
        extras = ["pytest>=8", "testcontainers[postgres]>=4"]
    else:
        lock = work / "runtime.txt"
        subprocess.run(
            [
                "uv",
                "export",
                "--frozen",
                "--no-dev",
                "--no-emit-project",
                "--quiet",
                "--output-file",
                lock,
            ],
            cwd=TESTS.parent,
            check=True,
        )
        requirements = ["-r", str(lock)]
        extras = []
    subprocess.run([*pip, archive, *requirements, *extras], cwd=work, check=True)
    subprocess.run([*pip, "--check", *requirements], cwd=work, check=True)
    subprocess.run(["uv", "pip", "check", "--python", python], cwd=work, check=True)
    subprocess.run(
        [
            python,
            "-I",
            "-c",
            """
import sys
from importlib.metadata import version
from pathlib import Path
import stillhead

path = Path(stillhead.__file__).resolve()
print(sys.version, path)
assert path.is_relative_to(Path(sys.prefix).resolve()), path
for package in ("stillhead", "alembic", "sqlalchemy"):
    print(package, version(package))
""",
        ],
        cwd=work,
        check=True,
    )
    return python


def smoke(work: Path, python: Path) -> None:
    fixture = work / "50% complete"
    shutil.copytree(
        TESTS / "fixtures" / "mod_local",
        fixture / "mod_local",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    cli = python.with_name("stillhead.exe" if os.name == "nt" else "stillhead")
    env = dict(
        os.environ, PYTHONPATH=str(fixture), STILLHEAD_DATABASE_URL="sqlite:///test.db"
    )

    def run(command: str, *args: str) -> str:
        result = subprocess.run(
            [cli, command, "--module", "mod_local.notes.module:MODULE", *args],
            cwd=work,
            env=env,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        )
        print(result.stdout, end="", flush=True)
        return " ".join(result.stdout.split())

    assert run("status") == "notes db=(none) head=0001_notes 1 pending"
    versions = fixture / "mod_local" / "notes" / "versions"
    before = set(versions.glob("*.py"))
    run("revision", "-m", "smoke")
    (generated,) = set(versions.glob("*.py")) - before
    head = generated.name.split("_", 1)[0]
    assert run("status") == f"notes db=(none) head={head} 2 pending"
    for _ in range(2):
        run("upgrade")
        with closing(sqlite3.connect(work / "test.db")) as db:
            db.execute("SELECT id, body FROM notes_note")
            stamps = db.execute("SELECT version_num FROM notes_alembic_version")
            assert stamps.fetchall() == [(head,)]
        assert run("status") == f"notes db={head} head={head} up to date"


def regressions(work: Path, python: Path) -> None:
    shutil.copytree(TESTS, work / "tests", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run(
        [
            python,
            "-I",
            "-m",
            "pytest",
            "-o",
            "markers=integration: database tests",
            "tests/integration/test_discovery.py",
            "tests/integration/test_sqlite.py",
            "tests/integration/test_lifecycle.py",
            "-k",
            "test_discovery or sqlite or requires_exact_stamp",
        ],
        cwd=work,
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["wheel", "sdist", "minimum"])
    mode = parser.parse_args().mode
    with TemporaryDirectory() as directory:
        work = Path(directory)
        python = install(work, mode)
        smoke(work, python)
        if mode == "minimum":
            regressions(work, python)
