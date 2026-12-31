"""MFG-04 ``fab_cost_estimate`` against a fake PCB editor.

The integration tests run the installed ``kct estimate cost``, offline, on the
selection fixture and an edited copy. A stub runner exercises the two pricing
settings, specific report shapes and failures. After every call the temporary
directory must be gone.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.kct import CommandResult, default_runner, find_kct
from openkonnect.server import build_server
from openkonnect.tools import fab_cost_estimate as C
from openkonnect.tools import session_status as S
from openkonnect.tools.fab_cost_estimate import fab_cost_estimate

from .conftest import SELECTION_BOARD, make_session
from .file_sync_fakes import CODES, SyncFake, board_on_disk, connection_cases, sha

SAVED = Path(SELECTION_BOARD).read_text(encoding="utf-8")

#: ``SAVED`` with one unsaved footprint, a connector.
EDITED = (
    SAVED.rstrip().removesuffix(")") + '\t(footprint "openkonnect:J_Fixture" (layer "F.Cu")\n'
    '\t\t(uuid "6f1d1a3e-9000-4000-8000-000000000101") (at 130 60)\n'
    '\t\t(property "Reference" "J9" (at 0 -1.5 0) (layer "F.SilkS"))\n'
    '\t\t(property "Value" "CONN" (at 0 1.5 0) (layer "F.Fab")))\n)\n'
)

#: The only backend calls an estimate may make: nothing saves, reverts or selects.
READ_CALLS = {"ping", "open_boards", "board_text", "kicad_version"}

#: The fields of ``kct``'s report the result carries under the same name.
REPORT_PARTS = ("pcb", "components", "assembly", "cost_drivers", "optimization_suggestions")


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """Temporary estimate directories land here, and none may be left behind."""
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


def estimate(ref, arguments=None, editor: str = SAVED, **kw):
    return fab_cost_estimate(make_session(SyncFake(ref, editor=editor)), arguments, **kw)


def direct(board: str, cwd, quantity: int = 7, mfr: str = "pcbway") -> dict:
    """What ``kct estimate cost`` itself reports for ``board``, offline."""
    argv = [find_kct(), "estimate", "cost", board, "--format", "json", "--no-lcsc"]
    res = default_runner([*argv, "--quantity", str(quantity), "--mfr", mfr], 60, str(cwd))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def never_runs(argv, timeout_s, cwd):
    raise AssertionError("kct ran")


def report(argv, **changes) -> dict:
    """A minimal complete ``kct estimate cost`` report for the request in ``argv``."""
    flags = dict(a.split("=", 1) for a in argv if a.startswith("--") and "=" in a)
    section = {"cost_per_unit": 1.0, "total_cost": 10.0, "breakdown": {}, "specs": {}}
    item = {
        "reference": "R1",
        "quantity": 1,
        "unit_cost": 0.005,
        "extended_cost": 0.005,
        "pricing_source": "estimated",
        "lookup_unavailable": False,
    }
    document = {
        "manufacturer": flags["--mfr"],
        "quantity": int(flags["--quantity"]),
        "currency": "USD",
        "summary": dict.fromkeys(C._COSTS, 1.0),
        "pcb": section,
        "components": {
            "cost_per_unit": 1.0,
            "total_parts": 1,
            "unique_parts": 1,
            "breakdown": {},
            "items": [item],
        },
        "assembly": section,
        "cost_drivers": [],
        "optimization_suggestions": [],
    }
    document.update(changes)
    return document


def stub(returncode: int = 0, stdout: str | None = None, stderr: str = "", **changes):
    """A runner that ends as told; by default it prints :func:`report`."""

    def run(argv, timeout_s, cwd):
        out = json.dumps(report(argv, **changes)) if stdout is None else stdout
        return CommandResult(returncode, out, stderr)

    return run


def recording(seen: dict, **changes):
    def run(argv, timeout_s, cwd):
        seen.update(argv=argv, timeout_s=timeout_s, cwd=Path(cwd))
        return stub(**changes)(argv, timeout_s, cwd)

    return run


def call_mcp(fake, arguments: dict):
    async def go():
        server = build_server(make_session(fake))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("fab_cost_estimate", arguments)

    return anyio.run(go)


# -- the delegated estimate ------------------------------------------------------


def test_offline_fixture_estimate_matches_kct(project, tmp_path):
    d, ref = project
    before = tree(d)
    expected = direct(SELECTION_BOARD, tmp_path)
    fake = SyncFake(ref)
    r = fab_cost_estimate(make_session(fake), {"quantity": 7, "mfr": "pcbway"})

    assert r["ok"], r
    assert r["totals"] == expected["summary"]
    assert r["totals"]["total_for_quantity"] == 13.15
    assert {k: r[k] for k in REPORT_PARTS} == {k: expected[k] for k in REPORT_PARTS}
    assert (r["quantity"], r["currency"]) == (7, "USD")
    assert r["manufacturer"] == {"used": "pcbway", "own_pricing_table": False}
    assert r["quote"] is False and "not a quote" in r["estimate_note"]
    assert r["pricing"]["online_pricing"] is False
    assert r["pricing"]["sources"] == {"estimated": 2}
    assert r["pricing"]["lookup_unavailable"] == []
    assert r["meta"]["estimate_timeout_s"] == C.ESTIMATE_TIMEOUT_S
    assert set(fake.calls) <= READ_CALLS, fake.calls
    assert tree(d) == before


def test_project_files_report_sources_only(project):
    d, ref = project
    (d / "demo.kicad_pro").write_text('{"meta": {"version": 3}}\n')
    r = estimate(ref, runner=stub())

    assert r["ok"], r
    assert r["project_files"] == {
        "copied": [str(d / "demo.kicad_pro")],
        "missing": [str(d / "demo.kicad_dru")],
    }


def test_unsaved_edit_is_estimated_and_the_saved_file_is_untouched(project, tmp_path):
    d, ref = project
    before = tree(d)
    edited = tmp_path / "edited.kicad_pcb"
    edited.write_text(EDITED, encoding="utf-8")
    expected = direct(str(edited), tmp_path)
    r = estimate(ref, {"quantity": 7, "mfr": "pcbway"}, editor=EDITED)

    assert r["ok"], r
    assert r["source"] == "snapshot"
    assert r["snapshot"]["id"] and r["snapshot"]["time"]
    assert r["snapshot"]["sha256"] == sha(EDITED) != sha(SAVED)
    assert r["board"]["path"] == ref.path
    assert r["totals"] == expected["summary"]
    assert r["components"] == expected["components"]
    assert r["components"]["total_parts"] == 4
    assert r["totals"] != direct(SELECTION_BOARD, tmp_path)["summary"]
    assert tree(d) == before


def test_dnp_and_exclude_from_bom_parts_are_still_counted_as_stated(project):
    marked = SAVED.replace("(attr smd)", "(attr smd exclude_from_bom dnp)", 1)
    assert marked != SAVED
    r = estimate(project[1], editor=marked)
    assert r["ok"], r
    assert r["components"]["total_parts"] == 3
    assert any("DNP and exclude-from-BOM" in a for a in r["assumptions"])


@pytest.mark.parametrize(("mfr", "own"), [("jlcpcb", True), ("pcbway", False), ("jlc", False)])
def test_assumptions_are_stated(project, mfr, own):
    r = estimate(project[1], {"mfr": mfr}, runner=stub())
    assert r["ok"], r
    assert r["manufacturer"] == {"used": mfr, "own_pricing_table": own}
    text = " ".join(r["assumptions"])
    assert "inferred from the PCB" in text
    assert "schematic was not read" in text
    assert "DNP and exclude-from-BOM footprint attributes are not honoured" in text
    assert ("own pricing table" in text) is own
    assert ("default (JLCPCB-like) rates" in text) is not own


# -- arguments --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "flags"),
    [
        ({}, ["--quantity=10", "--mfr=jlcpcb"]),
        ({"quantity": None, "mfr": "", "online_pricing": None}, ["--quantity=10", "--mfr=jlcpcb"]),
        ({"quantity": 3, "mfr": " PCBWay "}, ["--quantity=3", "--mfr=pcbway"]),
        ({"mfr": "oshpark"}, ["--quantity=10", "--mfr=oshpark"]),
    ],
    ids=str,
)
def test_quantity_and_manufacturer_reach_kct(project, private_tempdir, arguments, flags):
    seen = {}
    r = estimate(project[1], arguments, runner=recording(seen))
    assert r["ok"], r
    assert seen["argv"][1:3] == ["estimate", "cost"]
    assert seen["argv"][4:] == ["--format", "json", *flags, "--no-lcsc"]
    assert seen["timeout_s"] == C.ESTIMATE_TIMEOUT_S
    assert seen["cwd"].parent.parent == private_tempdir
    assert Path(seen["argv"][3]).parent == seen["cwd"]


@pytest.mark.parametrize(
    ("online", "lookup_unavailable"), [(False, False), (True, True), (True, False)]
)
def test_online_pricing_is_opt_in_and_sources_are_reported(project, online, lookup_unavailable):
    def run(argv, timeout_s, cwd):
        assert ("--no-lcsc" in argv) is not online
        document = report(argv)
        item = document["components"]["items"][0]
        item["lookup_unavailable"] = lookup_unavailable
        if online and not lookup_unavailable:
            item["pricing_source"] = "lcsc"
        return CommandResult(0, json.dumps(document), "")

    r = estimate(project[1], {"online_pricing": online}, runner=run)
    assert r["ok"], r
    pricing = r["pricing"]
    assert pricing["online_pricing"] is online
    source = "lcsc" if online and not lookup_unavailable else "estimated"
    assert pricing["sources"] == {source: 1}
    assert r["components"]["items"][0]["pricing_source"] == source
    assert pricing["lookup_unavailable"] == (["R1"] if lookup_unavailable else [])
    if online:
        assert "not necessarily a live price" in pricing["note"]
    else:
        assert "off" in pricing["note"]


BAD_ARGUMENTS = [
    {"quantity": 0},
    {"quantity": -3},
    {"quantity": 1.5},
    {"quantity": True},
    {"quantity": "7"},
    {"quantity": "null"},
    {"mfr": "acme"},
    {"mfr": "--bom=x"},
    {"mfr": 5},
    {"mfr": "null"},
    {"online_pricing": 1},
    {"online_pricing": "true"},
    {"assembly_options": {"sides": "top"}},
    {"bom": "parts.csv"},
    {"quantity": 7, "assembly": None},
    {"kct": "/bin/true"},
]


@pytest.mark.parametrize("arguments", BAD_ARGUMENTS, ids=str)
def test_bad_arguments_through_mcp_are_refused_before_estimation(project, monkeypatch, arguments):
    monkeypatch.setattr(C, "default_runner", never_runs)
    fake = SyncFake(project[1])
    result = call_mcp(fake, arguments)
    r = result.structuredContent
    assert result.isError
    assert r["error"]["code"] == "invalid_argument", r
    assert r["quote"] is False and "totals" not in r
    assert fake.calls == []


def test_an_assembly_option_is_named_and_reported_as_pending(project):
    r = call_mcp(SyncFake(project[1]), {"sides": "top"}).structuredContent
    assert r["error"]["details"] == {"unknown": ["sides"], "allowed": list(C.ARGUMENTS)}
    assert "assembly options are pending" in r["error"]["message"]


def test_estimate_through_mcp(project):
    result = call_mcp(SyncFake(project[1]), {"quantity": 7, "mfr": "pcbway"})
    assert not result.isError, result.structuredContent
    assert result.structuredContent["totals"]["total_for_quantity"] == 13.15


def test_tool_schema_and_annotations():
    async def go():
        server = build_server(make_session(sockets=[], running=False))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.list_tools()

    (tool,) = [t for t in anyio.run(go).tools if t.name == "fab_cost_estimate"]
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.destructiveHint is False
    assert tuple(tool.inputSchema["properties"]) == C.ARGUMENTS
    assert not tool.inputSchema.get("required")
    assert "pending" in tool.description


@pytest.mark.parametrize(
    ("boards", "kct", "error_code"),
    [(True, "/bin/kct", None), (True, None, "kicad_tools_failed"), (False, None, "no_document")],
)
def test_session_status_reports_availability(project, monkeypatch, boards, kct, error_code):
    monkeypatch.setattr(S, "find_kct", lambda: kct)
    fake = SyncFake(project[1]) if boards else SyncFake(project[1], open_boards=[[]])
    session = make_session(fake)
    caps = session.run_tool(S.session_status)["capabilities"]
    assert caps["fab_cost_estimate"] == caps["quick_check"]
    assert caps["fab_cost_estimate"]["supported"] is (error_code is None)
    assert caps["fab_cost_estimate"].get("error_code") == error_code


# -- runs that give no estimate ---------------------------------------------------


def assert_no_result(r, code: str = "kicad_tools_failed"):
    assert not r["ok"], r
    assert r["error"]["code"] == code, r
    assert not {"totals", "components", "assumptions", "pricing"} & set(r)
    assert r["quote"] is False
    assert r["snapshot"]["id"]


def incomplete_reports() -> list:
    argv = ["--quantity=10", "--mfr=jlcpcb"]
    base = report(argv)
    cases = [{key: None} for key in base]
    components = base["components"]
    item = components["items"][0]
    cases += [
        {"quantity": 9},
        {"manufacturer": "pcbway"},
        {"summary": {"total_per_unit": 1.0}},
        {"summary": {**base["summary"], "total_for_quantity": float("nan")}},
        {"pcb": {"cost_per_unit": 1.0, "total_cost": 1.0}},
        {"assembly": {**base["assembly"], "total_cost": "10"}},
        {"components": {**components, "items": []}},
        {"components": {**components, "items": ["R1"]}},
        {"components": {**components, "items": [{**item, "pricing_source": None}]}},
        {"components": {**components, "items": [{"reference": "R1"}]}},
    ]
    return [stub(**changes) for changes in cases]


@pytest.mark.parametrize(
    "runner",
    [
        stub(1, "", "Error loading PCB: bad"),
        stub(1),
        stub(2, "", "usage: kicad-tools estimate cost"),
        stub(-11, "", ""),
        stub(0, ""),
        stub(0, "not json"),
        stub(0, "[]"),
        stub(0, "{}"),
        *incomplete_reports(),
    ],
)
def test_a_failure_or_incomplete_report_is_an_error(project, runner):
    assert_no_result(estimate(project[1], runner=runner))


def test_timeout(project):
    r = estimate(project[1], runner=lambda *a: CommandResult(None, "", "", timed_out=True))
    assert_no_result(r, "timeout")
    assert r["error"]["details"]["timeout_s"] == C.ESTIMATE_TIMEOUT_S


def test_kct_that_cannot_start(project, tmp_path):
    r = estimate(project[1], kct=str(tmp_path / "no-such-kct"), runner=default_runner)
    assert_no_result(r)


def test_missing_kct(project, monkeypatch):
    monkeypatch.setattr(C, "find_kct", lambda: None)
    assert_no_result(estimate(project[1], runner=never_runs))


def test_no_board_open(project):
    fake = SyncFake(project[1], open_boards=[[]])
    r = fab_cost_estimate(make_session(fake), runner=never_runs)
    assert r["error"]["code"] == "no_document", r
    assert "totals" not in r


@pytest.mark.parametrize("code", CODES)
def test_connection_errors(project, code):
    ref = project[1]
    _, config, script = next(c for c in connection_cases(ref) if c[0] == code)
    r = fab_cost_estimate(make_session(SyncFake(ref, **script), **config), runner=never_runs)
    assert r["error"]["code"] == code
    assert r["quote"] is False
