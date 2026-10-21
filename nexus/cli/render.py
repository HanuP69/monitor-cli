"""Terminal rendering helpers.

The baseline CLI used a distinctive banner style. It is preserved, because
legibility in a terminal is part of the operator experience, but every
*number* is now required to carry its provenance (see
`docs/claims-audit.md`).
"""

from __future__ import annotations

import json
import sys
from typing import Any, Iterable, Sequence

WIDTH = 70


def banner(title: str, subtitle: str = "") -> None:
    print()
    print("=" * WIDTH)
    print(f"  {title}")
    if subtitle:
        print(f"  {subtitle}")
    print("=" * WIDTH)


def section(title: str) -> None:
    print("-" * WIDTH)
    print(f"  {title}")
    print("-" * WIDTH)


def rule() -> None:
    print("-" * WIDTH)


def bar(pct: float, width: int = 20) -> str:
    """A fixed-width proportional bar. `pct` is a percentage in [0, 100]."""
    pct = max(0.0, min(100.0, float(pct)))
    filled = int(round((pct / 100.0) * width))
    return "[" + "#" * filled + "." * (width - filled) + "]"


def table(headers: Sequence[str], rows: Iterable[Sequence[Any]], aligns: Sequence[str] | None = None) -> None:
    """Render a simple aligned table."""
    rows = [[("" if c is None else str(c)) for c in row] for row in rows]
    headers = [str(h) for h in headers]
    if aligns is None:
        aligns = ["l"] * len(headers)

    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], len(cell))

    def fmt(cells: Sequence[str]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            width = widths[i] if i < len(widths) else len(cell)
            parts.append(cell.ljust(width) if aligns[i] == "l" else cell.rjust(width))
        return "  ".join(parts)

    print("  " + fmt(headers))
    rule()
    for row in rows:
        print("  " + fmt(row))


def emit(data: Any, as_json: bool) -> None:
    """Print machine-readable output when `--json` is set, otherwise nothing."""
    if as_json:
        print(json.dumps(data, indent=2, default=str))


def fail(message: str, code: int = 1) -> None:
    print(f"\n[ERROR] {message}\n", file=sys.stderr)
    raise SystemExit(code)


def ok(message: str) -> None:
    print(f"\n[OK] {message}\n")


def note(message: str) -> None:
    print(f"  {message}")
