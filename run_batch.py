#!/usr/bin/env python3
"""Standalone batch production entrypoint with zero AI agent or MCP dependency."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path


def main(argv: Sequence[str] | None = None) -> int:
    """Delegate directly to operating.batch.cli.main without any AI agent dependency."""
    src_dir = Path(__file__).resolve().parent / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    from operating.batch.cli import main as batch_main

    return batch_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
