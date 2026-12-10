# Illustrator automation surfaces and bridge coverage

This map lists every way software can drive Adobe Illustrator, what this bridge
covers, and what the `feat/bridge-upgrade` branch adds. Each row is marked:

- **covered**: a typed tool existed before this branch.
- **catalog**: an operation in the new catalog, reached through
  `illustrator_search_tools` / `illustrator_get_tool_schema` / `illustrator_invoke_tool`.
- **added**: other additions on this branch.
- **out**: not reachable from this bridge, or not public.

Research date: December 2026. Every catalog operation with a live test was run
against Illustrator 31.0.1 on Windows (`tests/live_catalog.py`).

## 1. The front door (modelled on the Premiere MCP bridge)

Agents see four extra tools instead of a hundred schemas:

| Tool | Does |
|---|---|
| `illustrator_verify_connection` | Starts Illustrator if it is not running, waits for the link (panel or COM), and returns `userActionRequired` + `nextStep` when only the user can fix it. Reads the panel's heartbeat file to tell "panel never ran" from "panel running but not connected". |
| `illustrator_search_tools` | Word search over 125 catalog operations in 19 categories; an empty query lists categories. No host call. |
| `illustrator_get_tool_schema` | One operation's JSON schema, notes and a worked example. No host call. |
| `illustrator_invoke_tool` | Validates arguments against the schema, then runs the operation through the same job, journal and document-pin pipeline as the other tools. |

Catalog source: `illustrator_mcp/catalog/` (runtime helpers in `runtime.jsx`, one spec
module per area). Coordinates are points, artboard-relative, y down; items are
referred to by name, `uuid:<id>` or `selection`.

## 2. Ways in

| Surface | What it is | Status |
|---|---|---|
| ExtendScript DOM | ES3 object model | Main execution path |
| CEP panel (HTML + Node.js) | WebSocket client to the Python server | covered; **added**: per-session token, start with Illustrator (`StartOn`), heartbeat file |
| Windows COM (`Illustrator.Application`) | `DoJavaScript` from outside the app, no panel | out: tried on this branch and removed; releasing the COM link crashed Illustrator 31 (access violation) |
| macOS AppleScript (`do javascript`) | Same idea as COM on macOS | out (not on this branch) |
| UXP plugins | Adobe's modern plugin runtime | out: not open to third-party Illustrator developers in 2026 |
| C++ Plugin SDK | Native plugins | out |
| Actions (`.aia`) | `app.doScript`, `app.loadAction` | **catalog**: `run_action`, `load_actions` |
| Menu commands | `app.executeMenuCommand(id)` | **catalog**: `run_menu_command` (known-safe list; others need `allow_unlisted`), `list_menu_commands` |
| BridgeTalk | Message Photoshop, InDesign… | **catalog**: `send_to_app` |

## 3. Catalog by category (125 operations)

| Category | Operations |
|---|---|
| application | app_info, set_dialogs, redraw, list_fonts |
| document | list_documents, document_info, create_document, open_document, activate_document, save_document, close_document |
| artboards | list/add/remove/set/activate/fit/rearrange artboards |
| layers | list/add/set/delete/arrange/activate layers, move_to_layer |
| selection, view | get_selection, select, select_all, deselect, select_similar, zoom, screen_mode |
| shapes | rectangle (rounded), ellipse, polygon, star, line, path (smooth) |
| items | item_info, list_items, move, resize, rotate, reflect, duplicate, delete, rename, set_appearance, arrange, group, ungroup, clipping_mask, compound_path, align, distribute, lock_hide |
| text | point/area/on-path text, set_text, style_text (ranges), find_replace_text, list_text, create_outlines, text styles |
| color, styles | fill, stroke, gradients, swatches (add/delete/list), colors_in_use, recolor, graphic styles, brushes |
| effects, paths | drop shadow, blur, offset, round corners, roughen, any LiveEffect XML, expand appearance, Pathfinder (8 ops), outline stroke, join, simplify, add anchors, path_points |
| symbols, images | list/create/place/break symbols, place_image, list_links, relink, embed, image_trace, rasterize |
| export | PNG, JPG, SVG, PDF, Export for Screens (formats × scales), selection to PNG |
| data | variables, binding, data sets, CSV merge with one export per row |
| automation | actions, menu commands, undo/redo, BridgeTalk |
| inspect | off-artboard items, small text, thin strokes, empty/unpainted items, RGB-in-CMYK, document stats |

Not exposed: printing (physical side effects), generative features (no script entry points).

## 4. Bridge quality

| Feature | Status |
|---|---|
| Origin and Host check on the panel socket | covered |
| Per-session secret token (subprotocol `mcp.token.<secret>`) | **added** |
| Job coordinator, timeout reconciliation, journal, document pin | covered; catalog lifecycle operations move the pin like `illustrator_document` |
| Unit tests without Illustrator (fake host), incl. every catalog script parsed by Node | **added** (`tests/`) |
| Live catalog runner in a throwaway document | **added** (`tests/live_catalog.py`) |
| CI on Windows and Linux | **added** (`.github/workflows/ci.yml`) |

## 5. Other Illustrator MCP servers reviewed

| Repo | Approach | Ideas taken |
|---|---|---|
| jinkeda/Illustrator_MCP | CEP + WebSocket, job coordinator | base of this branch |
| Elguajo/Illustrator_MCP | Older sibling with more tools | session-secret handshake; artboard/swatch tool shapes |
| gherardo200-glitch/illustrator-mcp | Many small tools | artboard and selection shapes |
| kahrcitect, Christancho-co, ereencaan | Windows COM + ExtendScript | none (COM removed after it crashed Illustrator) |
| hyukudan/kirei-adobe-mcp | Multi-app suite, risk tiers | allow-list for menu commands |
| Premiere MCP bridge (installed locally) | search/schema/invoke front door, auto-start, heartbeat | front door, heartbeat, verify-first flow |
| victorwhale/illustrator-mcp | CEP HTTP, macOS | none (no licence, open CORS) |
