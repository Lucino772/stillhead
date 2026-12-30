"""Exercise the release checks without network access or publishing tools."""

import io
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check_dist.py"


def build(root: Path, wheel_version: str = "1", source_version: str = "1") -> None:
    dist = root / "dist"
    dist.mkdir()
    with zipfile.ZipFile(dist / "stillhead-1-py3-none-any.whl", "w") as wheel:
        wheel.writestr(
            "stillhead-1.dist-info/METADATA",
            f"Name: stillhead\nVersion: {wheel_version}\n",
        )
    with tarfile.open(dist / "stillhead-1.tar.gz", "w:gz") as source:
        data = f"Name: stillhead\nVersion: {source_version}\n".encode()
        info = tarfile.TarInfo("stillhead-1/PKG-INFO")
        info.size = len(data)
        source.addfile(info, io.BytesIO(data))


def run(root: Path, mode: str, tag: str = "v1", manifest: str = ""):
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, mode, tag],
        cwd=root,
        check=False,
        env=dict(os.environ, GITHUB_STEP_SUMMARY="summary", BUILD_MANIFEST=manifest),
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize("wheel,source", [("2", "1"), ("1", "2")])
def test_wrong_metadata(tmp_path: Path, wheel: str, source: str) -> None:
    build(tmp_path, wheel, source)
    result = run(tmp_path, "record")
    assert result.returncode and "metadata must identify" in result.stderr


def test_release_handoff(tmp_path: Path) -> None:
    build(tmp_path)
    record = run(tmp_path, "record")
    record.check_returncode()
    manifest = record.stdout.removeprefix("manifest=")
    run(tmp_path, "verify", manifest=manifest).check_returncode()
    assert run(tmp_path, "verify", "v2", manifest).returncode

    dist = tmp_path / "dist"
    extra = dist / ".extra"
    extra.touch()
    assert run(tmp_path, "verify", manifest=manifest).returncode
    extra.unlink()
    source = dist / "stillhead-1.tar.gz"
    with source.open("ab") as stream:
        stream.write(b"changed")
    result = run(tmp_path, "verify", manifest=manifest)
    assert result.returncode and "SHA-256" in result.stderr
    source.unlink()
    assert run(tmp_path, "verify", manifest=manifest).returncode
