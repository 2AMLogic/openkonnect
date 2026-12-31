# Work Log

Chronological record of merged pull requests and closed issues, newest first.
Maintained by the Loom Guide role; entries are appended automatically.

## Entries

## Archives

- [2026-10](work_log/WORK_LOG_2026-10.md)

### 2026-12-31

- **PR #289**: Read only the Edge.Cuts extents for render_board
- **PR #288**: Share the kicad_tools_failed error factory
- **PR #287**: Share the source-only project_files report across five temporary snapshot tools
- **PR #286**: Share one MCP annotation for non-destructive writes
- **PR #285**: Build the unexpected-exception internal_error in one errors.py factory
- **Issue #283** (closed): Share the source-only project_files report across five temporary snapshot tools
- **Issue #280** (closed): Replace four identical _failed helpers with one kicad_tools_failed factory in errors.py
- **Issue #276** (closed): Read Edge.Cuts extents without building the full outline for render_board
- **Issue #269** (closed): Build the unexpected-exception internal_error in one errors.py factory
- **Issue #266** (closed): Share one MCP annotation for the four non-destructive actions

### 2026-12-30

- **PR #282**: Remove unused Edge.Cuts count from board summary data
- **PR #278**: Build signoff_check (REV-02): the two-engine verdict on the saved board
- **Issue #255** (closed): Remove unused edge_cuts_shapes field from board_summary backend data
- **Issue #271** (closed): Build signoff_check (REV-02): the two-engine verdict on the saved board
- **Issue #270** (closed): Build mistake_scan (REV-04): common design mistakes on the open board, unsaved edits included

### 2026-12-29

- **PR #275**: Report placement problems on a snapshot of the open board (PLC-01)
- **PR #279**: Add fab_cost_estimate (MFG-04, partly built): cost estimate for the open board
- **PR #277**: Add mistake_scan (REV-04): common design mistakes on the open board
- **Issue #273** (closed): Build placement_report (PLC-01): list and score placement problems on the open board
- **Issue #272** (closed): Build fab_cost_estimate (MFG-04): an itemised cost estimate for the open board
- **PR #267**: Add quick_check (REV-01): design-rule findings for the open board
- **PR #268**: Raise the kicad-tools pin to 0.39 (#264)
- **PR #265**: Add render_board (LAY-18): an image of the open board, unsaved changes included
- **PR #260**: Add compare_with_disk (SES-12): semantic diff of the live board against the saved file
- **Issue #262** (closed): Build quick_check (REV-01): design-rule findings for the open board, unsaved edits included
- **Issue #264** (closed): Raise the kicad-tools pin from 0.29 to the current release
- **Issue #261** (closed): Build render_board (LAY-18): an image of the open board, unsaved changes included
- **Issue #259** (closed): Build compare_with_disk (SES-12): semantic board diff between the live KiCad editor and the saved file

### 2026-12-28

- **PR #258**: refactor: drop unused capability spec parsing from build_site.py
- **Issue #235** (closed): Remove the spec capability catalogue that build_site.py still generates after the site dropped it

### 2026-12-26

- **PR #254**: perf(selection): reuse the decoded kind when reading KiCad selections
- **Issue #253** (closed): Reuse the decoded kind when reading KiCad selections
- **PR #251**: fix: remove the redundant KiCad version request from snapshot_board
- **PR #252**: perf(nets): assemble LAY-04 net items in the single pad pass
- **PR #248**: test: add a zones fixture board and a live test for list_zones (LAY-06)
- **Issue #249** (closed): Remove the redundant KiCad version request from snapshot_board
- **Issue #250** (closed): Skip discarded pad geometry and the second pad pass in list_nets
- **Issue #232** (closed): Add a zone fixture board and a live test for list_zones (LAY-06)

### 2026-12-25

