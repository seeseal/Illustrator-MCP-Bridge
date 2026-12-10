# Illustrator MCP Bridge

Let AI assistants drive Adobe Illustrator through a CEP panel, the way the Premiere MCP
bridge drives Premiere Pro: a panel inside Illustrator, a local MCP server, and a small
front door of four tools in front of a **catalog of 125 Illustrator operations**.

![Poster drawn in Illustrator through this bridge](examples/artwork/you_deserve_your_dreams.png)

*Drawn in Illustrator through this bridge: fully editable vectors and live text
([examples/artwork](examples/artwork/README.md)).*

## What this fork adds

This project builds on [jinkeda/Illustrator_MCP](https://github.com/jinkeda/Illustrator_MCP)
(server 4.1.0, panel 1.0.6), which provides the CEP panel, the WebSocket bridge, the job
coordinator, the journal and the typed tools. On top of it:

| Addition | What it does |
|---|---|
| **Catalog front door** | `illustrator_verify_connection`, `illustrator_search_tools`, `illustrator_get_tool_schema`, `illustrator_invoke_tool`. An agent searches 125 operations instead of loading 125 schemas. |
| **125-operation catalog** | Documents, artboards, layers, selection, shapes, transforms, align/distribute, text and text styles, fills, strokes, gradients, swatches, graphic styles, brushes, live effects, Pathfinder, symbols, images, Image Trace, rasterize, PNG/JPG/SVG/PDF export, Export for Screens, variables and CSV data merge, actions, menu commands, BridgeTalk, preflight-style audits. |
| **Verify-first connection** | `illustrator_verify_connection` starts Illustrator if needed, waits for the panel, and returns `userActionRequired` + `nextStep` when only the user can fix something. |
| **Panel auto-start** | The panel loads when Illustrator starts (`StartOn`), so the bridge connects without opening it from the menu. |
| **Panel heartbeat** | The panel writes `~/.illustrator-mcp/panel-heartbeat.json`, so the server can tell "panel never ran" from "panel running but not connected". |
| **Per-session panel token** | The server writes a secret to `~/.illustrator-mcp/panel-token-<port>.json`; the panel sends it as a WebSocket subprotocol. Other local web pages cannot drive Illustrator. |
| **Document pin for lifecycle ops** | Catalog create/open/activate move the document pin like the typed `illustrator_document` tool, so later edits land in the right document. |
| **Tests and CI** | 102 unit tests against a fake host (every catalog script is also syntax-checked with Node), a live runner that exercises every catalog operation in a throwaway document, and GitHub Actions on Windows and Linux. |
| **Capability map** | [docs/CAPABILITIES.md](docs/CAPABILITIES.md): every way to automate Illustrator and what this bridge covers. |

Verified live on Illustrator 31.0.1 (Windows): all 118 catalog operations that have a
live test pass through the panel.

A Windows COM transport was tried and **removed**: releasing the COM connection crashed
Illustrator 31. The bridge works only through the CEP panel.

## Requirements

- Python 3.10 or newer
- Adobe Illustrator 2021 (25.0) or newer on Windows or macOS (live-tested: 31.0.1 on Windows)
- Node.js and npm, to build the panel
- An MCP client that supports stdio (Claude Code, Claude Desktop, …)

## Install

From this folder:

```sh
python -m venv .venv
.venv\Scripts\activate            # macOS: source .venv/bin/activate
python -m pip install -e ".[geometry]"
cd cep-extension
npm ci
npm run build
python validate_panel.py
cd ..
install-cep.bat                   # macOS: bash install-cep.sh
```

The installer copies the panel to Adobe's CEP extensions folder and enables unsigned
extensions (`PlayerDebugMode` for CEP 10–13). Restart Illustrator once; the panel then
starts with it. You can also open it from **Window > Extensions > MCP Control**.

### macOS notes

- Install with `bash install-cep.sh`. The panel goes to
  `~/Library/Application Support/Adobe/CEP/extensions/com.illustrator.mcp.panel`, and the
  installer runs `defaults write com.adobe.CSXS.<n> PlayerDebugMode 1`, then restarts
  `cfprefsd` so CEP sees the setting without logging out.
- Use `python3` if `python` is not on your path, and `source .venv/bin/activate`.
- In the MCP client configuration the interpreter is
  `/path/to/Illustrator-MCP-Bridge/ib/.venv/bin/python`.
- `illustrator_verify_connection` finds Illustrator in
  `/Applications/Adobe Illustrator */` and starts it with `open -a`. Set `ILLUSTRATOR_EXE`
  to the `.app` path if it lives elsewhere.
- Catalog paths can be POSIX paths such as `~/Desktop/out.png`.
- Status: the macOS paths are covered by unit tests and CI on `macos-latest`, but the
  live catalog has so far been run only on Windows. Run `python tests/live_catalog.py` on a
  Mac to confirm.

## Connect your MCP client

```json
{
  "mcpServers": {
    "illustrator": {
      "command": "C:/path/to/Illustrator-MCP-Bridge/ib/.venv/Scripts/python.exe",
      "args": ["-B", "-m", "illustrator_mcp.server"],
      "env": { "WS_HOST": "127.0.0.1", "WS_PORT": "8081", "TIMEOUT": "30" }
    }
  }
}
```

On macOS the interpreter is `.venv/bin/python`. The default endpoint is
`ws://127.0.0.1:8081`. To use another port, set `WS_PORT` and put
`{"endpoint":"ws://127.0.0.1:8082"}` in `connection.json` in the installed panel folder
(template: `cep-extension/connection.example.json`). Only one client should run the
server at a time.

## Use it

1. **`illustrator_verify_connection`** once per session.
2. **`illustrator_search_tools`** with words, e.g. `{"params": {"query": "export png"}}`.
   An empty query lists the 19 categories.
3. **`illustrator_get_tool_schema`** with the exact name, for its arguments and an example.
4. **`illustrator_invoke_tool`**, e.g.
   `{"params": {"name": "create_star", "arguments": {"cx": 200, "cy": 150, "radius": 80, "fill": "#e76f51"}}}`.

Catalog conventions: coordinates are points, artboard-relative, y down. Items are
referred to by name, `uuid:<id>` or `selection`. Colours are `#hex`, `rgb`, `cmyk`,
`gray`, a swatch name or `none`. Arguments are validated before anything reaches
Illustrator.

The original typed tools are still available: `illustrator_document`,
`illustrator_observe`, `illustrator_get_document`, `illustrator_query_items`,
`illustrator_execute_script`, `illustrator_place_file`, `illustrator_path_boolean`,
`illustrator_path_import_svg`, `illustrator_preflight_check`,
`illustrator_export_document`, `illustrator_history`, `illustrator_job_status` and
`illustrator_connection_status`. A Python SDK and a local HTTP API are described in
[docs/SDK.md](docs/SDK.md) and [docs/HTTP_API.md](docs/HTTP_API.md).

## Tests

```sh
pytest                         # unit tests, no Illustrator needed
python tests/live_catalog.py   # every catalog operation, live, through the panel
```

The live runner needs Illustrator open with the panel installed, and no other MCP server
holding the port. It works only in documents it creates and closes them without saving.

## Project layout

| Path | Contents |
|---|---|
| `illustrator_mcp/catalog/` | Catalog runtime (`runtime.jsx`) and one spec module per area |
| `illustrator_mcp/tools/catalog_tools.py` | The four front-door tools |
| `illustrator_mcp/bridge/panel_token.py` | Panel token file handling |
| `cep-extension/src/connection/PanelToken.ts`, `PanelHeartbeat.ts` | Panel side of the token and heartbeat |
| `tests/` | Unit tests, fake host, live catalog runner |
| `examples/artwork/` | The poster: `.ai`, the `.jsx` that draws it, a `.png` preview |

## Limitations

- Alpha software. Save your work before automated edits.
- A timeout does not mean Illustrator stopped: check `illustrator_job_status` before
  retrying an edit.
- `export_pdf` saves the document as the PDF (Illustrator's scripting has no "save a
  copy" for PDF), so save the `.ai` first.
- `run_menu_command` refuses commands not on its known-safe list unless
  `allow_unlisted` is true, because unlisted ones may open a dialog that blocks Illustrator.
- Printing and generative features are not exposed.

## Credits

- **seeseal**: project direction, the Premiere-bridge model, live testing on their own
  Illustrator, and the poster reference.
- **Claude** (Anthropic, via Claude Code): the catalog, front door, panel token and
  heartbeat, tests, CI, documentation and the poster script.
- **Keda Jin** ([jinkeda/Illustrator_MCP](https://github.com/jinkeda/Illustrator_MCP)):
  the original server, CEP panel, bridge and job coordinator this project is built on.

## License

MIT; see [LICENSE](LICENSE). The original copyright notice of Keda Jin is kept, as the
MIT licence requires. Bundled third-party files keep their own notices.
