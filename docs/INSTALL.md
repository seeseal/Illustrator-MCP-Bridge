# Installation

One package (`illustrator-mcp`) and one Illustrator panel (MCP Control) serve all three ways of
using Illustrator: an MCP client, the Python SDK, and the local HTTP interface. Install both once,
then follow the section for your use.

## Requirements

| Requirement | Why |
| --- | --- |
| Windows 10/11 (tested) or macOS (installer provided, not yet qualified) | |
| Adobe Illustrator 25.0 (CC 2021) or later | Runs the panel and the scripts |
| Python 3.10, 3.11 or 3.12 | The package |
| Node.js and npm (Vite 6) | Building the panel from source |

## 1. The Python package

From a source checkout (the repository or the release source archive):

```bash
git clone https://github.com/jinkeda/Illustrator_MCP.git
cd Illustrator_MCP
python -m venv .venv
.venv\Scripts\activate            # macOS: source .venv/bin/activate
python -m pip install ".[geometry]"
```

`[geometry]` adds `pyclipper`, used by boolean path operations. A built wheel installs the same
way: `python -m pip install "illustrator_mcp-4.1.0-py3-none-any.whl[geometry]"`. The wheel holds
the Python package only; the panel comes from the source archive.

## 2. The panel (MCP Control)

Close Illustrator, then from the source checkout:

```bash
cd cep-extension
npm ci
npm run build
cd ..
.\install-cep.bat                 # Windows, with the Python environment activated
./install-cep.sh                  # macOS
```

The installer copies the panel into Adobe's per-user CEP extensions folder, enables loading of
unsigned panels (`PlayerDebugMode`) for CEP 10, 11 and 12, validates the copy before activating
it, and restores the previous panel if activation fails.

If the installer fails, install by hand: copy the built `cep-extension` folder to
`%APPDATA%\Adobe\CEP\extensions\com.illustrator.mcp.panel` (macOS:
`~/Library/Application Support/Adobe/CEP/extensions/com.illustrator.mcp.panel`), then enable
unsigned panels for CEP 10 to 12:

```powershell
reg add "HKCU\Software\Adobe\CSXS.10" /v PlayerDebugMode /t REG_SZ /d 1 /f   # also CSXS.11, CSXS.12
```

```bash
defaults write com.adobe.CSXS.10 PlayerDebugMode 1                           # also CSXS.11, CSXS.12
```

Start Illustrator and open **Window > Extensions > MCP Control**. The panel connects to
`ws://127.0.0.1:8081` when a server, the service or an embedded SDK client is running.

When upgrading, reinstall both the package and the panel: a new package with an old panel keeps
the old protocol.

## 3. Check

```bash
illustrator-mcp doctor
```

It reports the package version, whether the panel is installed and allowed to load, whether a
service is running, who holds port 8081, and whether a panel is connected. It changes nothing and
ends with the modes usable now.

## 4. Use

### From an MCP client (Claude, Codex ...)

Register the server with the client, as the README shows for its MCP client
configuration (command: the environment's Python; arguments: `-B -m illustrator_mcp.server`).
The client starts the server itself.

### From Python, alone (embedded SDK)

```python
import asyncio
from illustrator_mcp.sdk import connect

async def main():
    async with connect("embedded") as ai:
        print((await ai.call("illustrator_connection_status", {})).result.data["ready"])

asyncio.run(main())
```

The script owns port 8081 while it runs, so no MCP client's server may run at the same time.
See [SDK.md](SDK.md).

### Several clients at once: the shared service (attached SDK, HTTP, MCP clients)

```bash
illustrator-mcp serve             # in its own terminal; `illustrator-mcp stop` ends it
```

The service owns port 8081 and answers on `http://127.0.0.1:8091` (setting `SERVICE_PORT`).
MCP clients started afterwards attach to it automatically, `connect()` in Python picks it, and
other languages use [the HTTP interface](HTTP_API.md). `illustrator-mcp status` shows sessions
and the editing owner; `illustrator-mcp release` frees an owner that went away.

Optional file roots confine what the typed file operations may read and write:
`illustrator-mcp serve --read-root D:\figures --write-root D:\figures\out` (or `READ_ROOTS` and
`WRITE_ROOTS`).

## Examples

```bash
python examples/01_create_and_edit.py
```

Each example creates and closes its own document and refuses to run while another document is
open. See [examples/README.md](../examples/README.md).

## Uninstall

`python -m pip uninstall illustrator-mcp`; remove the `com.illustrator.mcp.panel` folder from the
CEP extensions folder (`%APPDATA%\Adobe\CEP\extensions` on Windows,
`~/Library/Application Support/Adobe/CEP/extensions` on macOS); delete the service state in
`%LOCALAPPDATA%\illustrator-mcp` (macOS and Linux: `~/.local/state/illustrator-mcp`).