- **PR #247**: refactor: remove unused CONNECTION_CODES set and its self-comparison test
- **PR #243**: feat: add view_state MCP tool (SES-16, read half)
- **PR #244**: Add select_instance (SES-03) to choose between running KiCad instances
- **PR #246**: feat: add design_rules (LAY-09), report the saved project's rules and net classes
- **PR #245**: Add snapshot_board (SES-11): capture the open board without saving it
- **Issue #241** (closed): Remove the unused CONNECTION_CODES set and its self-comparison test
- **Issue #239** (closed): Build view_state (SES-16, read half): the active layer and the visible layers
- **Issue #238** (closed): Build select_instance (SES-03) so an agent can choose between running KiCad instances
- **Issue #240** (closed): Build design_rules (LAY-09): report the saved project's rules and net classes through kicad-tools
- **Issue #237** (closed): Build snapshot_board (SES-11): capture the open board to a file without saving it
- **PR #234**: Remove unread COPPER_KINDS and unused str_list name parameter
- **Issue #233** (closed): Remove unread COPPER_KINDS constant and unused str_list name parameter

### 2026-12-21

- **PR #230**: docs: refresh the roadmap to 2026-12-21

### 2026-12-19

- **Issue #197** (closed): Guide docs-maintenance tick hand-writes the WORK_PLAN receipt and body, so every tick falls off the docs-only fast path

### 2026-12-17

- **PR #227**: Bump Repo Skills 0.26.1 -> 0.29.20

### 2026-12-08

- **PR #225**: docs: point kicad-tools links to 2AMLogic org and cross-link PCB triad

### 2026-12-07

- **PR #222**: refactor: reuse the shapes kipy get_items returns in the Edge.Cuts reader
- **PR #219**: test: share one fixture-board check across the live-test guards
- **PR #218**: docs(common): fix str_list docstring's stale empty-value example
- **PR #217**: refactor: derive selection kinds from one table
- **Issue #221** (closed): Reuse kipy shape wrappers when reading board Edge.Cuts
- **Issue #216** (closed): Use one live-test fixture board check
- **Issue #215** (closed): Define each KiCad selection kind once
- **Issue #214** (closed): docs: update str_list docstring in tools/common.py for parse_refs([]) after #142
- **Issue #142** (closed): Treat empty list_footprints refs as an omitted filter

### 2026-12-06

- **PR #144**: fix: treat empty list_footprints refs as an omitted filter

### 2026-12-03

- **PR #212**: perf(pads): filter footprints before building pad owners and skip get_pads on empty matches
- **Issue #211** (closed): Skip discarded pad-owner traversal and get_pads IPC call in KipyBackend.pads

### 2026-12-02

- **PR #210**: perf(show_findings): use dict for selection IDs and drop second pass
- **PR #208**: perf: read only selection IDs for footprint filtering
- **Issue #209** (closed): Simplify selection bookkeeping in show_findings and preserve first-seen item order
- **Issue #206** (closed): Skip discarded bounding-box, outline, and pad work in list_footprints(selected_only=True)
- **PR #204**: test: move shared file-sync fakes into tests/file_sync_fakes.py
- **Issue #203** (closed): Move shared file-sync fakes out of the save test module

### 2026-12-01

- **PR #200**: perf: split footprints reader out of board_index to cut IPC calls
- **Issue #199** (closed): Split footprints reader out of board_index so list_footprints and show_findings skip discarded IPC calls
- **PR #196**: refactor: collapse repeated MCP tool decorators into one factory
- **Issue #169** (closed): Simplify repeated FastMCP tool decorators in build_server
- **Issue #157** (closed): create-pr.sh exits 126 when the private defaults config exceeds the jq argument limit

### 2026-11-30

- **PR #193**: fix: return None, not False, when tasklist exits nonzero on Windows
- **Issue #192** (closed): kicad_process_running ignores tasklist's exit status on Windows, so a failed probe reads as False
- **PR #191**: test: cover the KiCad host discovery probes' behaviour
- **Issue #189** (closed): No direct unit tests for the real KiCad host discovery probes
- **PR #188**: refactor: move KiCad host discovery helpers to host_discovery
- **PR #164**: perf(show_findings): skip the fingerprint and list scan for focus all
- **Issue #186** (closed): Move black-box KiCad host discovery helpers out of session.py
- **Issue #163** (closed): Skip unused focus bookkeeping in show_findings
- **PR #185**: refactor: move pure locator resolution to resolve_findings
- **PR #156**: test: set a new mtime on byte-identical fake board saves
- **Issue #184** (closed): Move pure finding-locator resolution out of show_findings.py
- **Issue #155** (closed): Make mock save tests reliable when consecutive writes share a timestamp

