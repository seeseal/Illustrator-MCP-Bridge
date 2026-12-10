"""Who sets an auto-started service's policy (owner's decision D4, 2026-11-27; K2.1).

Before this, ``illustrator-mcp serve --auto-started`` inherited the environment and working
directory of whichever MCP client happened to start it. A client registered with stricter
``WRITE_ROOTS`` that attached to a service another client started was not confined, and the
service's timeout, script check and verification were the first client's.

Now:

* The per-user settings file ``<state>/service.env`` (``KEY=VALUE`` lines, ``#`` comments) is
  the auto-started service's policy. The launcher removes the policy settings from the
  environment it passes on and adds the file's, and starts the service in the state folder,
  so no client's ``.env`` or working directory applies. Location settings (``WS_HOST``,
  ``WS_PORT``, ``SERVICE_PORT``, ``ILLUSTRATOR_MCP_STATE_DIR``) still come from the starting
  client: they say which bridge and service, not what a call may do.
* Each attaching client reports its own policy (``CLIENT_POLICY_HEADER``): its file roots and
  its compared settings. File roots are enforced for that client's calls on top of the
  service's own, so the stricter of the two applies. Other settings that differ get one
  warning on the client's first result; the service's values apply.

A service started by hand (``illustrator-mcp serve``) is configured as before, by its own
environment and flags.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

SETTINGS_FILE = "service.env"
#: The request header in which a relay or the attached SDK reports its client's policy.
CLIENT_POLICY_HEADER = "illustrator-client-policy"
#: Where the bridge and the service are: the starting client's, not policy.
LOCATION_KEYS = frozenset({"WS_HOST", "WS_PORT", "SERVICE_PORT", "ILLUSTRATOR_MCP_STATE_DIR"})
#: Settings compared between a client and the service; a difference is reported once.
COMPARED = ("timeout", "script_check", "verification_off", "effects_snapshot", "argument_strictness",
            "observe_budget_chars", "document_budget_chars", "overview_on_open",
            "structured_content_with_images")


def settings_path() -> Path:
    from illustrator_mcp import service
    return service.state_dir() / SETTINGS_FILE


def read_settings(path: Optional[Path] = None) -> Dict[str, str]:
    """The file's ``KEY=VALUE`` pairs; an absent or unreadable file is no settings."""
    try:
        text = (path or settings_path()).read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def _config_keys() -> List[str]:
    from illustrator_mcp.config import Config
    return [name.upper() for name in Config.model_fields]


def is_policy_key(key: str) -> bool:
    upper = key.upper()
    if upper in LOCATION_KEYS:
        return False
    return (upper in _config_keys() or upper in ("READ_ROOTS", "WRITE_ROOTS")
            or upper.startswith("ILLUSTRATOR_MCP_"))


def service_environment(environ: Mapping[str, str], settings: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment of an auto-started service: ``environ`` without its policy settings, with
    the settings file's."""
    env = {key: value for key, value in environ.items() if not is_policy_key(key)}
    for key, value in (read_settings() if settings is None else settings).items():
        if key.upper() in LOCATION_KEYS:
            continue  # the file sets policy, never which bridge or service
        env[key] = value
    return env


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def client_policy() -> dict:
    """This process's policy, as a client reports it: its configured roots (resolved) and its
    compared settings."""
    from illustrator_mcp import file_roots
    from illustrator_mcp.config import config
    policy: Dict[str, Any] = {"version": 1, "settings": {name: _jsonable(getattr(config, name, None))
                                                         for name in COMPARED}}
    for kind in (file_roots.READ, file_roots.WRITE):
        configured = file_roots.roots(kind)
        policy[f"{kind}_roots"] = [str(r) for r in configured] if configured else None
    return policy


def encode(policy: dict) -> str:
    return json.dumps(policy, separators=(",", ":"), ensure_ascii=True)


def decode(header: Optional[str]) -> Optional[dict]:
    """A client's reported policy, or None when absent or unreadable (then nothing is added)."""
    if not header:
        return None
    try:
        policy = json.loads(header)
    except ValueError:
        return None
    return policy if isinstance(policy, dict) and policy.get("version") == 1 else None


def client_roots(policy: Optional[dict], kind: str) -> Optional[List[Path]]:
    """The roots a client reported for ``kind``, or None when it has none."""
    from illustrator_mcp import file_roots
    if not policy:
        return None
    values = policy.get(f"{kind}_roots")
    if not isinstance(values, list) or not values:
        return None
    return [file_roots.resolve(v) for v in values if isinstance(v, str) and v]


def differing_settings(policy: Optional[dict]) -> List[str]:
    """The compared settings whose client value is not the service's."""
    from illustrator_mcp.config import config
    if not policy or not isinstance(policy.get("settings"), dict):
        return []
    theirs = policy["settings"]
    return [name for name in COMPARED
            if name in theirs and theirs[name] != _jsonable(getattr(config, name, None))]


def mismatch_warning(names: List[str]) -> str:
    return (f"This client's settings differ from the shared service's ({', '.join(names)}); the "
            f"service's apply to every client. To change them, set them in {settings_path()} and "
            "restart the service (illustrator-mcp stop).")
