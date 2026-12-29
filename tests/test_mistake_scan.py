"""REV-04 ``mistake_scan`` against a fake PCB editor.

The integration tests run the installed ``kct detect-mistakes`` on the selection
fixture and edited copies of it. A stub runner exercises specific report shapes
and failures. After every call the temporary directory must be gone.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.kct import CommandResult, default_runner
from openkonnect.server import build_server
from openkonnect.tools import mistake_scan as M
from openkonnect.tools.mistake_scan import mistake_scan

from .conftest import SELECTION_BOARD, EditorFake, make_session
from .file_sync_fakes import CODES, SyncFake, board_on_disk, connection_cases, sha

#: The fixture's VIN track is three 0.25 mm segments, which kct reports as too narrow.
NARROW = Path(SELECTION_BOARD).read_text(encoding="utf-8")
WIDE = NARROW.replace("(width 0.25)", "(width 0.5)")

POWER_RULE = "mistake.power_trace_width"

#: The only backend calls a scan may make: nothing saves, reverts or selects.
READ_CALLS = {"ping", "open_boards", "board_text", "kicad_version"}


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """Temporary scan directories land here, and none may be left behind."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    yield d
    assert list(d.iterdir()) == []


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    return d, board_on_disk(d, NARROW)


def tree(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir() if p.is_file()}


def scan(ref, categories=None, editor: str = NARROW, **kw):
    return mistake_scan(make_session(SyncFake(ref, editor=editor)), categories, **kw)


def never_runs(argv, timeout_s, cwd):
    raise AssertionError("kct ran")


def rules(result) -> list[str]:
    return [f["rule_id"] for f in result["findings"]]


def not_checked(result) -> dict[str, str]:
    return {e["category"]: e["reason"] for e in result["categories_not_checked"]}


# -- a stub kct ---------------------------------------------------------------


LISTING = """Available Mistake Categories:

power_trace
  Power trace width problems
  Checks: 1
    - PowerTraceWidthCheck

emi_shielding
  EMI and shielding concerns
  Checks: 0

Total categories: 2
Total checks: 1
"""


def entry(status: str = "ran", reason: str | None = None, category: str = "power_trace"):
    return {"check_name": "C", "category": category, "status": status, "reason": reason}


def finding(rule: str = POWER_RULE, severity: str = "warning", waived: bool = False) -> dict:
    locators = dict.fromkeys(("refs", "pads", "nets", "point", "bbox", "layer"))
    row = {"schema_version": 1, "rule_id": rule, "severity": severity, "waived": waived}
    return {**row, "message": "m", **locators}


def report(found=(), **changes) -> dict:
    """A minimal readable report of a ``power_trace`` run."""
    counts = dict.fromkeys(("errors", "warnings", "info", "waived"), 0)
    for f in found:
        key = {"error": "errors", "warning": "warnings"}.get(f["severity"], "info")
        counts["waived" if f["waived"] else key] += 1
    document = {
        "schema_version": 1,
        "summary": counts,
        "findings": list(found),
        "coverage": [entry()],
        "coverage_complete": True,
    }
    document.update(changes)
    return document


def stub(returncode: int = 0, stdout: str | None = None, stderr: str = "", listing=None, **kw):
    """Lists :data:`LISTING`; a ``power_trace`` run then ends as told."""

    def run(argv, timeout_s, cwd):
        if "--list-categories" in argv:
            return listing or CommandResult(0, LISTING, "")
        if "--category=emi_shielding" in argv:
            return CommandResult(0, json.dumps(report(coverage=[])), "")
        out = json.dumps(report(**kw)) if stdout is None else stdout
        return CommandResult(returncode, out, stderr)

    return run


def without(field: str) -> str:
    document = report()
    del document[field]
    return json.dumps(document)


# -- the locked kct, on the live board ----------------------------------------


@pytest.mark.parametrize(
    ("disk", "editor", "expected"),
    [(WIDE, NARROW, [POWER_RULE]), (NARROW, WIDE, [])],
    ids=["unsaved-narrowing", "unsaved-widening"],
)
def test_unsaved_content_is_scanned_and_the_saved_files_are_untouched(
    project, disk, editor, expected
):
    d, ref = project
    Path(ref.path).write_text(disk)
    (d / "demo.kicad_pro").write_text('{"meta": {"version": 3}}\n')
    before = tree(d)
    fake = SyncFake(ref, editor=editor)

    r = mistake_scan(make_session(fake))

    assert r["ok"], r
    assert rules(r) == expected
    assert r["source"] == "snapshot"
    assert r["signoff"] is False
    assert r["snapshot"]["id"] and r["snapshot"]["time"]
    assert r["snapshot"]["sha256"] == r["pcb_sha256"] == sha(editor)
    assert r["project_files"]["copied"] == [str(d / "demo.kicad_pro")]
    assert set(fake.calls) <= READ_CALLS, fake.calls
    assert fake.editor == editor
    assert tree(d) == before


