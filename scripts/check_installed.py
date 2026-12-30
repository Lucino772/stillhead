"""Install a distribution in a temporary environment and let pytest discover tests."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
MODES = ("wheel", "sdist", "minimum")


def check(work: Path, dist: Path, mode: str) -> None:
    def run(*args: str | Path) -> None:
        subprocess.run(args, cwd=work, check=True)

    pattern = "stillhead-*.tar.gz" if mode == "sdist" else "stillhead-*.whl"
    (archive,) = dist.glob(pattern)
    target = "3.10" if mode == "minimum" else "3.12"
    print(f"Testing {archive.name} on Python {target} ({mode})", flush=True)
    run("uv", "venv", "--no-project", "--python", target, "venv")
    scripts = work / "venv" / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    cli = scripts / ("stillhead.exe" if os.name == "nt" else "stillhead")
    pip = ["uv", "pip", "install", "--python", python]

    if mode == "minimum":
        requirements = ["alembic==1.13.0", "sqlalchemy==2.0.0"]
    else:
        run(
            "uv",
            "export",
            "--project",
            ROOT,
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--quiet",
            "--output-file",
            work / "runtime.txt",
        )
        requirements = ["-r", "runtime.txt"]

    # Prove the runtime works before pytest can supply missing dependencies.
    run(*pip, archive, *requirements)
    run(*pip, "--check", *requirements)
    run("uv", "pip", "check", "--python", python)
    run(python, "-I", "-c", "import stillhead; print(stillhead.__file__)")
    run(cli, "--help")

    run(*pip, "pytest>=8", *requirements)
    ignore = shutil.ignore_patterns("__pycache__")
    for folder in ("smoke", "fixtures"):
        shutil.copytree(ROOT / "tests" / folder, work / folder, ignore=ignore)
    pytest = [python, "-I", "-m", "pytest"]
    run(*pytest, "-v", "-s", "smoke")

    if mode == "minimum":
        # The integration conftest imports testcontainers even for SQLite.
        run(*pip, "testcontainers[postgres]>=4", *requirements)
        shutil.copytree(ROOT / "tests", work / "tests", ignore=ignore)
        run(
            *pytest,
            "-o",
            "markers=integration: database tests",
            "tests/integration/test_discovery.py",
            "tests/integration/test_sqlite.py",
            "tests/integration/test_lifecycle.py",
            "-k",
            "test_discovery or sqlite or requires_exact_stamp",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES, nargs="?")
    mode = parser.parse_args().mode
    os.environ.pop("PYTHONPATH", None)
    os.environ.pop("VIRTUAL_ENV", None)
    with TemporaryDirectory() as directory:
        dist = ROOT / "dist"
        if mode is None:
            # Local runs build once. CI always consumes the downloaded artifact.
            dist = Path(directory) / "dist"
            subprocess.run(["uv", "build", "--out-dir", dist], cwd=ROOT, check=True)
        for selected in (mode,) if mode else MODES:
            with TemporaryDirectory(dir=directory) as work:
                check(Path(work), dist, selected)
