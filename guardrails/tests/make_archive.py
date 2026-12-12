#!/usr/bin/env python3
"""Write a gzip tarball of a folder under one top folder, the way a GitHub source archive is laid out,
with a commit id in its pax global header or without one. For the rehearsal's reds and the tests.

    make_archive.py --from DIR --top NAME --out FILE [--comment TEXT]

Without --comment the archive has no global header, as one made by a plain `tar` has none.
"""

from __future__ import annotations

import argparse
import sys
import tarfile
from pathlib import Path
from typing import Dict, List, Optional


def make(source: Path, top: str, out: Path, comment: Optional[str]) -> None:
    headers: Dict[str, str] = {} if comment is None else {"comment": comment}
    with tarfile.open(out, "w:gz", format=tarfile.PAX_FORMAT, pax_headers=headers) as archive:
        archive.add(source, arcname=top)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Write a source archive with or without a commit id.")
    parser.add_argument("--from", dest="source", type=Path, required=True)
    parser.add_argument("--top", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--comment")
    args = parser.parse_args(argv)
    make(args.source, args.top, args.out, args.comment)
    return 0


if __name__ == "__main__":
    sys.exit(main())