def test_without_categories_every_category_is_scanned(project):
    document = {}

    def record(argv, timeout_s, cwd):
        res = default_runner(argv, timeout_s, cwd)
        if "--list-categories" not in argv:
            assert not any(a.startswith("--category") for a in argv)
            document.update(json.loads(res.stdout))
        return res

    r = scan(project[1], runner=record)

    assert r["ok"], r
    assert r["scope"]["requested"] is None
    assert len(r["scope"]["categories"]) == 12
    assert r["coverage"] == document["coverage"]
    assert r["findings"] == document["findings"]
    assert "0.25mm wide" in r["findings"][0]["message"]
    assert r["findings"][0]["nets"] == ["VIN"] and r["findings"][0]["point"]
    # No schematic and no part numbers: incomplete, and the finding is kept beside it.
    assert r["coverage_complete"] is False
    missing = not_checked(r)
    assert set(missing) == {"bypass_capacitor", "emi_shielding", "grounding", "bom_health"}
    assert all(e["reason"] for e in r["coverage"] if e["status"] == "incomplete"), r["coverage"]


@pytest.mark.parametrize(
    "categories",
    [["power_trace", "connectivity"], ["connectivity", "power_trace", "Power_Trace "]],
)
def test_categories_restrict_the_scan_in_any_order(project, categories):
    r = scan(project[1], categories)

    assert r["ok"], r
    assert r["scope"]["categories"] == ["power_trace", "connectivity"]
    assert {e["category"] for e in r["coverage"]} == {"power_trace", "connectivity"}
    assert len(r["coverage"]) == 3
    assert rules(r) == [POWER_RULE]
    assert r["findings"][0]["nets"] == ["VIN"]
    assert r["categories_not_checked"] == []
    assert r["coverage_complete"] is True


def test_a_category_with_no_check_does_not_look_clean(project):
    r = scan(project[1], ["emi_shielding"])

    assert r["ok"], r
    assert r["findings"] == [] and r["coverage"] == []
    assert r["coverage_complete"] is False
    assert "no check" in not_checked(r)["emi_shielding"]
    assert "does not mean" in r["coverage_note"]


def test_a_category_whose_only_check_is_incomplete_was_not_checked(project):
    r = scan(project[1], "bypass_capacitor")

    assert r["ok"], r
    assert r["findings"] == []
    assert [e["status"] for e in r["coverage"]] == ["incomplete"]
    assert "schematic" in r["coverage"][0]["reason"]
    assert list(not_checked(r)) == ["bypass_capacitor"]
    assert r["coverage_complete"] is False


def test_an_unknown_category_is_refused_with_the_accepted_names_before_scanning(project):
    argvs = []

    def record(argv, timeout_s, cwd):
        argvs.append(argv[2:])
        return default_runner(argv, timeout_s, cwd)

    fake = SyncFake(project[1])
    r = mistake_scan(make_session(fake), ["power_trace", "emc"], runner=record)

    assert r["error"]["code"] == "invalid_argument", r
    assert r["error"]["details"]["unknown"] == ["emc"]
    assert {"power_trace", "emi_shielding"} <= set(r["error"]["details"]["allowed"])
    assert len(r["error"]["details"]["allowed"]) == 12
    assert argvs == [["--list-categories"]]
    assert fake.calls == []


@pytest.mark.parametrize("categories", [[1], 3, [""], {"a": 1}], ids=str)
def test_bad_arguments_are_refused_before_kct_and_kicad(project, categories):
    fake = SyncFake(project[1])
    r = mistake_scan(make_session(fake), categories, runner=never_runs)
    assert r["error"]["code"] == "invalid_argument", r
    assert r["signoff"] is False
    assert fake.calls == []


def test_result_passes_to_show_findings_unchanged(project):
    # An unsaved edit, so show_findings matches the hash against the editor.
    edited = NARROW.replace("(width 0.25)", "(width 0.2)")
    fake = EditorFake(text=edited, open_boards=[[project[1]]])

    async def go():
        server = build_server(make_session(fake))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            scanned = await client.call_tool("mistake_scan", {})
            shown = await client.call_tool("show_findings", {"findings": scanned.structuredContent})
            return scanned, shown

    scanned, shown = anyio.run(go)
    assert not scanned.isError, scanned.structuredContent
    assert not shown.isError, shown.structuredContent
    result = shown.structuredContent
    assert result["totals"] == {**result["totals"], "findings": 1, "resolved": 1}
    assert result["staleness"]["matches"] == "editor"
    assert result["selection_changed"] is True
    # The VIN track, segment by segment.
    assert set(fake.selected) >= {"trk-1", "trk-2", "trk-3"}


# -- runs that give no result -------------------------------------------------


def assert_no_result(r, code: str = "kicad_tools_failed"):
    assert not r["ok"], r
    assert r["error"]["code"] == code, r
    assert not {"findings", "counts", "coverage", "coverage_complete"} & set(r)
    assert r["signoff"] is False