### 2026-11-28

- **PR #183**: refactor: share layer, box-frame and unit helpers in tools/common
- **PR #181**: perf: decode footprint LAY-02 details only for the board index
- **PR #178**: refactor: move kipy item decoders and board readers to backend_readers
- **Issue #182** (closed): Consolidate three duplicated C-1 filter and unit helpers into tools/common.py
- **Issue #180** (closed): Decode footprint fields only when building the board index
- **Issue #177** (closed): Move kipy item decoders and board readers out of backend.py

### 2026-11-27

- **PR #176**: test: cache kct stdout per argv in test_show_findings
- **Issue #175** (closed): Avoid running kct check three times on the same fixture in tests/test_show_findings.py
- **PR #173**: perf: defer KiCad process and configuration probes
- **Issue #172** (closed): Skip unused process and config probes in Session.probe when KiCad answers

### 2026-11-26

- **PR #170**: test: enumerate only the hash args sync_from_disk takes
- **PR #166**: refactor: move kct runner and command guards to kct module
- **PR #161**: perf: build the definition-pad list only in the selection path
- **Issue #168** (closed): Skip 400 redundant calls in the sync_from_disk hash regression test
- **Issue #165** (closed): Move kct discovery, runner and command validation out of run_kct_handoff.py
- **Issue #158** (closed): Avoid building the footprint pad list discarded by the board index
- **PR #154**: refactor: move dirty-state and fingerprint helpers to board_state
- **Issue #153** (closed): Move board dirty-state and fingerprint helpers out of session.py

### 2026-11-24

- **PR #149**: docs: repoint P-R1..P-R5 provenance URLs and README clone URL at 2AMLogic owner
- **PR #143**: refactor: fold the string-or-list validator core into common.str_list
- **PR #141**: refactor: share one smallest-item selection path for point and bbox locators
- **PR #139**: test: share the selection-board opened fixture from tests/conftest.py
- **PR #135**: docs: re-stamp kct route write-target claims with kicad-tools 0.29.0 runs
- **Issue #148** (closed): spec/capabilities.md: P-R1..P-R5 provenance URLs point at a different repo
- **Issue #140** (closed): Share the smallest-item selection rule for points and bounding boxes in show_findings
- **Issue #138** (closed): Share the selection-board fixture across six live test modules
- **Issue #113** (closed): Re-derive the kicad-tools 0.24 black-box `kct route` claims against the locked 0.29
- **Issue #91** (closed): list_footprints(refs=[]) silently returns zero footprints: five string-list validators, three empty-value rules

### 2026-11-23

- **PR #147**: test: fail in CI when the kicad-tools install kind is undeterminable
- **PR #145**: test: split kct board-origin pin into locked and upstream canary tests
- **Issue #146** (closed): Guard against the kct board-origin canary silently skipping both tests
- **Issue #136** (closed): kicad-tools-main canary red: test_kct_board_origin_ignores_footprint_edge_cuts_graphics (upstream now counts footprint Edge.Cuts)

### 2026-11-19

- **PR #133**: chore: run Squad installer pass to v0.19.41 (wait alias, opencode adapter, metadata)
- **PR #131**: chore: refresh Squad block and skill so unattended roles do not stop
- **Issue #132** (closed): Run a full Squad installer pass to v0.19.41 (missing /squad:wait alias, opencode adapter, stale install metadata)

### 2026-11-18

- **PR #127**: ci: run lint/test on merge_group; use canonical kicad-tools source
- **Issue #126** (closed): Qualify CI for merge groups and use the canonical KiCad Tools source

### 2026-11-17

- **PR #124**: fix: derive each null-point point_note from what resolved and what was checked
- **Issue #122** (closed): point_note still claims "no location was checked" for four null-point shapes a bbox was checked for
- **PR #121**: fix(show_findings): point_note names the bbox region for region-resolved findings
- **Issue #119** (closed): show_findings: point_note says a bbox-resolved finding was 'resolved from its references, pads and nets only'

### 2026-11-16

