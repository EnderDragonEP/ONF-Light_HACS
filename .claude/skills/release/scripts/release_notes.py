"""Write the CHANGELOG.md section of one version to a file, for GitHub release notes.

Usage:
    python release_notes.py VERSION OUTPUT_FILE [--changelog CHANGELOG.md]

The section runs from the "## VERSION" heading to the next "## " heading. The
heading itself is left out, because the release title already shows the version.
The output is UTF-8 with LF line endings, whatever the changelog uses.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


def section_for(changelog: str, version: str) -> str | None:
    """Return the body of the "## version" section, or None if it has none."""
    match = re.search(
        rf"^## {re.escape(version)}[ \t]*\n(.*?)(?=^## |\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )
    if match is None or not match[1].strip():
        return None
    return match[1].strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="for example 1.3.1")
    parser.add_argument("output", type=Path, help="file to write, outside the repo")
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    args = parser.parse_args()

    text = args.changelog.read_bytes().decode("utf-8").replace("\r\n", "\n")
    notes = section_for(text, args.version)
    if notes is None:
        print(
            f"No '## {args.version}' section with content in {args.changelog}",
            file=sys.stderr,
        )
        return 1
    args.output.write_bytes(notes.encode("utf-8"))
    print(f"Wrote {len(notes.splitlines())} lines to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