@pytest.mark.parametrize(
    "runner",
    [
        stub(1, "", "Error loading PCB: bad"),
        stub(2, "", "usage: kct"),
        stub(2),
        stub(-11, ""),
        stub(1),
        stub(0, ""),
        stub(0, "not json"),
        stub(0, "[]"),
        stub(0, "{}"),
        *[
            stub(0, without(field))
            for field in (
                "schema_version",
                "summary",
                "findings",
                "coverage",
                "coverage_complete",
            )
        ],
        stub(schema_version=2),
        stub(findings=None),
        stub(findings=["x"]),
        stub(findings=[{**finding(), "message": None}]),
        stub(summary={"errors": 0, "warnings": 1, "info": 0, "waived": 0}),
        stub(summary={"errors": 0}),
        stub(coverage=[]),
        stub(coverage=[{"category": "power_trace", "status": "ran"}]),
        stub(coverage=[entry("skipped")]),
        stub(coverage=[entry(category="grounding")]),
        stub(coverage_complete="yes"),
        stub(listing=CommandResult(1, "", "boom")),
        stub(listing=CommandResult(0, "", "")),
        stub(listing=CommandResult(0, LISTING.replace("categories: 2", "categories: 3"), "")),
    ],
)
def test_a_failure_or_unreadable_output_is_an_error_not_an_empty_list(project, runner):
    assert_no_result(scan(project[1], ["power_trace"], runner=runner))


def test_one_failed_category_run_fails_the_call(project):
    r = scan(project[1], ["power_trace", "emi_shielding"], runner=stub(0, "not json"))
    assert_no_result(r)


def test_error_findings_exit_1_and_are_a_result(project):
    found = [finding(severity="error")]
    r = scan(project[1], ["power_trace"], runner=stub(1, found=found))
    assert r["ok"], r
    assert r["findings"] == found
    assert r["counts"]["errors"] == 1


def test_upstream_incomplete_is_never_overridden(project):
    r = scan(project[1], ["power_trace"], runner=stub(coverage_complete=False))
    assert r["ok"], r
    assert r["coverage_complete"] is False


def test_findings_are_bounded_with_full_counts(project):
    found = [finding()] * M.MAX_FINDINGS + [finding("e", "error")]
    r = scan(project[1], ["power_trace"], runner=stub(1, found=found))
    assert r["ok"], r
    assert r["truncated"] is True
    assert len(r["findings"]) == M.MAX_FINDINGS
    assert r["findings"][0]["rule_id"] == "e"
    assert r["counts"]["total"] == M.MAX_FINDINGS + 1


def test_timeout(project):
    def run(argv, timeout_s, cwd):
        if "--list-categories" in argv:
            return stub()(argv, timeout_s, cwd)
        return CommandResult(None, "", "", timed_out=True)

    r = scan(project[1], runner=run)
    assert_no_result(r, "timeout")
    assert r["error"]["details"]["timeout_s"] == M.SCAN_TIMEOUT_S


def test_all_runs_share_one_time_bound(project, monkeypatch):
    clock = iter(range(0, 100_000, 50))
    monkeypatch.setattr(M.time, "monotonic", lambda: next(clock))
    budgets = []

    def run(argv, timeout_s, cwd):
        budgets.append(timeout_s)
        return stub()(argv, timeout_s, cwd)

    # Each run takes 50 s of the fake clock, so the third finds 20 s left and a
    # fourth would find none.
    r = scan(project[1], ["power_trace", "emi_shielding"], runner=run)
    assert r["ok"], r
    assert budgets == [M.SCAN_TIMEOUT_S, M.SCAN_TIMEOUT_S - 50, M.SCAN_TIMEOUT_S - 100]
    monkeypatch.setattr(M, "SCAN_TIMEOUT_S", 100.0)
    assert_no_result(scan(project[1], ["power_trace", "emi_shielding"], runner=run), "timeout")


def test_kct_that_cannot_start(project, tmp_path):
    r = scan(project[1], kct=str(tmp_path / "no-such-kct"), runner=default_runner)
    assert_no_result(r)


def test_missing_kct(project, monkeypatch):
    monkeypatch.setattr(M, "find_kct", lambda: None)
    assert_no_result(scan(project[1], runner=never_runs))


def test_kct_runs_one_level_inside_the_temporary_directory(project, private_tempdir):
    seen = {}

    def run(argv, timeout_s, cwd):
        if "--list-categories" not in argv:
            seen.update(board=Path(argv[2]), cwd=Path(cwd))
        return stub()(argv, timeout_s, cwd)

    assert scan(project[1], ["power_trace"], runner=run)["ok"]
    assert seen["cwd"].parent == private_tempdir
    assert seen["board"].parent == seen["cwd"] / "board"


@pytest.mark.parametrize("code", CODES)
def test_connection_errors(project, code):
    ref = project[1]
    _, config, script = next(c for c in connection_cases(ref) if c[0] == code)
    r = mistake_scan(make_session(SyncFake(ref, **script), **config), runner=stub())
    assert_no_result(r, code)
