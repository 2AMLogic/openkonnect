# openkonnect

An MIT-licensed MCP server that lets an LLM agent drive a **running KiCad 10**:
schematic, layout, placement, routing, design review and manufacturing tools,
through KiCad's IPC API.

Part of the **[2AM Logic](https://2amlogic.com)** open PCB stack alongside **[kicad-tools](https://github.com/2AMLogic/kicad-tools)** ([kicad-tools.org](https://kicad-tools.org) — headless CLI, C++ router & tapeout dossiers) and **[pcba-bench](https://github.com/2AMLogic/pcba-bench)** (10-board unattended agentic PCBA benchmark).

> **Status: Phase 0 bootstrap.** The MCP server runs and exposes read-only
> tools that inspect the session and the open board, plus the snapshot, save,
> sync and handoff tools that write files or reload the editor (see
> [Tools](#tools)).
> See [ROADMAP.md](ROADMAP.md) for the plan and
> [spec/capabilities.md](spec/capabilities.md) for what each tool does.

## Quickstart

**1. Install.** You need [uv](https://docs.astral.sh/uv/) and Python 3.10 or
newer. `uv sync` installs kicad-tools 0.39.0 (the `>=0.39,<0.40` series), whose
command line is `kct`.

```bash
git clone https://github.com/2AMLogic/openkonnect
cd openkonnect
uv sync
uv run openkonnect --version
```

`render_board` also uses the system's Cairo library (`libcairo`, for example
`libcairo2` on Debian or `brew install cairo` on macOS), and `kicad-cli` from
your KiCad install for its layer plots.

**2. Turn on KiCad's API server.** In KiCad 10, open *Preferences > Plugins*,
check **Enable KiCad API**, and restart KiCad. The API is off by default.
Then open your board in the PCB editor. Check the connection with:

```bash
uv run openkonnect status
```

It prints `session_status` as JSON. `"ipc_reachable": true` means the server
can reach KiCad. Otherwise `reason` says what is wrong, for example
`kicad_not_running` or `ipc_disabled`.

**3. Register the server with your MCP client.** The server speaks MCP over
stdio. For Claude Code, run:

```bash
claude mcp add openkonnect -- uv run --directory /path/to/openkonnect openkonnect serve
```

For clients configured with JSON (Claude Desktop, Cursor and similar):

```json
{
  "mcpServers": {
    "openkonnect": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/openkonnect", "openkonnect", "serve"],
      "env": { "OPENKONNECT_TIMEOUT": "5" }
    }
  }
}
```

### Tools

| Tool | Spec | What it returns |
|------|------|-----------------|
| `session_status` | SES-01 | Whether KiCad is running and its API reachable, versions, instance, project directory, open documents with dirty state, and which tools this instance supports. "Not running" and "API disabled" come back as data, not errors. |
| `list_instances` | SES-02 | Every KiCad instance whose API socket can be found: endpoint, process id, whether it answered, KiCad version, open board path, and why not if it did not answer. No sockets is an empty list; a platform that cannot list sockets says `listable: false`. Sockets are probed one at a time, each bounded by the call timeout. |
| `select_instance` | SES-03 | Chooses which KiCad instance later calls talk to, by `endpoint` or by the `board_path` it has open, and returns the instance, its KiCad version and open documents. No match is `not_found`, two are `ambiguous_reference`. Afterwards a restarted or different instance is `instance_changed` on every call until you select again. Instances that could not be checked are named, and a single readable match is still selected. Sockets are probed one at a time, each bounded by the call timeout. |
| `board_summary` | LAY-01 | Live overview of the open board, unsaved changes included: path, title block, layer counts, counts of footprints, nets, tracks, vias and zones, outline size, dirty state. |
| `board_outline` | LAY-08 | The outline of the open board, unsaved changes included: the closed polygons that make it up (file frame, mm, each with a role of `outline` or `hole`), the extents, the board-frame offset and KiCad's grid and drill origins in both frames. Arcs and circles are sampled into segments. Footprint-owned Edge.Cuts graphics count. No Edge.Cuts shapes is `present: false`; shapes that do not close are `closed: false` with the open chains and the gap that defeated them, never a rectangle. |
| `list_footprints` | LAY-02 | Live list of the board's footprints, unsaved changes included: refdes, value, library ID, position (file and board frames, with the offset between them), rotation, side, locked, attributes and fields. Optional filters: `refs`, `side`, `box` (frame required), `selected_only`; a filter matching nothing is an empty list. |
| `footprint_pads` | LAY-03 | Live pads of the footprints named in `refs` (`R1` for all its pads, `R1.2` for one), unsaved changes included: `REF.PAD`, number, net, position (file and board frames, with the offset), layers, shape and size. An unknown reference or pad is `not_found`; a net that cannot be read is `net: null` with `net_state: "unknown"` and a reason, never unconnected. |
| `get_selection` | SES-08 | What is selected in the PCB editor, as file-level references `kct` accepts (reference designators, `REF.PAD`, nets), plus other items with session-scoped ids and the selection's bounding box. An empty selection is an ordinary result. |
| `list_nets` | LAY-04 | The nets on the open board with each net's net class and pad count; optional glob `pattern` and `net_class` filters. `include_items` adds the items on each net (pads as `REF.PAD`, other copper with session ids) and needs KiCad 10.0.1, else `unsupported_on_this_kicad`. |
| `list_copper` | LAY-05 | The tracks, arcs and vias on the open board, unsaved changes included: session id, kind, net, layer (a via: its drill span), width, endpoints or centre in both frames, length (an arc's true arc length; a via has none), a via's diameter, drill and type, and locked state, plus the total length per net over the filtered items. Optional `net`, `layer`, `box` (frame required; keeps an item when any point it reports is inside) and `locked_only` filters; a filter matching nothing is an empty list, an unknown layer is `invalid_argument`. |
| `list_zones` | LAY-06 | The copper zones and rule areas on the open board, unsaved changes included: session id, name, net, layers, priority, pad-connection style, filled and locked state; a rule area also lists what it keeps out. Optional `net` and `layer` filters; a filter matching nothing is an empty list, an unknown layer is `invalid_argument`. |
| `layers_and_stackup` | LAY-07 | The open board's enabled layers (canonical and user names) and its physical build-up as currently set in the editor, unsaved changes included: the stackup top to bottom, per row its kind, layer, user name, enabled flag, thickness and material, with the dielectric type and each sub-layer's `epsilon_r`/`loss_tangent`/thickness where KiCad gives them, plus the copper count and the total thickness. Lengths in millimetres; anything KiCad does not report is `null`. |
| `design_rules` | LAY-09 | The design rules in the open board's **saved** project files: board minimums, net classes with their patterns and assigned nets, and the `.kicad_dru` custom rules if there are any, with the hash of each file read. Unsaved edits in KiCad's rules dialog are not visible. A value the file does not set is `null` or absent, never a filled-in default. Optional `net_class` filter; optional `rule` filter (a custom rule's name or a board minimum's key); an unknown name is `not_found`. |
| `view_state` | SES-16 | The active layer and the visible layers of the PCB editor, live, by canonical and user name. A visible layer not enabled on the board is included, and a layer the client cannot name is an entry with a null name and KiCad's layer number. The viewport is not reported. Read-only: setting layers is not built. |
| `show_findings` | SES-09 | Selects in the editor the items that kicad-tools findings (`kct ... --format json`) point at, and reports per finding what resolved, what did not and why, and which findings may be stale. |
| `save_before_external_write` | SES-04 | Before a `kct` command touches the open board: each document's state before, the action taken (none, saved or refused), and the file and editor hashes to pass to `sync_from_disk`. Refuses a dirty or unknown board unless `allow_save`. See [the handoff protocol](docs/handoff-protocol.md). |
| `sync_from_disk` | SES-05 | After a `kct` command wrote the board: per document, whether the editor was reloaded from the file and whether unsaved changes were discarded. Refuses, changing nothing, when the editor may hold unsaved work, unless `discard_unsaved`. See [the handoff protocol](docs/handoff-protocol.md). |
| `snapshot_board` | SES-11 | Writes the open board, unsaved changes included, to a new `.kicad_pcb` for `kct` to analyse, without saving: in `output_dir` (absolute) or a new temporary directory, with copies of the project's `.kicad_pro` and `.kicad_dru`. Returns the snapshot's path, ID, time and hash, the saved file's hash, whether the two differ and by which comparison. Never overwrites a file. If `kct` cannot load the snapshot the call fails with `kicad_tools_failed` and the snapshot is kept. |
| `compare_with_disk` | SES-12 | Whether, and how, the open board, unsaved changes included, differs from its saved file: `differs` is `true`, `false` or `"unknown"`, with a `basis`, and a summary of footprints added, removed, moved or changed (pads as `REF.PAD`) and of copper, zones and graphics by id. `false` only when the editor's text equals the file; otherwise `kct pcb diff` compares them, and finding nothing is `"unknown"` because it does not cover the whole board. Optional `kinds`: `footprints`, `copper`, `zones`, `graphics`. Saves nothing and leaves no files behind. |
| `placement_report` | PLC-01 | Lists placement conflicts and bypass-capacitor distance findings from one temporary snapshot of the open board. Omit `scope` for the board, pass `"selection"`, or supply a list such as `["R1", "U2"]`. Problems and their total follow that scope. The optimizer score covers the whole board and is `null` if optimization fails or any footprints share a ref. If the outline is not a single rectangle, board-edge findings are listed in `unverified`, outside the total and verdict, and the score counts only for component overlap or DRC. The verdict is `fail` for any problem in scope or an infeasible score in board scope. Otherwise it is `incomplete` for gaps listed in `not_run` or `pass` for complete coverage. |
| `quick_check` | REV-01 | Design-rule findings (`kct check`) for a temporary snapshot of the open board, unsaved changes included, with `signoff: false` and the snapshot ID; never sign-off. Optional `mfr` (manufacturer profile; the result names the one used) and `only` (subset of checks). Lists at most 100 findings, errors first, with `counts` over all of them. `not_run` names every check that did not run, so an empty list is not a pass; a `kct` crash or unreadable output is an error. The result passes to `show_findings` as it is. Saves nothing and leaves no files behind. |
| `signoff_check` | REV-02 | Two-engine sign-off on the first open board: `kct check` and `kicad-cli pcb drc` with zones refilled. Saves that board as `save_before_external_write` does (`allow_save` is needed on KiCad 10 when dirty state is unknown); both engines run on a temporary, hash-checked copy of the project, so the check changes none of its files. `verdict` is `pass` only if both engines ran with 0 errors, `fail` if either found errors (unconnected items included), otherwise `incomplete`, and `reasons` says why. A missing `kicad-cli` or a check that did not run is never a pass, so a board without a schematic or a `kct export` bundle is not `pass`. Optional `mfr` (manufacturer profile). Each engine reports `ran`, counts and findings; `engines.kct` passes to `show_findings`. The schematic's saved state is not verified (KiCad 10). |
| `mistake_scan` | REV-04 | Common design mistakes (`kct detect-mistakes`, for example a thin power trace), each explained, in a temporary snapshot of the open board, unsaved changes included, with `signoff: false` and the snapshot ID. Optional `categories` restricts the scan; an unknown name is `invalid_argument` with the accepted ones. Lists at most 100 findings, errors first, with `counts` over all of them. Reports each check's coverage, `coverage_complete`, and `categories_not_checked` (categories in which nothing ran), so an empty list is not a pass; a `kct` failure or unreadable output is an error. The project's schematic is not read, so checks that need it are incomplete. The result passes to `show_findings` as it is. Saves nothing and leaves no files behind. |
| `render_board` | LAY-18 | A PNG of the open board, unsaved changes included, rendered by kicad-tools from a temporary snapshot whose ID the result gives; no file is kept and the board is not saved. By default, or with `layers` (canonical names of enabled layers), a plot of those layers, which needs `kicad-cli`. With `area` (`{x0_mm, y0_mm, x1_mm, y1_mm, frame: 'file'\|'board'}`, at least 0.5 mm a side) and/or `highlight_nets` (exactly one net), a drawing of every copper layer, which takes no `layers`. `format` is `png` only. A missing `kicad-cli` is `kicad_cli_missing`. |
| `fab_cost_estimate` | MFG-04 | **Partly built.** An itemised fabrication and assembly cost estimate (`kct estimate cost`), not a quote, for a temporary snapshot of the open board, unsaved changes included, with the snapshot ID and stated assumptions. Assembly details are inferred from the PCB; caller-supplied assembly options are **pending** (kicad-tools 0.39.0 offers none) and supplying one is `invalid_argument`. The schematic is not read and DNP or exclude-from-BOM parts are still counted. Optional `quantity` (positive integer, default 10), `mfr` (default `jlcpcb`; only some have their own pricing table, and the result says so) and `online_pricing` (default off; allows LCSC lookup, and `pricing` gives each item's actual source). kct needs its optional `parts` extra (`requests`), which openkonnect does not install, to fetch from LCSC; without it an uncached part stays `estimated` and is listed in `lookup_unavailable`. |
| `run_kct_handoff` | SES-06 | Runs one allow-listed `kct` write command on the open board through the whole protocol (check, save, run, reload only on success) and reports each step and the command's result. `route` needs `-o {board} --timeout 0`. See [the handoff protocol](docs/handoff-protocol.md). |

On KiCad 10, `dirty` is always `"unknown"` with `dirty_basis: "none"`: KiCad
10's API cannot report unsaved changes. Treat `unknown` as dirty.

Every failure is a structured error (`code`, `message`, `retryable`,
`details`), and every result carries `meta` with the time bound used and the
number of busy retries.

| Setting | Flag | Environment | Default |
|---------|------|-------------|---------|
| Bound on one tool call (s) | `--timeout` | `OPENKONNECT_TIMEOUT` | 5 |
| Bound on one IPC request (s) | `--request-timeout` | `OPENKONNECT_REQUEST_TIMEOUT` | 2 |
| Retries when KiCad is busy | `--busy-retries` | `OPENKONNECT_BUSY_RETRIES` | 3 |
| API socket | `--socket` | `OPENKONNECT_SOCKET` | discovered |

### Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest -rs
```

Unit tests run against a fake IPC backend. Tests marked `live_kicad` drive
the open KiCad editor (they save, reload and change its selection), so they
are skipped unless pytest is given `--live`, whatever `-m` filter or test path
is passed; `uv run pytest -rs` (and CI) runs every other test and lists them as
skipped. To run them, start KiCad 10 with the API on and the fixture board
each test names open (`tests/fixtures/board.kicad_pcb`,
`tests/fixtures/selection.kicad_pcb` for the selection test, or
`tests/fixtures/zones.kicad_pcb` for the zones test), then run
`uv run pytest --live -m live_kicad -rs`. With `--live` they still skip when
KiCad is not reachable or the wrong board is open.

## Why this exists

In October 2026 the open-source AGPL KiCad agent plugin *Konnect* was archived,
and development moved to a commercial, closed-source successor. openkonnect is
an independent, **clean-room** implementation of the same kind of tool, under
a permissive license, so that a free live-editor agent interface for KiCad
stays available.

**openkonnect is not affiliated with, endorsed by, or derived from Konnect,
Konnect-EDA or Orchis.ai LLC.** It contains none of their code. See
[CLEANROOM.md](CLEANROOM.md) for how that is kept true.

## Design

- **Python**, built on [kicad-tools](https://github.com/2AMLogic/kicad-tools)
  (MIT). File-level work (parsing, checks, netlists, exports) comes from
  kicad-tools. openkonnect adds what needs a live editor: the IPC session,
  selection and view state, and interactive edits in an open board or schematic.
- **KiCad 10 IPC API** for the live editor, through KiCad's official
  `kicad-python` bindings (MIT; see [docs/ipc-client.md](docs/ipc-client.md)).
  No `pcbnew` SWIG bindings.
- **MCP** as the agent interface, usable from any MCP client.

## License

MIT. See [LICENSE](LICENSE). Third-party code reused with attribution is
listed in [NOTICE](NOTICE).
