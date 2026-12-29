"""REV-01 ``quick_check`` against a fake PCB editor.

The integration tests run the installed ``kct check`` on the selection fixture,
an edited copy and an empty board. A stub runner exercises specific report
shapes and failures. After every call the temporary directory must be gone.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.backend import BoardRef
from openkonnect.board_state import file_state
from openkonnect.kct import CommandResult, default_runner
from openkonnect.server import build_server
from openkonnect.tools import quick_check as Q
from openkonnect.tools.quick_check import quick_check

from .conftest import SELECTION_BOARD, EditorFake, make_session
from .file_sync_fakes import CODES, SyncFake, board_on_disk, connection_cases, sha

SAVED = Path(SELECTION_BOARD).read_text(encoding="utf-8")

#: ``SAVED`` with one unsaved track: net SIG across the VIN track at y = 57.
SHORTED = (
    SAVED.rstrip().removesuffix(")")
    + '\t(segment (start 114 55) (end 114 59) (width 0.25) (layer "F.Cu") (net 3) '
    '(uuid "6f1d1a3e-9000-4000-8000-000000000001"))\n)\n'
)

#: An empty two-layer board with a declared copper thickness for the fab checks.
EMPTY = """(kicad_pcb (version 20241229) (generator "openkonnect-fixture")
    (general (thickness 1.6))
    (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
    (setup (stackup
        (layer "F.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4"))
        (layer "B.Cu" (type "copper") (thickness 0.035))))
    (gr_rect (start 100 50) (end 130 70) (stroke (width 0.1) (type default))
        (fill no) (layer "Edge.Cuts") (uuid "6f1d1a3e-3000-4000-8000-000000000001"))
)
"""

#: The only backend calls a check may make: nothing saves, reverts or selects.
READ_CALLS = {"ping", "open_boards", "board_text", "kicad_version"}

META_NOT_RUN = {"erc", "lvs", "manifest"}


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """Temporary check directories land here, and none may be left behind."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    yield d
    assert [p for p in d.iterdir() if p.name.startswith("openkonnect-")] == []


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    return d, board_on_disk(d, SAVED)


def tree(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir() if p.is_file()}


def check(ref, editor: str = SAVED, mfr=None, only=None, **kw):
    return quick_check(make_session(SyncFake(ref, editor=editor)), mfr, only, **kw)


def never_runs(argv, timeout_s, cwd):
    raise AssertionError("kct ran")


def rules(result) -> set[str]:
    return {f["rule_id"] for f in result["findings"]}


def not_run(result) -> dict[str, dict]:
    return {e["check"]: e for e in result["not_run"]}


def check_and_verify_coverage(ref, *, only=None):
    """Compare the result with the coverage and meta-checks in the actual CLI report."""
    document = {}

    def record(argv, timeout_s, cwd):
        res = default_runner(argv, timeout_s, cwd)
        document.update(json.loads(res.stdout))
        return res

    r = check(ref, only=only, runner=record)
    assert r["ok"], r
    expected = {(name, row["state"]) for name, row in document["coverage"].items()}
    expected.update(
        (name, "not_run")
        for name, row in document["meta_checks"].items()
        if isinstance(row, dict) and row.get("status") == "NOT RUN"
    )
    reported = {(name, "checked") for name in r["checks_run"]}
    reported.update((row["check"], row["state"]) for row in r["not_run"])
    assert reported == expected
    return r


def meta_checks(**changes) -> dict:
    """``meta_checks`` with every sub-check passed, then ``changes``."""
    passed = {
        name: {"status": "PASSED", "detail": ""} for name in ("drc", "erc", "lvs", "manifest")
    }
    return {**passed, "overall": "PASSED", "schematic_missing": False, **changes}


def report(argv, **changes) -> dict:
    """A minimal readable ``kct check`` report for the snapshot named in ``argv``."""
    document = {
        "schema_version": 1,
        "pcb_sha256": file_state(argv[2])["sha256"],
        "manufacturer": "jlcpcb",
        "verdict": "incomplete",
        "summary": {"errors": 0, "warnings": 0},
        "coverage": {"clearance": {"state": "checked", "reason": None}},
        "meta_checks": meta_checks(),
        "findings": [],
    }
    document.update(changes)
    return document


def stub(returncode: int = 2, stdout: str | None = None, stderr: str = "", **changes):
    """A runner that ends as told; by default it prints :func:`report`."""

    def run(argv, timeout_s, cwd):
        out = json.dumps(report(argv, **changes)) if stdout is None else stdout
        return CommandResult(returncode, out, stderr)

    return run


