"""Non-interactive search of an existing local codebase memory index."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import sqlite3
import sys

from ..codebase.memory import CodebaseMemory, CodebaseSnapshotError


def run_codebase_search(args: argparse.Namespace) -> int:
    query = args.query.strip()
    if not query or len(query) > 512:
        print("Search query must contain 1 to 512 characters.", file=sys.stderr)
        return 2
    if not 1 <= args.limit <= 100:
        print("Search limit must be between 1 and 100.", file=sys.stderr)
        return 2
    try:
        root = Path(args.path).expanduser().resolve() if args.path else CodebaseMemory.discover_root()
        if not root.is_dir():
            print("Project root is not a directory.", file=sys.stderr)
            return 1
        hits = CodebaseMemory(root).search_snapshot(query, limit=args.limit)
        if any(not math.isfinite(hit.score) for hit in hits):
            raise ValueError("Non-finite search score")
    except CodebaseSnapshotError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, OverflowError):
        print("Could not search the codebase index. Check its location, permissions and contents.", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps([asdict(hit) for hit in hits], allow_nan=False))
    elif hits:
        for hit in hits:
            # Index rows contain project-controlled data. Escape terminal
            # controls and non-ASCII for portable single-line diagnostics.
            print(f"{ascii(hit.file)}:{hit.start_line}-{hit.end_line} ({ascii(hit.kind)}, score={hit.score:.3f})")
            print(f"  {ascii(hit.snippet)}")
    else:
        print("(no matches)")
    return 0
