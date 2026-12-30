"""Summarize pytest JUnit results and require both Linux integration groups."""

from __future__ import annotations

import sys
from collections import Counter
from xml.etree import ElementTree

REQUIRED = {"postgres": "Postgres", "frozen": "Frozen application"}


def report(results: ElementTree.Element) -> bool:
    counts: dict[str, Counter[str]] = {
        name: Counter() for name in ("All tests", *REQUIRED.values())
    }
    for case in results.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        counts["All tests"][outcome] += 1
        for prop in case.findall("./properties/property[@name='integration']"):
            group = prop.get("value", "")
            if group in REQUIRED:
                counts[REQUIRED[group]][outcome] += 1

    print(f"### Python {sys.version_info.major}.{sys.version_info.minor}\n")
    print("| Tests | Passed | Failed | Skipped |")
    print("| --- | ---: | ---: | ---: |")
    for name, row in counts.items():
        print(f"| {name} | {row['passed']} | {row['failed']} | {row['skipped']} |")

    success = not counts["All tests"]["failed"]
    for name in REQUIRED.values():
        row = counts[name]
        if not row["passed"] or row["skipped"]:
            print(f"\n**{name}** requires at least one pass and no skips.")
            success = False
    return success


if __name__ == "__main__":
    sys.exit(0 if report(ElementTree.parse(sys.argv[1]).getroot()) else 1)
