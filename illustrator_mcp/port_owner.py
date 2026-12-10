"""Which process listens on a loopback port, for a diagnosis (L3: the error names the owner of
the bridge port). Never stops anything. Moved from ``tests/benchmark/run_benchmark.py``.
"""
from __future__ import annotations

import os
import subprocess
from typing import Optional


def port_owner(port: int) -> Optional[dict]:
    """``{"pid", "name", "parent", "command"}`` of the listener on ``port``, ``None`` when nothing
    listens, or ``{"error"}`` when it cannot be told. Never raises."""
    try:
        if os.name == "nt":
            listing = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                     timeout=20).stdout
            pid = next((line.split()[-1] for line in listing.splitlines()
                        if f":{port} " in line and "LISTENING" in line), None)
            if pid is None:
                return None
            info = subprocess.run(["powershell", "-NoProfile", "-Command",
                                   f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
                                   "if ($p) { $p.Name; $p.ParentProcessId; $p.CommandLine }"],
                                  capture_output=True, text=True, timeout=30).stdout.splitlines()
        else:
            pids = subprocess.run(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True,
                                  text=True, timeout=20).stdout.split()
            if not pids:
                return None
            pid = pids[0]
            info = subprocess.run(["ps", "-o", "comm=,ppid=,args=", "-p", pid], capture_output=True,
                                  text=True, timeout=20).stdout.split(None, 2)
        name, parent, command = (info + [None, None, None])[:3]
        return {"pid": int(pid), "name": name, "parent": parent, "command": (command or "")[:300]}
    except Exception as exc:  # noqa: BLE001 - a diagnosis must never break its caller
        return {"error": str(exc)}


def describe_owner(port: int) -> str:
    """One sentence naming who holds ``port``."""
    owner = port_owner(port)
    if not owner:
        return f"nothing is listening on port {port} now"
    if "error" in owner:
        return f"the owner of port {port} could not be identified ({owner['error']})"
    return (f"port {port} is held by PID {owner['pid']} ({owner['name']}, parent {owner['parent']}): "
            f"{owner['command']}")