def finding(rule: str, severity: str, waived: bool = False) -> dict:
    locators = dict.fromkeys(("refs", "pads", "nets", "point", "bbox", "layer"))
    row = {"schema_version": 1, "rule_id": rule, "severity": severity, "waived": waived}
    return {**row, **locators}


# -- findings from the live board ----------------------------------------------


def test_unsaved_edit_is_checked_and_the_saved_file_is_untouched(project):
    d, ref = project
    before = tree(d)
    fake = SyncFake(ref, editor=SHORTED)
    r = quick_check(make_session(fake))

    assert r["ok"], r
    assert r["signoff"] is False
    assert r["source"] == "snapshot"
    assert r["snapshot"]["id"] and r["snapshot"]["time"]
    assert r["snapshot"]["sha256"] == r["pcb_sha256"] == sha(SHORTED)
    assert r["verdict"] == "fail"
    assert any(rule.startswith("clearance") for rule in rules(r)), rules(r)
    saved = check(ref, SAVED)
    assert not any(rule.startswith("clearance") for rule in rules(saved)), rules(saved)
    assert r["counts"]["total"] == r["counts"]["returned"] == len(r["findings"])
    assert sum(r["counts"]["by_rule"].values()) == r["counts"]["total"]
    assert r["truncated"] is False
    assert r["meta"]["check_timeout_s"] == Q.CHECK_TIMEOUT_S
    assert set(fake.calls) <= READ_CALLS, fake.calls
    assert tree(d) == before


def test_checks_that_did_not_run_are_listed_with_their_reason(project):
    r = check_and_verify_coverage(project[1])
    missing = not_run(r)
    assert set(missing) >= META_NOT_RUN
    assert all(missing[n]["state"] == "not_run" and missing[n]["reason"] for n in META_NOT_RUN)
    assert missing["netclass_floor"] == {
        "check": "netclass_floor",
        "state": "skipped",
        "reason": "no_kicad_pro",
    }
    assert missing["courtyard_overlap"]["state"] == "unknown"
    assert "clearance" in r["checks_run"]


def test_meta_checks_ignore_metadata_without_a_status(project):
    meta = meta_checks(
        schematic={"path": None, "source": None},
        erc={"status": "NOT RUN", "detail": "no schematic discovered next to PCB"},
    )
    r = check(project[1], runner=stub(verdict="pass", meta_checks=meta))

    assert r["ok"], r
    assert r["checks_run"] == ["clearance"]
    assert r["not_run"] == [
        {"check": "erc", "state": "not_run", "reason": "no schematic discovered next to PCB"}
    ]
    assert r["verdict"] == "incomplete"


@pytest.mark.parametrize("only", [["clearance"], "clearance", ["Clearance", "clearance"]])
def test_checks_left_out_by_only_are_not_run(project, only):
    r = check_and_verify_coverage(project[1], only=only)
    assert r["only"] == r["checks_run"] == ["clearance"]
    assert r["findings"] == []
    assert r["verdict"] == "incomplete"
    missing = not_run(r)
    assert set(missing) >= META_NOT_RUN
    assert "--only" in missing["connectivity"]["reason"]


def test_clean_board_is_ok_with_an_empty_list(project):
    d, ref = project
    r = check(ref, EMPTY)
    assert r["ok"], r
    assert r["findings"] == []
    assert r["counts"]["total"] == 0
    assert "clearance" in r["checks_run"]
    assert set(not_run(r)) >= META_NOT_RUN
    assert r["verdict"] == "incomplete"


def test_project_files_reach_kct(project):
    d, ref = project
    (d / "demo.kicad_pro").write_text('{"meta": {"version": 3}}\n')
    r = check(ref)
    assert r["ok"], r
    assert r["project_files"]["copied"] == [str(d / "demo.kicad_pro")]
    assert r["project_files"]["missing"] == [str(d / "demo.kicad_dru")]
    assert not_run(r).get("netclass_floor", {}).get("reason") != "no_kicad_pro"


# -- the manufacturer profile ----------------------------------------------------


