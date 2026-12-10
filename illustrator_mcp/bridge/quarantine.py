"""``illustrator-mcp quarantine``: list or clear quarantined result files.

The bridge moves a result file it cannot attribute to a live request into its quarantine
directory and never reads or deletes it (``bridge/file_handoff.py``). The files stay until the
user removes them, and ``illustrator_connection_status`` reports them on every call. This
command is that removal: explicit, and never run by the server.

    illustrator-mcp quarantine                        list
    illustrator-mcp quarantine clear --older-than 24h remove files not modified for 24 hours
    illustrator-mcp quarantine clear --all            remove every quarantined file
    ... --port N                                      the bridge port (default: the configured one)

``clear`` needs ``--older-than`` or ``--all``: nothing is removed by default. It works on the
directory, with or without a running service, and touches only quarantined files.
"""
from __future__ import annotations

import json
import re
import sys
from typing import List, Optional

USAGE = ("usage: illustrator-mcp quarantine [list | clear (--older-than <N>[s|m|h|d] | --all)] [--port N]\n"
         "       a bare number is hours; clear removes nothing without --older-than or --all")

_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_age(text: str) -> float:
    """Seconds for ``90``, ``90m``, ``24h``, ``7d`` (a bare number is hours)."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", text.strip().lower())
    if not match:
        raise ValueError(f"not a duration: {text!r} (use a number with s, m, h or d)")
    return float(match.group(1)) * _UNITS[match.group(2) or "h"]


def _option(args: List[str], flag: str) -> Optional[str]:
    if flag not in args:
        return None
    index = args.index(flag)
    if index + 1 >= len(args):
        raise ValueError(f"{flag} needs a value")
    return args[index + 1]


def main(args: List[str]) -> int:
    from illustrator_mcp.bridge.file_handoff import HandoffStore
    from illustrator_mcp.config import config

    action = args[0] if args and not args[0].startswith("--") else "list"
    try:
        if action not in ("list", "clear"):
            raise ValueError(f"unknown action {action!r}")
        port = _option(args, "--port")
        store = HandoffStore.for_port(int(port) if port is not None else config.ws_port)
        if action == "list":
            print(json.dumps(store.status(limit=1000), indent=1))
            return 0
        age = _option(args, "--older-than")
        if age is None and "--all" not in args:
            raise ValueError("clear needs --older-than <age> or --all")
        if age is not None and "--all" in args:
            raise ValueError("give --older-than or --all, not both")
        report = store.clear(None if age is None else parse_age(age))
    except ValueError as exc:
        print(f"{exc}\n{USAGE}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1))
    return 1 if report["errors"] else 0
