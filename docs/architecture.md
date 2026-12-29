# Architecture: the boundary with kicad-tools

**Decision (issue #6, 2026-10-27).** openkonnect is built on
[kicad-tools](https://github.com/2AMLogic/kicad-tools). Each capability has one
implementation, in one repository. This page sets out where the line falls,
how a board is signed off, and what openkonnect has asked kicad-tools to add.

## The rule

**File-level capability comes from kicad-tools.** If something can be done
offline on a `.kicad_*` file, it belongs in kicad-tools and openkonnect calls
it. openkonnect does not keep a second copy.

| kicad-tools owns (file-level) | openkonnect owns (live-editor) |
|---|---|
| Parsing `.kicad_pcb`, `.kicad_sch` and project files | The IPC session with a running KiCad 10 ([ipc-client.md](ipc-client.md)) |
| Analysis: nets, net status, board metrics, mistake detection | File sync between the open editor and file-based tools (#4): dirty state, save before an external write, reload after it |
| Design checks: `kct check --mfr`, including DRC and LVS (netlist sync, copper LVS) | Selection and highlight (#5): what the user has selected, and pointing the user at findings |
| Routing: `kct route`, `kct route-auto` | Interactive edits in the open document, through IPC transactions, with undo |
| Placement: `kct placement`, `kct optimize-placement` | |
| Exports: `kct export` (Gerbers, drill, BOM, CPL), `kct export-formats`, `kct render` | |

The per-capability classification lives in
[`spec/capabilities.md`](../spec/capabilities.md). Every entry there carries a
**Class** (file-level or live-editor) and a **kicad-tools** field, and each
classification follows this rule.

When a live-editor feature needs file-level logic (for example, a check on
the board that is open), openkonnect gets the board to a file and runs
kicad-tools on it. There are two ways to do that:

- a snapshot of the live board;
- the handoff protocol from #4: save, let `kct` write, then reload.

openkonnect then moves the result back into the editor.

## Gaps go upstream

When openkonnect needs a file-level capability that kicad-tools lacks, the
gap is **filed on 2AMLogic/kicad-tools**. openkonnect does not implement it
here. Until the gap is closed, the capability that depends on it either waits
(deferred in the spec) or runs in a reduced form that says what it could not
do. It never runs a local reimplementation.

### Upstream requests

These come from the spec's
[Upstream gaps](../spec/capabilities.md#upstream-gaps-for-kicad-tools) table.

| ID | Gap | Needed by | Upstream |
|----|-----|-----------|----------|
| G1 | A stable, versioned finding format shared by the commands that emit findings | SES-09, SES-10 | [2AMLogic/kicad-tools#8015](https://github.com/2AMLogic/kicad-tools/issues/8015) (completed: `Finding` locators in net-status JSON and `measure_clearance`, shipped in 0.25) |
| G2 | A check limited to a region or a set of references (`kct check --only` limits *which* checks run, not *where*) | REV-07 | [2AMLogic/kicad-tools#8016](https://github.com/2AMLogic/kicad-tools/issues/8016) (completed: `kct check --bbox/--refs/--nets`, shipped in 0.25) |
| G3 | A semantic diff between two board files | SES-12 | [2AMLogic/kicad-tools#6417](https://github.com/2AMLogic/kicad-tools/issues/6417) (completed: `kct pcb diff OLD NEW`, shipped in 0.24) |
| G4 | Plot, 3D and alternative fabrication exports (PDF and SVG plots, STEP, IPC-2581, ODB++) | MFG-03 | [2AMLogic/kicad-tools#8017](https://github.com/2AMLogic/kicad-tools/issues/8017) (completed: `kct export-formats`, shipped in 0.25) |
| G6 | Measure the clearance between two given items (the `measure_clearance` MCP tool is gone in 0.39.0, and no `kct` command or library function replaces it) | REV-05, SES-09 | not yet filed |
| G7 | Read the design intent recorded for given items (the `get_design_intent` MCP tool is gone in 0.39.0) | REV-06 | not yet filed |
| — | A project-file reader for the board minimums: `get_rule_defaults` reads `board.design_settings.rules.defaults`, where nothing writes them. `design_rules` is not blocked; it reads `design_settings.rules` from the loaded project | LAY-09 | [2AMLogic/kicad-tools#11907](https://github.com/2AMLogic/kicad-tools/issues/11907) (open) |

The row without a `G` ID was found while building LAY-09 and is not in the
spec's gap table.

G3 was not filed again. kicad-tools already ships it as `kct pcb diff`, which
pairs items by reference, by normalised content and by uuid, and has JSON
output. SES-12 should be built on it. The spec marks G3 resolved upstream in
its gap table.

G1, G2 and G4 were filed on 2AMLogic/kicad-tools and closed as completed on
2026-10-27. All three first shipped in kicad-tools 0.25.0: `Finding` locators
in net-status JSON and `measure_clearance` (G1), `kct check --bbox`,
`--refs` and `--nets` (G2), and `kct export-formats` (G4). The spec marks
them resolved upstream in the same way, so SES-09 and SES-10, REV-07 and
MFG-03 can be built against the locked release. The exception is
`measure_clearance`: the pinned 0.39.0 has no MCP server, so that half of what
G1 delivered is gone (G6).

**The Freerouting runner is not a gap.** An earlier draft of the spec listed
one. That request was already filed upstream as
[2AMLogic/kicad-tools#7991](https://github.com/2AMLogic/kicad-tools/issues/7991)
and was closed as not planned on 2026-10-27. kct will not call an external
router; it improves its own router instead. If kct cannot fully route a board,
that is reported upstream as a router gap. RTE-09 (an external autorouter
round trip) is out of scope.

Add new requests to this table when they are filed.

## Sign-off is two-engine, on the saved file

openkonnect never reports a board as done on the strength of KiCad's
in-editor DRC alone. In-editor DRC is a quick check for use while editing.
Manufacturing sign-off needs **both** of these, run on the **saved file**:

1. `kct check --mfr` at 0 errors, and
2. `kicad-cli pcb drc --refill-zones` at 0 errors.

Both must run and both must pass. Following the spec's C-5 rule, a check that
could not run (for example, `kicad-cli` is missing, or the board could not be
saved) is reported as *not run*. A verdict that includes a not-run check is
*incomplete*, **never a pass**.

## IPC edits must leave a board kicad-tools accepts

Interactive edits made through IPC must leave the board in a state that the
kicad-tools checks accept. An edit that is fine in the editor but that kct
rejects, cannot parse or reports as a new violation counts as a broken edit.

This is verified on files, never on editor state:

- The board is saved (or snapshotted) and kicad-tools runs on that file. The
  in-editor view of the board is not evidence.
- Edit-scoped re-checks (REV-07) compare findings before and after an edit,
  but always report `signoff: false`. Only the two-engine run above on the
  saved file signs a board off.

## Version pin and the kicad-tools-main job

`pyproject.toml` pins `kicad-tools>=0.39,<0.40`, the minor series resolved in
`uv.lock` (0.39.0). The regular `lint` and `test` CI jobs run against that
locked release.

What openkonnect can call in that release (checked 2026-12-29, #264):

- The `kct` CLI and the `kicad_tools` Python library. There is **no MCP
  server**: no `kicad_tools.mcp` module and no MCP console entry point.
- Versioned findings (`schema_version` 1) from `kct check`, `kct drc`,
  `kct detect-mistakes` and `kct net-status` with `--format json`.
- A board origin that counts footprint-owned Edge.Cuts graphics. openkonnect's
  outline and `board` frame count them too (spec C-1).
- `kct route` with a 90 s default budget. A handoff runs it with `--timeout 0`
  ([handoff-protocol.md](handoff-protocol.md)).

The `kicad-tools-main` job in `.github/workflows/ci.yml` installs kicad-tools
from `git+https://github.com/2AMLogic/kicad-tools@main` over the locked
environment and runs `pytest -rs`. It runs on every push and pull request,
and also weekly on a schedule; it is skipped on `merge_group` events so an
advisory check never delays a merge-queue candidate. It is `continue-on-error` and is not a required
check, so it never blocks a merge.

If that job fails, do one of the following:

- if kicad-tools main broke an API or behaviour that openkonnect relies on,
  **file an issue on 2AMLogic/kicad-tools** with the failing test and the
  commit it ran against (the job log prints the git source and its version);
- if the change is intended, **adjust openkonnect and the pin** in
  `pyproject.toml` (then `uv lock`) when the new release ships.

## Merge-group CI and queue pilot checklist

`ci.yml` triggers on `merge_group` so merge-queue candidates run `lint` and
`test` under their existing names. The blocking checks to verify in a future
queue pilot are exactly:

- `lint`
- `test (3.10)`
- `test (3.12)`

Checker limitations: `test (3.10)` and `test (3.12)` are names generated by
expanding the `test` job over `matrix.python`. They are not literal job names
in the workflow file, so a static workflow checker cannot confirm them; they
only exist once a run has been produced. Changing the matrix values or the
job name renames the checks and silently orphans any required-check setting.
Verify the names against a real merge-group run, not the YAML alone.
`kicad-tools-main` is deliberately not run on `merge_group` and must not be
required.

Not done here: enforcing required checks on `main` and enabling a live merge
queue are separate rollout decisions. This change only makes CI able to run
on merge-group candidates.