- **PR #117**: feat: adopt kicad-tools' versioned finding format in show_findings
- **Issue #111** (closed): Adopt kicad-tools' versioned Finding format in show_findings and retire the G1 scaffolding
- **PR #116**: docs: align REV-07 and MFG-03 with the resolved G2/G4 gap rows
- **PR #112**: docs: restate kipy confinement as a rule, guarded in test_doc_drift
- **PR #110**: refactor: use shared tools/common check_str in list_copper
- **PR #109**: docs: state that total_thickness_mm includes disabled stackup rows
- **Issue #114** (closed): spec/capabilities.md: REV-07 and MFG-03 still call G2/G4 open gaps, contradicting the file's own gap table
- **Issue #105** (closed): docs/ipc-client.md: "Only backend.py imports kipy" is no longer true
- **Issue #102** (closed): list_copper carries a third copy of _check_str that #90's consolidation did not reach
- **Issue #99** (closed): layers_and_stackup: total_thickness_mm counts disabled stackup rows
- **PR #106**: docs(list_copper): widen via_type doc set, fix live-test coverage claim, state netless-totals rule
- **Issue #94** (closed): list_copper: three small doc/coverage gaps found reviewing PR #93 (LAY-05)
- **PR #101**: chore: bump kicad-tools pin to 0.29 and mark G1/G2/G4 resolved upstream
- **Issue #89** (closed): Raise the kicad-tools pin to the current release and record gaps G1, G2, G4 as closed upstream
- **PR #108**: refactor: move parse_documents into tools/common and route position_board_mm through board_point_mm
- **Issue #97** (closed): Finish the tools/common consolidation: parse_documents import direction and the duplicated C-1 board-frame conversion
- **PR #103**: refactor: split board-outline geometry out of backend.py into backend_outline
- **Issue #100** (closed): Split board-outline geometry out of backend.py (1424 lines)

### 2026-11-15

- **Issue #88** (closed): Implement LAY-08 board_outline (closed polygons, extents, frame offset, origins)
- **Issue #87** (closed): Implement LAY-07 layers_and_stackup (enabled layers, names and physical stackup)
- **Issue #86** (closed): Implement LAY-05 list_copper (tracks, arcs and vias by net, layer or box)
- **Issue #90** (closed): Consolidate three duplicated board-acquisition and validation helpers into tools/common.py
- **PR #96**: refactor: write the SES-07 board-acquisition sequence once in tools/common
- **PR #95**: feat: add board_outline (LAY-08), chaining Edge.Cuts into closed polygons
- **PR #98**: feat: add layers_and_stackup MCP tool (LAY-07)
- **PR #93**: feat: add list_copper tool for tracks, arcs and vias (LAY-05)
- **PR #85**: docs: roadmap as of 2026-11-13

### 2026-11-12

- **PR #80**: Bump Repo Skills 0.25.10 -> 0.26.1
- **Issue #81** (closed): kicad-tools-main canary red: test_round_trip_footprints_through_kct_check (kct check locator)
- **PR #82**: fix(tests): skip locator-less findings in kct check round-trip test

### 2026-11-07

- **Issue #78** (closed): Implement LAY-06 list_zones (zones and rule areas: net, layers, priority, fill, keepouts)
- **PR #79**: feat: add list_zones tool for copper zones and rule areas
- **PR #77**: Bump Repo Skills 0.24.9 -> 0.25.10

### 2026-11-06

- **Issue #75** (closed): Implement LAY-03 footprint_pads (pads by ref or REF.PAD: net, position, layers, shape, size)
- **PR #76**: feat: add footprint_pads tool resolving pads by REF or REF.PAD

### 2026-11-05

- **Issue #68** (closed): Implement LAY-02 list_footprints (refdes, value, position, rotation, side, locked)
- **PR #72**: feat: add list_footprints tool (LAY-02)
- **Issue #69** (closed): Implement LAY-04 list_nets (name, net class, pad count; include_items on 10.0.1+)
- **PR #73**: feat: add list_nets tool for nets, net classes and pad counts
- **Issue #70** (closed): Implement SES-02 list_instances over the existing socket discovery
- **PR #71**: feat: add list_instances tool for SES-02 instance discovery

### 2026-11-04

- **PR #67**: Resync Loom 0.19.1227 → 0.19.1263 ahead of fleet admission

