# openkonnect Roadmap

**Mission**: give any MCP-capable LLM agent a free, permissively licensed way to
drive a **running KiCad 10** editor. openkonnect is the live-editor layer;
anything that works offline on `.kicad_*` files belongs in
[kicad-tools](https://github.com/2AMLogic/kicad-tools). It is driving toward a
v1.0 in which every capability in [spec/capabilities.md](spec/capabilities.md)
is either implemented from its clean-room spec or deferred with a reason, and
each built tool has a recorded run against a real KiCad 10.

**Status as of 2026-12-21, `main` @ `14b7d3b`.** This file orders the work. The
evidence of record is [spec/capabilities.md](spec/capabilities.md) (what each
tool must do, and which entries are built), the README tool table, and the
tests under `tests/`. [WORK_PLAN.md](WORK_PLAN.md) is a generated snapshot of
the tracker, not direction. Phase and principle numbers are stable:
the spec cites them.

## Principles

1. **Clean room first.** Every capability goes through
   [CLEANROOM.md](CLEANROOM.md): a spec written in our own words, then an
   implementation by someone who has not seen the original source. That
   applies to Konnect and to GPL code, including KiCad's. Permissively
   licensed code (MIT, BSD, ISC, Apache-2.0) may be reused under
   CLEANROOM.md's attribution rules. A feature without a spec does not get
   built.
2. **Thin over kicad-tools.** Compute (parsing, checks, placement, routing,
   exports) lives in kicad-tools. openkonnect moves results into and out of
   the editor. When a feature here needs file-level logic, that logic goes
   upstream into kicad-tools first (#6).
3. **The editor is the source of truth.** Read state from the live session
   rather than the file on disk when they can differ. File-based tools (`kct`)
   may write a `.kicad_*` file that is open in the editor only through the
   handoff protocol (#4): check dirty state, save, let the tool write, then
   reload. If the editor has unsaved changes, refuse unless the caller
   explicitly allows a save or discard.
4. **IPC edits are undoable.** Mutations made through IPC go through
   transactions, so one agent action is one undo step in KiCad. A reload after
   an external write is not an undo step; undoing it means reverting the file.
5. **Fail fast and say why.** If KiCad isn't running, the document isn't open,
   or the IPC API can't do something, the tool returns a clear, structured
   error. It never hangs.
6. **Public APIs only.** KiCad 10's IPC API and its public docs, plus black-box
   runs of KiCad and `kicad-cli`. No `pcbnew` SWIG bindings, and no reading
   KiCad's GPL source to copy behaviour.

## Where it stands

Fifteen MCP tools are registered (`src/openkonnect/server.py`; README tool
table) and unit-tested on a fake IPC backend. CI runs lint, tests on Python
3.10 and 3.12, and a non-blocking `kicad-tools-main` job. The dependency pin is
`kicad-tools>=0.39,<0.40` (`pyproject.toml`; raised by #264).

- **Phase 0, Foundations: done.** Spec v0 (#1), bootstrap with `session_status`
  and `board_summary` (#2), file sync and the handoff protocol with
  `save_before_external_write`, `sync_from_disk`, `run_kct_handoff` (#4, PR #13;
  hardened in #59, #63, #65), IPC client decision `kipy` (#2,
  [docs/ipc-client.md](docs/ipc-client.md)), permissive-reuse rules (#7),
  kicad-tools boundary (#6, [docs/architecture.md](docs/architecture.md)). The
  live harness exists: `tests/live/`, the `live_kicad` marker, the `--live`
  opt-in (#40) and fixture boards in `tests/fixtures/`. It runs only by hand.
- **Phase 1, Live session and read-only inspection: mostly built.** Done:
  `list_instances` SES-02 (#70), `get_selection` SES-08 (#5, PR #16),
  `list_footprints` LAY-02 (#68), `footprint_pads` LAY-03 (#75), `list_nets`
  LAY-04 (#69), `list_copper` LAY-05 (#86), `list_zones` LAY-06 (#78),
  `layers_and_stackup` LAY-07 (#87), `board_outline` LAY-08 (#88, PR #95).
  Not built: `select_instance` SES-03, `snapshot_board` SES-11,
  `compare_with_disk` SES-12, `view_state` SES-16, `design_rules` LAY-09,
  `render_board` LAY-18.
- **Phase 4, Design review: two items built early.** `show_findings` SES-09
  (PR #16), which now reads kicad-tools' versioned finding format and refuses
  an unknown version (#111, PR #117; upstream gap G1), and the selection
  round-trip tests SES-10 (`tests/test_show_findings.py`).
- **Phases 2, 3, 5, 6: not started.** No tool edits the open board over IPC
  yet; the only writes are save, reload and the `kct` handoff.
- **Since the last revision (2026-11-15) the merged work is upkeep, not new
  capability:** `board_outline`, the pin raise and the G1 adoption landed by
  2026-11-16; everything after is refactors, performance and test hygiene on
  the existing tools (#97 to #221), plus the `kct route` re-derivation (#113,
  PR #135).
- **Live verification is behind the code.** The PRs for `list_instances` (#71),
  `list_footprints` (#72), `list_nets` (#73), `footprint_pads` (#76),
  `list_zones` (#79), `list_copper` (#93), `layers_and_stackup` (#98) and
  `board_outline` (#95) record no run against a real KiCad. Each has a test
  under `tests/live/` now, `list_zones` since #232
  (`tests/live/test_live_list_zones.py`, on `tests/fixtures/zones.kicad_pcb`),
  but a test is not a run: none of the eight has been run against a real KiCad
  10. These eight are a floor, not a total. PR #117 changed the input
  `show_findings` accepts and left the live re-run of the selection round trip
  (`tests/live/test_live_selection.py`) to the next operator session. The
  session, handoff and selection live tests have recorded runs on KiCad 10.0.7
  (PRs #39, #48), but those predate later changes to the same tools and have
  not been reconciled.
- **The README's status banner still reads "Phase 0 bootstrap".** The tool
  table beside it is current; the banner is not.

## Now

The tracker holds no dispatchable issue: the three open issues are the two
operator holds under Blocked and waiting and a generated digest (#83). The
items below are the remaining Phase 1 work and **none has an issue yet**. Each
is one PR built from an existing spec entry; per
[spec/README.md](spec/README.md), the implementer must not be that entry's
spec author.

| What | Done when | Blocked by |
|------|-----------|------------|
| `snapshot_board` (SES-11): the open board, unsaved changes included, as a temporary `.kicad_pcb` with project files beside it | Tool registered; fake-backend unit tests; a `tests/live/` test; README row; spec entry marked built; `tests/test_doc_drift.py` passes; the saved file's hash is unchanged after the call | nothing |
| `select_instance` (SES-03) | Same checklist; a different instance answering later fails with `instance_changed` | nothing |
| `design_rules` (LAY-09), file-level on KiCad 10 through kicad-tools | Tool registered with tests; the result carries the C-8 note that unsaved rule edits are not visible | nothing (the pin raise it waited on is done, #89) |

## Next

| What | Done when | Unblocked by |
|------|-----------|--------------|
| `compare_with_disk` (SES-12), built on `kct pcb diff` | Tool registered with tests; its temporary directory is gone after every call | `snapshot_board` |
| `render_board` (LAY-18), file-level through kicad-tools because KiCad 10's API cannot plot | Tool registered with tests; the image is rendered from a `snapshot_board` capture, so unsaved changes show, and is labelled with the snapshot ID | `snapshot_board` |
| `view_state` (SES-16, read half: active and visible layers) | Tool registered with tests; the viewport is not reported | nothing (`layers_and_stackup` is built, so both name layers the same way) |
| Tick the Phase 1 exit criteria | Every Phase 1 spec entry is marked built or deferred with a reason, and each has a recorded live run | the Now items, and the live runs under Blocked and waiting |

## Later

Direction only. Each phase keeps its original exit criterion.

- **Phase 2, Interactive layout edits** (SES-13, SES-17, LAY-10 to LAY-17,
  dry-run for every mutating tool). Exit: a multi-step change the user can
  undo with one Ctrl+Z per action. First answer: how do IPC edits avoid
  colliding with the user editing at the same time (the open question in
  SES-17)? `focus_view` (SES-14) and `highlight_net` (SES-15) stay deferred
  until KiCad documents an API for them.
- **Phase 3, Placement and routing in the editor** (PLC-01 to PLC-04, RTE-01
  to RTE-08). Exit: "place and route the selected block" works on a fixture
  board and one undo reverts it. First answer: does a push of kicad-tools
  results land as one transaction on a real KiCad 10?
- **Phase 4, Design review, remainder** (REV-01 to REV-08). Exit: find a
  violation, show it, fix it, confirm the fix. `recheck_touched` (REV-07)
  needs the region-limited check (G2) from the pinned kicad-tools. Sign-off
  stays two-engine on the saved file (#6).
- **Phase 5, Schematic** (SCH-01 to SCH-07). The spec settled the scoping
  question: KiCad 10's API serves the PCB editor only, so live schematic
  reading and editing wait for KiCad 11. First answer: is the file-level
  fallback through the #4 handoff worth shipping before then?
- **Phase 6, Manufacturing** (MFG-01 to MFG-05). Mostly delegation to
  kicad-tools and `kicad-cli` on the saved file. First answer: which of the
  G4 exports does the pinned kicad-tools release provide?
- **v1.0.** Every spec capability implemented or deferred with a reason;
  stable tool names and schemas with a deprecation policy; tested against a
  released KiCad 10.x on macOS, Linux and Windows; install docs for the
  common MCP clients; every implementation PR records its spec and a
  clean-room attestation; no board reported done without two-engine sign-off.

## Blocked and waiting

- **#74, live run of `list_nets` against KiCad 10**, is held (`loom:operator`)
  for a person at a machine with KiCad 10 and the API on. The same kind of run
  is owed for at least `list_instances`, `list_footprints`, `footprint_pads`,
  `list_zones`, `list_copper`, `layers_and_stackup` and `board_outline`, and
  for the `show_findings` round trip that PR #117 changed; none of those has
  its own issue. For `list_zones` the run is `tests/live/test_live_list_zones.py`
  with `tests/fixtures/zones.kicad_pcb` open (#232); it has not been made.
- **#113, the `kct route` claims re-derived against the locked kicad-tools
  0.29**, is merged (PR #135, which records the runs) and held open
  (`loom:operator`) on its live-verification criterion. Layer escalation under
  `--auto-layers` was not observed in those runs (#264 observed it once, on
  0.39.0: `docs/handoff-protocol.md`, "Layer escalation"). Closing it is the
  operator's call.
- **Live tests cannot run in CI.** KiCad 10's API talks only to a running GUI;
  headless use arrives in KiCad 11 (spec, "What KiCad 10's IPC API allows").
  Until then live evidence comes from hand runs with `--live`.
- **On KiCad 10 `dirty` is always `unknown`**, because the API has no
  modified-since-save query. The handoff treats unknown as dirty.

## Not planned

- Replacing KiCad, or reimplementing work KiCad or `kicad-cli` already does well.
- A second copy of file-level features that kicad-tools already ships.
- Support for KiCad 9 or earlier (contributions welcome later).
- Feature parity with any closed-source product. The target is a useful agent
  interface, not a clone.
- An external autorouter round trip (RTE-09) and GUI automation: both are out
  of scope in the spec's "Considered and not specified".

## Open direction questions

1. At least the eight tools listed under Where it stands have no recorded run against a real KiCad 10 (the count is a floor; PR #117 also left a live re-run owed), and #74 has waited on one since 2026-11-05. Must those live runs be recorded before Phase 2 (edits over IPC) starts, or may Phase 2 be specified and built on fake-backend evidence while the runs stay owed?
2. No capability issue has been filed since 2026-11-16 and the tracker has nothing dispatchable. Should the remaining Phase 1 tools in Now and Next be filed and built now, or is new capability on hold until the live runs are in?
3. Phase 2 opens with a question the spec leaves open in SES-17: how do IPC edits avoid colliding with the user editing at the same time? Who decides that, and does it need a spec revision before any Phase 2 issue is filed?
4. Phase 5: live schematic access waits for KiCad 11. Is a file-level schematic fallback through the handoff protocol worth shipping on KiCad 10, or does Phase 5 wait?
5. Should the README's "Status: Phase 0 bootstrap" banner be replaced with the phase status given here, and if so what is the one-line public status?

## What changed in this revision (2026-12-21)

`board_outline`, the kicad-tools pin raise and the G1 adoption moved to done
(unblocking `design_rules`); `render_board` (LAY-18), which earlier revisions
left out, joined the remaining Phase 1 work; the live runs owed are counted as
a floor, not a total; #113 joined the operator holds; the stale note about
`WORK_PLAN.md` was dropped; the open direction questions are new.
