"""Record the build manifest or check a downloaded distribution against it."""

import argparse
import hashlib
import json
import os
import tarfile
import zipfile
from email.parser import BytesHeaderParser
from pathlib import Path


def manifest(dist: Path, version: str) -> dict[str, str]:
    stem = f"stillhead-{version}"
    wheel = dist / f"{stem}-py3-none-any.whl"
    source = dist / f"{stem}.tar.gz"
    files = set(dist.iterdir())
    if files != {wheel, source} or any(
        path.is_symlink() or not path.is_file() for path in files
    ):
        raise ValueError(f"Expected only {wheel} and {source}, found {sorted(files)}")

    with zipfile.ZipFile(wheel) as archive:
        (member,) = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if member != f"{stem}.dist-info/METADATA":
            raise ValueError(f"Unexpected wheel metadata path: {member}")
        metadata = archive.read(member)
    with tarfile.open(source, "r:gz") as tar:
        (entry,) = [m for m in tar if m.name == f"{stem}/PKG-INFO"]
        info = tar.extractfile(entry)
        if info is None:
            raise ValueError("Missing PKG-INFO")
        pkg_info = info.read()

    for path, data in ((wheel, metadata), (source, pkg_info)):
        headers = BytesHeaderParser().parsebytes(data)
        names = headers.get_all("Name")
        versions = headers.get_all("Version")
        if names != ["stillhead"] or versions != [version]:
            raise ValueError(f"{path} metadata must identify stillhead {version}")

    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (wheel, source)
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["record", "verify"])
    parser.add_argument("tag")
    args = parser.parse_args()
    if not args.tag.startswith("v"):
        parser.error("Expected a v-prefixed version")
    actual = manifest(Path("dist"), args.tag[1:])
    if args.mode == "record":
        print("manifest=" + json.dumps(actual))
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print("### Distributions (SHA-256)\n", file=summary)
            for name, digest in actual.items():
                print(f"- `{name}`  `{digest}`", file=summary)
    elif actual != json.loads(os.environ["BUILD_MANIFEST"]):
        raise SystemExit("Distribution names or SHA-256 digests differ from the build")
