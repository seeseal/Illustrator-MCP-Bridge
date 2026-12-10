"""macOS and Windows paths that cannot be exercised on the machine running the tests."""
from pathlib import Path

import pytest

from illustrator_mcp.tools import catalog_tools

ROOT = Path(__file__).resolve().parents[1]


def test_shell_scripts_use_lf_and_a_shebang():
    for script in ROOT.glob("*.sh"):
        data = script.read_bytes()
        assert data.startswith(b"#!"), script.name
        assert b"\r\n" not in data, f"{script.name} has CRLF; macOS would fail with 'bad interpreter'"


def test_installer_enables_current_cep_runtimes():
    import importlib.util
    spec = importlib.util.spec_from_file_location("install_cep", ROOT / "install_cep.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert {10, 11, 12, 13} <= set(module.CSXS_VERSIONS)


def test_find_illustrator_on_macos(monkeypatch):
    monkeypatch.delenv("ILLUSTRATOR_EXE", raising=False)
    monkeypatch.setattr(catalog_tools.sys, "platform", "darwin")
    apps = ["/Applications/Adobe Illustrator 2026/Adobe Illustrator.app",
            "/Applications/Adobe Illustrator 2027/Adobe Illustrator.app"]
    monkeypatch.setattr(catalog_tools.glob, "glob", lambda pattern: list(apps) if pattern.startswith("/Applications/") else [])
    assert catalog_tools.find_illustrator() == apps[-1]


def test_launch_on_macos_uses_open(monkeypatch):
    calls = []
    monkeypatch.setattr(catalog_tools.sys, "platform", "darwin")
    monkeypatch.setattr(catalog_tools.subprocess, "Popen", lambda args, **kw: calls.append(args))
    catalog_tools._launch("/Applications/Adobe Illustrator 2027/Adobe Illustrator.app")
    assert calls == [["open", "-a", "/Applications/Adobe Illustrator 2027/Adobe Illustrator.app"]]


def test_running_check_on_macos_uses_pgrep(monkeypatch):
    seen = []

    class Done:
        returncode = 0

    monkeypatch.setattr(catalog_tools.sys, "platform", "darwin")
    monkeypatch.setattr(catalog_tools.subprocess, "run", lambda args, **kw: seen.append(args) or Done())
    assert catalog_tools._illustrator_running() is True
    assert seen == [["pgrep", "-x", "Adobe Illustrator"]]


@pytest.mark.parametrize("home", ["/Users/someone", "C:/Users/someone"])
def test_heartbeat_path_is_under_home(monkeypatch, home):
    monkeypatch.delenv("ILLUSTRATOR_MCP_TOKEN_DIR", raising=False)
    monkeypatch.setattr(catalog_tools.os.path, "expanduser", lambda p: p.replace("~", home))
    path = catalog_tools.heartbeat_path().replace("\\", "/")
    assert path == home + "/.illustrator-mcp/panel-heartbeat.json"
