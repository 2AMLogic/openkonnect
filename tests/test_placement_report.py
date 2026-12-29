"""PLC-01 against a fake editor, using both locked kct and scripted command results."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.kct import CommandResult, default_runner
from openkonnect.server import build_server
from openkonnect.tools.placement_report import COMMAND_TIMEOUT_S, placement_report

from .conftest import SELECTION_BOARD, EditorFake, make_session
from .file_sync_fakes import board_on_disk, sha

BOARD = Path(SELECTION_BOARD).read_text()
MISPLACED = BOARD.replace("(at 120 60)", "(at 110 60)").replace("(at 130 65)", "(at 240 65)")
NO_OUTLINE = BOARD.replace('(layer "Edge.Cuts")', '(layer "F.SilkS")')


@pytest.fixture
def editor(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    ref = board_on_disk(project, BOARD)
    pro = project / "demo.kicad_pro"
    pro.write_text('{"meta":{"version":3}}')
    private = tmp_path / "tmp"
    private.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(private))
    fake = EditorFake(text=BOARD, open_boards=[[ref]])
    yield fake
    assert list(private.iterdir()) == []
    assert sorted(project.iterdir()) == sorted([pro, Path(ref.path)])
    assert pro.read_text() == '{"meta":{"version":3}}'
    assert Path(ref.path).read_text() == BOARD
    assert not set(fake.calls).difference(
        {
            "ping",
            "open_boards",
            "board_text",
            "kicad_version",
            "selection",
            "footprints",
        }
    )


def test_locked_kct_one_snapshot_including_unsaved_changes(editor):
    editor.text = MISPLACED
    calls = []

    def record(argv, timeout, cwd):
        board = next(Path(arg) for arg in argv if arg.endswith(".kicad_pcb"))
        assert board.parent == Path(cwd) and board.read_text() == MISPLACED
        assert board.with_suffix(".kicad_pro").is_file()
        assert timeout == COMMAND_TIMEOUT_S
        calls.append(board)
        return default_runner(argv, timeout, cwd)

    r = placement_report(make_session(editor), runner=record)
    assert r["ok"], r
    assert len(calls) == 3 and len(set(calls)) == 1 and not calls[0].exists()
    assert editor.text == MISPLACED
    assert r["snapshot"]["sha256"] == sha(MISPLACED)
    assert r["source"] == "snapshot" and r["snapshot"]["id"] and r["snapshot"]["time"]
    assert r["project_files"]["copied"] == [str(Path(r["board"]["path"]).with_suffix(".kicad_pro"))]
    assert r["total"] == len(r["problems"]) >= 2
    refs = {p["type"]: p["refs"] for p in r["problems"]}
    assert refs["off_board"] == ["R3"]
    assert refs["courtyard_overlap"] == ["R1", "R2"]
    assert r["score"]["scope"] == "board" and r["score"]["feasible"] is False
    assert r["verdict"] == "fail"
    assert r["not_run"][0]["check"] == "BypassCapDistanceCheck"
    assert "schematic" in r["not_run"][0]["reason"]


@pytest.mark.parametrize(
    ("ref", "expected_refs", "verdict"), [("R3", [["R3"]], "fail"), ("R1", [], "incomplete")]
)
def test_locked_kct_scoped_off_board_with_missing_schematic(editor, ref, expected_refs, verdict):
    editor.text = BOARD.replace("(at 130 65)", "(at 240 65)")
    r = placement_report(make_session(editor), [ref])
    assert r["ok"] and r["score"]["feasible"] is False
    assert r["verdict"] == verdict
    assert [p["refs"] for p in r["problems"]] == expected_refs
    assert r["not_run"][0]["check"] == "BypassCapDistanceCheck"
    assert "schematic" in r["not_run"][0]["reason"]


def test_locked_kct_without_outline(editor):
    editor.text = NO_OUTLINE
    r = placement_report(make_session(editor))
    assert r["verdict"] == "incomplete"
    assert r["score"] is None
    assert any("no Edge.Cuts board outline" in gap["reason"] for gap in r["not_run"])
    assert editor.text == NO_OUTLINE


def test_locked_kct_clean_board_over_mcp(editor):
    async def go():
        server = build_server(make_session(editor))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("placement_report", {"scope": ["R1"]})

    response = anyio.run(go)
    assert not response.isError, response
    r = response.structuredContent
    assert r["scope"] == {"kind": "refs", "refs": ["R1"], "nets": []}
    assert r["total"] == 0 and r["problems"] == []
    assert r["verdict"] == "incomplete" and r["not_run"]
    assert r["score"]["total"] > 0 and r["score"]["feasible"] is True
    assert r["score"]["scope"] == "board"


def test_invalid_scope_over_mcp(editor):
    async def go():
        server = build_server(make_session(editor))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("placement_report", {"scope": "elsewhere"})

    response = anyio.run(go)
    assert response.isError
    assert response.structuredContent["error"]["code"] == "invalid_argument"
    assert not editor.calls


def result(document, code=0):
    return CommandResult(code, json.dumps(document), "")


def commands():
    """A completed run including a net-only finding, to exercise typed scope matching."""
    conflict = {
        "type": "courtyard_overlap",
        "component1": "R1",
        "component2": "R2",
        "severity": "warning",
        "message": "Courtyards overlap",
    }
    score = {
        "success": True,
        "saved": False,
        "dry_run": True,
        "objective": "optimizer objective",
        "scores": {"current": {"total": 350, "feasible": False}},
    }
    rule = "mistake.bypass_cap_distance"
    finding = {
        "schema_version": 1,
        "rule_id": rule,
        "severity": "error",
        "message": "Bypass capacitor too distant",
        "refs": [],
        "nets": ["VIN"],
        "pads": [],
        "point": None,
        "bbox": None,
        "layer": None,
        "waived": False,
    }
    detect = {
        "schema_version": 1,
        "summary": {"errors": 1, "warnings": 0, "info": 0, "waived": 0},
        "findings": [finding],
        "coverage": [
            {
                "rule_id": rule,
                "check_name": "BypassCapDistanceCheck",
                "category": "bypass_capacitor",
                "reason": None,
                "status": "ran",
            }
        ],
        "coverage_complete": True,
    }
    return {
        "placement": result([conflict], 1),
        "optimize-placement": result(score),
        "detect-mistakes": result(detect, 1),
    }


def scripted(editor, scope="board", responses=None):
    responses = commands() | (responses or {})

    def run(argv, _timeout, _cwd):
        return responses[argv[1]]

    return placement_report(make_session(editor), scope, kct="kct", runner=run)


@pytest.mark.parametrize(
    ("scope", "selected", "expected"),
    [
        ("board", [], ["courtyard_overlap", "mistake.bypass_cap_distance"]),
        (["R2", "R2"], [], ["courtyard_overlap"]),
        (["R3"], [], []),
        ("selection", ["fp-2"], ["courtyard_overlap"]),
        ("selection", ["pad-R1-1"], ["courtyard_overlap", "mistake.bypass_cap_distance"]),
        ("selection", ["trk-1"], ["mistake.bypass_cap_distance"]),
        ("selection", [], []),
        ([], [], []),
    ],
)
def test_scope_filters_problems_and_totals(editor, scope, selected, expected):
    editor.selected = selected.copy()
    r = scripted(editor, scope)
    assert r["ok"], r
    assert [p["type"] for p in r["problems"]] == expected
    assert r["total"] == len(expected)
    assert r["score"]["scope"] == "board" and r["score"]["feasible"] is False
    assert editor.selected == selected
    if not selected and scope in ("selection", []):
        assert r["verdict"] == "incomplete" and r["not_run"][0]["check"] == "scope"
    else:
        assert r["verdict"] == ("fail" if expected else "pass")


def test_unknown_ref_fails_before_running_commands(editor):
    r = scripted(editor, ["R1", "MISSING"])
    assert not r["ok"] and r["error"]["code"] == "not_found"
    assert r["error"]["details"]["not_found"] == ["MISSING"]


@pytest.mark.parametrize(
    ("command", "failure", "reason"),
    [
        ("placement", CommandResult(1, "", "could not load PCB"), "could not load PCB"),
        ("placement", result([], 1), "conflicts"),
        ("placement", result([{}, {}], 1), "type"),
        ("optimize-placement", CommandResult(None, "", "", timed_out=True), "Timed out"),
        ("optimize-placement", result({"scores": {"current": {}}}), "success"),
        ("detect-mistakes", CommandResult(0, "???", ""), "Expecting value"),
        ("detect-mistakes", result({"schema_version": 100}), "schema"),
    ],
)
def test_command_failure_keeps_other_results(editor, command, failure, reason):
    responses = commands()
    responses[command] = failure
    r = scripted(editor, responses=responses)
    assert not r["ok"] and r["verdict"] == "fail"
    assert r["error"]["code"] == "kicad_tools_failed"
    (gap,) = r["not_run"]
    assert gap["check"] == ("placement check" if command == "placement" else command)
    assert reason in gap["reason"]
    if command == "optimize-placement":
        assert r["score"] is None and r["total"] == 2
    else:
        assert r["score"]["total"] == 350 and r["total"] == 1


def test_unnamed_problem_cannot_disappear_from_a_scoped_report(editor):
    responses = commands()
    doc = json.loads(responses["detect-mistakes"].stdout)
    doc["findings"][0]["nets"] = []
    responses["detect-mistakes"] = result(doc, 1)
    r = scripted(editor, ["R3"], responses)
    assert r["total"] == 0 and r["verdict"] == "incomplete"
    assert "no footprint refs or net names" in r["not_run"][0]["reason"]


def test_missing_coverage_cannot_pass(editor):
    responses = clean_run()
    doc = json.loads(responses["detect-mistakes"].stdout)
    doc.update(coverage=[])
    responses["detect-mistakes"] = result(doc)
    r = scripted(editor, responses=responses)
    assert not r["ok"] and r["verdict"] == "incomplete"
    assert r["not_run"] == [
        {
            "check": "detect-mistakes",
            "reason": "Could not read kct output: coverage has {} checks, expected "
            "{'bypass_capacitor': 1}",
        }
    ]


def test_all_commands_failed(editor):
    def missing(*args):
        raise FileNotFoundError("kct unavailable")

    r = placement_report(make_session(editor), runner=missing, kct="kct")
    assert not r["ok"] and r["error"]["code"] == "kicad_tools_failed"
    assert r["score"] is None and r["verdict"] == "incomplete"
    assert {g["check"] for g in r["not_run"]} == {
        "placement check",
        "optimize-placement",
        "detect-mistakes",
    }
    assert all("kct unavailable" in g["reason"] for g in r["not_run"])
    assert r["snapshot"]["sha256"] == sha(BOARD)


RECT = BOARD[BOARD.index("\t(gr_rect") : BOARD.index("\t(segment")]


def lines(*points):
    return "".join(
        f'\t(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))\n'
        for a, b in zip(points, points[1:], strict=False)
    )


CORNERS = [(100, 50), (140, 50), (140, 75), (100, 75), (100, 50)]


def clean_run():
    """Every command succeeds with no problems, so only coverage can stop a pass."""
    responses = commands()
    score = json.loads(responses["optimize-placement"].stdout)
    score["scores"]["current"]["feasible"] = True
    detect = json.loads(responses["detect-mistakes"].stdout)
    detect.update(findings=[], summary={"errors": 0, "warnings": 0, "info": 0, "waived": 0})
    return {
        "placement": result([]),
        "optimize-placement": result(score),
        "detect-mistakes": result(detect),
    }


def test_infeasible_score_fails_board_with_no_listed_problems_and_a_gap(editor):
    responses = clean_run()
    responses["optimize-placement"] = commands()["optimize-placement"]
    responses["detect-mistakes"] = CommandResult(1, "", "unavailable")
    r = scripted(editor, responses=responses)
    assert not r["ok"] and r["total"] == 0
    assert r["score"]["feasible"] is False and r["verdict"] == "fail"
    assert r["not_run"] == [{"check": "detect-mistakes", "reason": "exit 1: unavailable"}]


@pytest.mark.parametrize(
    "outline,covered",
    [
        (RECT, True),
        (lines(*CORNERS), True),
        (lines(*CORNERS[:4]), False),
        (lines((100, 50), (140, 50), (100, 75), (100, 50)), False),
        ('\t(gr_circle (center 120 60) (end 145 60) (layer "Edge.Cuts"))\n', False),
        (RECT + '\t(gr_circle (center 120 60) (end 122 60) (layer "Edge.Cuts"))\n', False),
    ],
    ids=["rect", "four-lines", "open", "triangle", "circle", "cutout"],
)
def test_unverifiable_outline_cannot_pass(editor, outline, covered):
    editor.text = BOARD.replace(RECT, outline)
    r = scripted(editor, responses=clean_run())
    assert r["ok"] is True
    gaps = [gap["check"] for gap in r["not_run"]]
    assert ("board containment" not in gaps) is covered
    assert r["verdict"] == ("pass" if covered else "incomplete")


DUPLICATE = BOARD.replace('"Reference" "R3"', '"Reference" "R1"')


@pytest.mark.parametrize("scope", [["R1"], "selection"])
def test_shared_ref_is_ambiguous(editor, scope):
    editor.text = DUPLICATE
    editor.selected = ["pad-R1-1"]
    r = placement_report(make_session(editor), scope, kct="/fake/kct", runner=pytest.fail)
    assert r["error"]["code"] == "ambiguous_reference"
    assert r["error"]["details"]["ambiguous"] == ["R1"]


def test_refs_are_resolved_on_the_captured_board(editor):
    # The editor's footprint list still has R1; the captured text does not.
    editor.text = BOARD.replace('"Reference" "R1"', '"Reference" "R9"')
    r = placement_report(make_session(editor), ["R1"], kct="/fake/kct", runner=pytest.fail)
    assert r["error"]["code"] == "not_found"


def test_edit_during_selection_read_is_stale(editor, monkeypatch):
    read = editor.selection

    def rename_then_read(*args, **kwargs):
        editor.text = BOARD.replace('"Reference" "R1"', '"Reference" "R9"')
        return read(*args, **kwargs)

    editor.selected = ["pad-R1-1"]
    monkeypatch.setattr(editor, "selection", rename_then_read)
    r = placement_report(make_session(editor), "selection", kct="/fake/kct", runner=pytest.fail)
    assert r["error"]["code"] == "stale_input"


CIRCLE = '\t(gr_circle (center 120 60) (end 145 60) (layer "Edge.Cuts"))\n'
CUTOUT = '\t(gr_rect (start 119 66) (end 121 68) (layer "Edge.Cuts"))\n'


@pytest.mark.parametrize("scope", ["board", ["R1"]])
def test_locked_kct_cutout_edge_findings_are_unverified(editor, scope):
    editor.text = BOARD.replace(RECT, CIRCLE + CUTOUT)
    r = placement_report(make_session(editor), scope)
    assert r["ok"], r
    assert r["problems"] == [] and r["total"] == 0
    assert "off_board" in {p["type"] for p in r["unverified"]}
    assert r["verdict"] == "incomplete"


def test_locked_kct_overlap_stays_confirmed_with_cutout(editor):
    editor.text = BOARD.replace(RECT, CIRCLE + CUTOUT).replace("(at 120 60)", "(at 110 60)")
    r = placement_report(make_session(editor))
    assert r["ok"], r
    assert r["total"] and all(p["refs"] == ["R1", "R2"] for p in r["problems"])
    assert r["unverified"] and r["verdict"] == "fail"


@pytest.mark.parametrize(
    ("breakdown", "verdict"),
    [({"boundary": 2.0}, "incomplete"), ({"overlap": 3.6}, "fail"), ({"drc": 1.0}, "fail")],
)
def test_score_on_unverified_outline(editor, breakdown, verdict):
    editor.text = BOARD.replace(RECT, CIRCLE)
    responses = clean_run()
    score = json.loads(commands()["optimize-placement"].stdout)
    score["scores"]["current"]["breakdown"] = breakdown
    responses["optimize-placement"] = result(score)
    assert scripted(editor, responses=responses)["verdict"] == verdict


@pytest.mark.parametrize("scope", ["board", ["R2"]])
def test_locked_kct_renamed_ref_leaves_no_score(editor, scope):
    editor.text = DUPLICATE
    r = placement_report(make_session(editor), scope)
    assert r["ok"], r
    assert r["score"] is None and r["total"] == 0 and r["verdict"] == "incomplete"
    (gap,) = [g for g in r["not_run"] if g["check"] == "optimize-placement"]
    assert "R1" in gap["reason"]


def test_contradictory_category_cannot_pass(editor):
    responses = clean_run()
    doc = json.loads(responses["detect-mistakes"].stdout)
    doc["coverage"][0]["category"] = "connectivity"
    responses["detect-mistakes"] = result(doc)
    r = scripted(editor, responses=responses)
    assert not r["ok"] and r["verdict"] == "incomplete"
    assert r["score"] is not None
    (gap,) = r["not_run"]
    assert gap["check"] == "detect-mistakes" and "connectivity" in gap["reason"]