def test_without_mfr_the_default_used_is_named_and_sidecars_are_not_read(project, private_tempdir):
    d, ref = project
    sidecar = '{"mfr": "pcbway"}'
    # Beside the board, and in the shared temporary directory's output/, where
    # kct would look if the snapshot sat directly under it.
    (d / "fab_profile.json").write_text(sidecar)
    (private_tempdir / "output").mkdir()
    (private_tempdir / "output" / "fab_profile.json").write_text(sidecar)
    r = check(ref)
    assert r["ok"], r
    assert r["manufacturer"]["used"] == "jlcpcb"
    assert r["manufacturer"]["requested"] is None
    assert "fab_profile.json" in r["manufacturer"]["basis"]


def test_mfr_is_passed_to_kct(project):
    r = check(project[1], mfr="pcbway")
    assert r["ok"], r
    assert r["manufacturer"] == {
        "used": "pcbway",
        "requested": "pcbway",
        "basis": "the mfr argument",
    }


def test_unknown_check_name_is_an_error_naming_the_known_ones(project):
    r = check(project[1], only=["clearence"])
    assert not r["ok"] and "findings" not in r
    assert r["error"]["code"] == "invalid_argument"
    assert r["error"]["details"]["unknown"] == "clearence"
    assert "clearance" in r["error"]["details"]["allowed"]


@pytest.mark.parametrize("mfr", ["acme", "--refill-zones"])
def test_unknown_profile_is_an_error_naming_the_known_ones(project, mfr):
    d, ref = project
    before = tree(d)
    r = check(ref, mfr=mfr)
    assert not r["ok"] and "findings" not in r
    assert r["error"]["code"] == "invalid_argument", r
    assert "jlcpcb" in r["error"]["details"]["allowed"]
    assert tree(d) == before


@pytest.mark.parametrize(
    "arguments",
    [
        {"only": [1]},
        {"only": 3},
        {"only": ["clearance,edge"]},
        {"only": ["--refill-zones"]},
        {"only": [""]},
        {"only": ["physical_copper_gap"]},
        {"mfr": 5},
    ],
    ids=str,
)
def test_bad_arguments_are_refused_before_kicad(project, arguments):
    fake = SyncFake(project[1])
    r = quick_check(make_session(fake), runner=never_runs, **arguments)
    assert r["error"]["code"] == "invalid_argument", r
    assert r["signoff"] is False
    assert fake.calls == []


# -- runs that give no result -------------------------------------------------


def assert_no_result(r, code: str = "kicad_tools_failed"):
    assert not r["ok"], r
    assert r["error"]["code"] == code, r
    assert "findings" not in r and "counts" not in r and "verdict" not in r
    assert r["signoff"] is False
    assert r["snapshot"]["id"]


@pytest.mark.parametrize(
    "runner",
    [
        stub(1, "", "Error loading PCB: bad"),
        stub(-11, "", ""),
        stub(1),
        stub(0, ""),
        stub(2, ""),
        stub(2, "not json"),
        stub(2, "[]"),
        stub(2, "{}"),
        stub(2, schema_version=2),
        stub(2, pcb_sha256="0" * 64),
        stub(2, findings=None),
        stub(2, findings=["x"]),
        stub(2, findings=[{"rule_id": "no severity"}]),
        stub(2, summary={"errors": 1, "warnings": 0}),
        stub(2, verdict="great"),
        stub(2, manufacturer=None),
        stub(2, coverage={}),
        stub(2, coverage={"clearance": "checked"}),
        stub(2, meta_checks=None),
        stub(2, meta_checks=meta_checks(erc={"detail": "no schematic discovered"})),
        stub(2, meta_checks=meta_checks(erc={"status": "SKIPPED?"})),
        stub(2, meta_checks=meta_checks(erc="NOT RUN")),
        stub(2, meta_checks={"overall": "PASSED"}),
    ],
)
def test_a_crash_or_unreadable_output_is_an_error_not_an_empty_list(project, runner):
    assert_no_result(check(project[1], runner=runner))


@pytest.mark.parametrize("field", ["schema_version", "pads", "layer"])
def test_a_finding_show_findings_cannot_read_is_an_error(project, field):
    bad = finding("e", "error")
    del bad[field]
    # Last and least severe, so it would be truncated out of the listed rows.
    found = [finding("e", "error")] * Q.MAX_FINDINGS + [{**bad, "severity": "info"}]
    assert_no_result(check(project[1], runner=stub(findings=found)))


@pytest.mark.parametrize("mfr", ["null", '{"a": 1}', None])
def test_mfr_reaches_the_tool_as_sent_through_mcp(project, mfr):
    async def go():
        server = build_server(make_session(SyncFake(project[1])))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("quick_check", {"mfr": mfr, "only": ["clearance"]})

    result = anyio.run(go)
    r = result.structuredContent
    if mfr is None:
        assert not result.isError, r
        assert r["manufacturer"]["requested"] is None
    else:
        assert result.isError
        assert r["error"]["code"] == "invalid_argument", r
        assert "jlcpcb" in r["error"]["details"]["allowed"]


