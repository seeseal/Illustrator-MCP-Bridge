"""``illustrator-mcp doctor``: what is installed and running, and what to do next. Changes nothing.

Each check reports ``ok``, ``warn`` or ``fail`` with a detail and, when not ok, the next step.
The exit code is 0 when Illustrator can be used in at least one mode (attached through a running
service whose panel is connected, or embedded with the bridge port free and the panel installed),
and 1 otherwise. ``--json`` prints the report as JSON.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

EXTENSION_ID = "com.illustrator.mcp.panel"


def _check(name: str, status: str, detail: str, next_step: Optional[str] = None) -> Dict[str, Any]:
    row = {"check": name, "status": status, "detail": detail}
    if next_step:
        row["next"] = next_step
    return row


def extension_dirs() -> List[Path]:
    """Where CEP discovers per-user extensions on this platform."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return [Path(base) / "Adobe" / "CEP" / "extensions"]
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / "Adobe" / "CEP" / "extensions"]
    return []


def panel_install() -> Dict[str, Any]:
    import re
    for root in extension_dirs():
        manifest = root / EXTENSION_ID / "CSXS" / "manifest.xml"
        if manifest.is_file():
            text = manifest.read_text(encoding="utf-8", errors="replace")
            found = re.search(r'ExtensionBundleVersion="([^"]+)"', text)
            version = found.group(1) if found else "unknown"
            return _check("panel installed", "ok", f"MCP Control {version} at {manifest.parent.parent}")
    where = ", ".join(str(r) for r in extension_dirs()) or "no known CEP folder on this platform"
    return _check("panel installed", "fail", f"MCP Control not found in {where}",
                  "Install the panel: run install-cep.bat (Windows) or install-cep.sh (macOS) from the "
                  "source archive; see docs/INSTALL.md.")


def debug_mode() -> Dict[str, Any]:
    """CEP loads an unsigned panel only with PlayerDebugMode=1 for its CSXS version (10 to 12)."""
    enabled = []
    for version in (10, 11, 12):
        try:
            if sys.platform == "win32":
                done = subprocess.run(["reg", "query", rf"HKCU\Software\Adobe\CSXS.{version}", "/v",
                                       "PlayerDebugMode"], capture_output=True, text=True, timeout=5)
                value = done.stdout.split()[-1] if done.returncode == 0 and done.stdout.split() else None
            elif sys.platform == "darwin":
                done = subprocess.run(["defaults", "read", f"com.adobe.CSXS.{version}", "PlayerDebugMode"],
                                      capture_output=True, text=True, timeout=5)
                value = done.stdout.strip() if done.returncode == 0 else None
            else:
                return _check("CEP debug mode", "warn", "not a Windows or macOS host")
        except (OSError, subprocess.SubprocessError):
            value = None
        if value == "1":
            enabled.append(version)
    if enabled:
        return _check("CEP debug mode", "ok", "PlayerDebugMode=1 for CSXS " + ", ".join(map(str, enabled)))
    return _check("CEP debug mode", "fail", "PlayerDebugMode is not set for CSXS 10, 11 or 12",
                  "Rerun the panel installer; it sets PlayerDebugMode, then restart Illustrator.")


def _port_answers(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def service_and_bridge() -> List[Dict[str, Any]]:
    from illustrator_mcp import service
    from illustrator_mcp.config import config
    found = service.discover()
    bridge_taken = _port_answers(config.ws_port)
    if found:
        try:
            code, body = service._control("GET", service.CONTROL_STATUS)
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            return [_check("service", "fail", f"a service record exists but its status failed: {exc}",
                           "Stop it with `illustrator-mcp stop`, or end the process, then start it again.")]
        rows = [_check("service", "ok" if code == 200 else "fail",
                       f"running on port {found['port']} (pid {body.get('pid')}), {body.get('sessions', 0)} "
                       f"client session(s), editing owner: {body.get('editingOwner') or 'none'}"
                       + (", started by the stdio command" if body.get("autoStarted") else "")
                       + (f", stops itself after {body['idleStopSeconds']:g} s idle"
                          if body.get("idleStopSeconds") else ""))]
        connected = body.get("panelConnected")
        if connected is True:
            rows.append(_check("panel connected", "ok", f"to the service's bridge {body.get('bridge', '')}".strip()))
        elif connected is False:
            rows.append(_check("panel connected", "fail", "the service's bridge has no panel connected",
                               "Open Illustrator and Window > Extensions > MCP Control; its address must be "
                               f"ws://127.0.0.1:{config.ws_port}."))
        else:
            rows.append(_check("panel connected", "warn", "this service does not report the panel"))
        return rows
    if config.start_mode == "auto-service":
        rows = [_check("service", "warn", "no shared service is running; START_MODE=auto-service, so the "
                       "stdio command starts one when a client connects",
                       "Nothing to do for MCP clients. For HTTP or the SDKs, start one with "
                       "`illustrator-mcp serve`.")]
    else:
        rows = [_check("service", "warn", "no shared service is running (needed for attached mode and HTTP)",
                       "Start one with `illustrator-mcp serve` in a terminal, or use embedded mode.")]
    if bridge_taken:
        rows.append(_check("bridge port", "warn",
                           f"port {config.ws_port} is owned by another process (likely an MCP client's server)",
                           "Embedded mode cannot open while it runs; stop that client's integration, or run "
                           "`illustrator-mcp serve` before starting clients so they share it."))
    else:
        rows.append(_check("bridge port", "ok", f"port {config.ws_port} is free for embedded mode"))
    return rows


def report() -> Dict[str, Any]:
    from illustrator_mcp.__version__ import __version__
    rows = [_check("package", "ok", f"illustrator-mcp {__version__} on Python {sys.version.split()[0]} "
                                    f"({Path(__file__).resolve().parent})"),
            panel_install(), debug_mode(), *service_and_bridge()]
    by_name = {row["check"]: row["status"] for row in rows}
    attached = by_name.get("service") == "ok" and by_name.get("panel connected") == "ok"
    embedded = by_name.get("bridge port") == "ok" and by_name.get("panel installed") == "ok"
    return {"checks": rows, "usable": {"attached": attached, "embedded": embedded}}


def main(argv: Optional[List[str]] = None) -> int:
    args = list(argv or [])
    result = report()
    if "--json" in args:
        print(json.dumps(result, indent=1))
    else:
        marks = {"ok": "ok  ", "warn": "warn", "fail": "FAIL"}
        for row in result["checks"]:
            print(f"[{marks[row['status']]}] {row['check']}: {row['detail']}")
            if row.get("next"):
                print(f"       next: {row['next']}")
        usable = result["usable"]
        modes = [("attached (the service's panel is connected)" if mode == "attached" else
                  "embedded (once Illustrator is open with MCP Control)") for mode, ok in usable.items() if ok]
        print("usable: " + ("; ".join(modes) if modes else "neither mode yet; see the steps above"))
    return 0 if any(result["usable"].values()) else 1
