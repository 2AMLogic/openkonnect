# Work Log

Chronological record of merged pull requests and closed issues, newest first.
Maintained by the Loom Guide role; entries are appended automatically.

## Entries

### 2026-12-26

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

### 2026-10-30

- **Issue #65** (closed): Small follow-ups from the PR #64 review: --resume test value, .kicad_prl in the _Nlayer doc row, --o on route
- **PR #66**: Refuse --o in run_kct_handoff; --resume test value; handoff doc fixes (#65)
- **Issue #63** (closed): run_kct_handoff: kct route without -o writes <stem>_routed.kicad_pcb, not the open board
- **PR #64**: Require -o {board} for kct route and route-auto in run_kct_handoff
- **Issue #59** (closed): run_kct_handoff accepts flags that write the output elsewhere (kct route --auto-layers reports success, board unrouted)
- **PR #62**: Refuse kct flags that write somewhere other than the open board
- **Issue #60** (closed): Small tidy-ups: gitignore snippet for conditional kct files, a long doc line, GIT_*_PATHSPECS in the hygiene test
- **PR #61**: Tidy the kct gitignore snippet, long doc lines and hygiene-test git env

### 2026-10-29

- **Issue #54** (closed): Document the files kct route writes beside the board during a handoff
- **PR #58**: Document the files kct leaves beside the board
- **Issue #52** (closed): Test robustness: check-ignore -v parsing with ':' in a path; live opt-in test copies hooks via inspect.getsource
- **PR #57**: Parse check-ignore -z output; move --live hooks to tests/live_opt_in.py
- **Issue #50** (closed): Canonical match follow-ups: unknown (not false) on a post-save file change; process for trusting another KiCad version
- **PR #56**: Report editor_matches_file "unknown" when the save-path comparison is skipped; checklist for trusting a KiCad version (#50)
- **Issue #53** (closed): Doc tidy-ups from the PR #44 and PR #51 reviews
- **PR #55**: Doc tidy-ups from the PR #44 and #51 reviews
- **Issue #37** (closed): Editor text never byte-matches a KiCad 10.0.7 save: decide how to compare (from #23)
- **PR #48**: Compare editor text and file token by token on KiCad 10.0.7 (#37)
- **Issue #49** (closed): Hygiene test: cover fp_edge.kicad_pcb; board-level wording in show_findings and ipc-client docs
- **PR #51**: Cover fp_edge fixture in hygiene test, say "board-level" in no_board_outline

### 2026-10-28

- **Issue #41** (closed): Board outline: footprint-owned Edge.Cuts graphics, and fix _edge_outline docstring reason
- **PR #47**: Exclude footprint Edge.Cuts graphics from the board outline, matching kct (#41)
- **Issue #43** (closed): Spec: document the unsaved-board state (path null, path_basis unsaved, no_document saved:false) in SES-01 and C-3
- **PR #44**: Spec: document the never-saved board in SES-01, C-3 and the handoff recovery table
- **Issue #42** (closed): test_fixture_hygiene: assert ignore matches come from the repo .gitignore, not global excludes
- **PR #45**: Count only tracked .gitignore rules in the fixture ignore tests (#42)
- **Issue #40** (closed): Deselect live_kicad tests by default so a bare pytest never drives an open KiCad
- **PR #46**: Skip live_kicad tests unless pytest is given --live
- **Issue #34** (closed): session_status can report a directory as the board path just after KiCad starts
- **PR #39**: Treat a board with no board_filename as not ready, not a directory path
- **Issue #23** (closed): Record whether SaveDocumentToString is byte-identical to a KiCad 10 save
- **PR #38**: Record that SaveDocumentToString does not byte-match a KiCad 10.0.7 save (#23)
- **Issue #32** (closed): Board outline origin includes Edge.Cuts line width, offsetting board-frame points
- **PR #36**: Board outline from Edge.Cuts geometry, not stroked boxes (#32)
- **Issue #33** (closed): Ignore KiCad lock/project files in tests/fixtures and clean up the handoff test's kct output
- **PR #35**: Ignore KiCad lock/project files in tests/fixtures and clean up kct route output
- **Issue #28** (closed): SES-12: record that compare_with_disk must snapshot the editor to a file before kct pcb diff
- **PR #29**: spec: SES-12 snapshots the editor to a temp file before kct pcb diff
- **Issue #26** (closed): test_doc_drift: check README spec IDs and tolerate padded table cells
- **PR #31**: test_doc_drift: check README spec IDs and tolerate padded table cells
- **Issue #27** (closed): handoff-protocol: document save-then-undo before the external write
- **PR #30**: Document save-then-undo before the external write in the handoff window
- **Issue #19** (closed): spec: mark gap G3 resolved upstream (kct pcb diff, kicad-tools 0.24.0)
- **PR #25**: spec: mark gap G3 resolved upstream (kct pcb diff, kicad-tools 0.24.0)
- **Issue #14** (closed): Spec/README follow-ups from #4: C-3 save_failed/reload_failed codes, README tool table
- **PR #24**: Sync spec C-3 and the README tool table with the server (#14)
- **Issue #15** (closed): Session sync: stale editor_hash can report dirty=false and let sync_from_disk discard unsaved edits
- **PR #22**: Never prove a board clean from a caller-supplied editor hash alone (#15)

### 2026-10-27

- **Issue #17** (closed): ROADMAP.md: update the #7 references to the broadened permissive-reuse policy
- **PR #21**: ROADMAP: broadened permissive-reuse policy (#7) and merged Phase 0 ticks
- **Issue #18** (closed): CLEANROOM.md: require license text (and Apache NOTICE) to travel with reused code
- **PR #20**: CLEANROOM.md, NOTICE: require license text and Apache NOTICE to travel with reused code
- **Issue #5** (closed): Selection in, findings out: bridge the live editor's selection to kct, and kct JSON findings back to the editor
- **PR #16**: Selection in, findings out: get_selection and show_findings (#5)
- **Issue #4** (closed): Live-editor session and file sync, so kicad-tools' file-based writes are safe next to an open KiCad
- **PR #13**: Live-editor session and file sync: save, reload, kct handoff (#4)
- **Issue #6** (closed): Dependency boundary with kicad-tools: file-level work stays upstream, gaps get filed there
- **PR #12**: Dependency boundary with kicad-tools (#6)
- **Issue #2** (closed): Bootstrap: Python package, MCP server skeleton, KiCad 10 IPC session
- **PR #11**: Bootstrap: Python package, MCP server skeleton, KiCad 10 IPC session
- **Issue #7** (closed): CLEANROOM.md: allow MIT KiCAD-MCP-Server code with attribution?
- **PR #9**: CLEANROOM.md: allow MIT KiCAD-MCP-Server code with attribution
- **Issue #1** (closed): Capability spec v0 (spec-author role): what the tool surface must do
- **PR #10**: Capability spec v0 (spec-author role)
- **PR #8**: Add ROADMAP.md
- **PR #3**: Install agent tooling: Loom, Repo Skills, Squad