def test_timeout(project):
    r = check(project[1], runner=lambda *a: CommandResult(None, "", "", timed_out=True))
    assert_no_result(r, "timeout")
    assert r["error"]["details"]["timeout_s"] == Q.CHECK_TIMEOUT_S


def test_kct_that_cannot_start(project, tmp_path):
    r = check(project[1], kct=str(tmp_path / "no-such-kct"), runner=default_runner)
    assert_no_result(r)


def test_missing_kct(project, monkeypatch):
    monkeypatch.setattr(Q, "find_kct", lambda: None)
    assert_no_result(check(project[1], runner=never_runs))


def test_kct_is_bounded_and_runs_one_level_inside_the_temporary_directory(project, private_tempdir):
    seen = {}

    def run(argv, timeout_s, cwd):
        seen.update(argv=argv, timeout_s=timeout_s, cwd=Path(cwd))
        return stub()(argv, timeout_s, cwd)

    assert check(project[1], runner=run)["ok"]
    assert seen["timeout_s"] == Q.CHECK_TIMEOUT_S
    assert seen["cwd"].parent.parent == private_tempdir
    assert Path(seen["argv"][2]).parent == seen["cwd"]
    assert "--refill-zones" not in seen["argv"]


def test_snapshot_that_cannot_be_written(project, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "makedirs", refuse)
    r = check(project[1], runner=never_runs)
    assert r["error"]["code"] == "internal_error"
    assert "output_dir" not in r["error"]["message"]


def test_board_text_not_served(project):
    r = quick_check(make_session(SyncFake(project[1], text_supported=False)), runner=never_runs)
    assert r["error"]["code"] == "unsupported_on_this_kicad"
    assert r["signoff"] is False


@pytest.mark.parametrize("code", CODES)
def test_connection_errors(project, code):
    ref: BoardRef = project[1]
    _, config, script = next(c for c in connection_cases(ref) if c[0] == code)
    r = quick_check(make_session(SyncFake(ref, **script), **config), runner=never_runs)
    assert r["error"]["code"] == code
    assert r["signoff"] is False


# -- shape of the list ---------------------------------------------------------


def test_findings_are_bounded_worst_first_with_full_counts(project):
    found = (
        [finding("i", "info")] * 20
        + [finding("waived", "error", waived=True)] * 5
        + [finding("w", "warning")] * 100
        + [finding("e", "error")] * 30
    )
    r = check(project[1], runner=stub(findings=found))
    assert r["ok"], r
    assert r["truncated"] is True
    assert len(r["findings"]) == Q.MAX_FINDINGS == 100
    assert [f["rule_id"] for f in r["findings"]] == ["e"] * 30 + ["w"] * 70
    assert r["counts"] == {
        "total": 155,
        "returned": 100,
        "errors": 30,
        "warnings": 100,
        "infos": 20,
        "waived": 5,
        "by_rule": {"w": 100, "e": 30, "i": 20, "waived": 5},
    }


@pytest.mark.parametrize(
    ("coverage", "expected"),
    [
        ({"clearance": {"state": "checked"}}, "pass"),
        ({"clearance": {"state": "skipped", "reason": "x"}}, "incomplete"),
    ],
)
def test_a_pass_with_a_check_not_run_is_incomplete(project, coverage, expected):
    r = check(project[1], runner=stub(0, verdict="pass", coverage=coverage))
    assert r["ok"], r
    assert r["verdict"] == expected


# -- the two tools together ----------------------------------------------------


def test_result_passes_to_show_findings_unchanged(project):
    fake = EditorFake(text=SHORTED, open_boards=[[project[1]]])

    async def go():
        server = build_server(make_session(fake))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            checked = await client.call_tool("quick_check", {})
            shown = await client.call_tool("show_findings", {"findings": checked.structuredContent})
            return checked, shown

    checked, shown = anyio.run(go)
    assert not checked.isError, checked.structuredContent
    assert not shown.isError, shown.structuredContent
    result = shown.structuredContent
    assert result["totals"]["findings"] == len(checked.structuredContent["findings"]) > 0
    assert result["staleness"]["matches"] == "editor"
    assert result["selection_changed"] is True
    assert fake.set_calls
