"""LAY-09 ``design_rules``: the saved project's rules, read through kicad-tools."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.backend import BoardRef
from openkonnect.server import build_server
from openkonnect.tools import design_rules as design_rules_mod
from openkonnect.tools.design_rules import design_rules
from openkonnect.tools.session_status import session_status

from .conftest import FakeBackend, board_ref, make_session

MINIMUMS = {
    "min_clearance": 0.17,
    "min_track_width": 0.18,
    "min_via_diameter": 0.45,
    "min_through_hole_diameter": 0.22,
    "allow_blind_buried_vias": False,
}

DEFAULT_CLASS = {
    "name": "Default",
    "priority": 2147483647,
    "clearance": 0.2,
    "track_width": 0.22,
    "via_diameter": 0.55,
    "via_drill": 0.28,
    "microvia_diameter": 0.3,
    "microvia_drill": 0.1,
    "diff_pair_width": 0.21,
    "diff_pair_gap": 0.24,
    "diff_pair_via_gap": 0.26,
    "pcb_color": "rgba(0, 0, 0, 0.000)",
    "wire_width": 6,
    "bus_width": 12,
}

#: A second class that sets only some values.
HV_CLASS = {"name": "HV", "priority": 0, "clearance": 1.5, "track_width": 0.8}

PROJECT = {
    "board": {"design_settings": {"rules": MINIMUMS}},
    "net_settings": {
        "classes": [DEFAULT_CLASS, HV_CLASS],
        "netclass_patterns": [{"netclass": "HV", "pattern": "/HV*"}],
        "netclass_assignments": {"/MAINS": ["HV"]},
    },
}

RULES = """(version 1)
# mains side
(rule "HV spacing"
    (severity warning)
    (layer outer)
    (constraint clearance (min 2.5mm))
    (constraint track_width (min 40mil) (opt 1.2mm) (max 3mm))
    (condition "A.NetClass == 'HV'"))
(rule no_vias
    (constraint disallow via micro_via))
"""


def write_project(tmp_path: Path, project=PROJECT, rules: str | None = RULES) -> Path:
    text = project if isinstance(project, str) else json.dumps(project)
    (tmp_path / "demo.kicad_pro").write_text(text, encoding="utf-8")
    if rules is not None:
        (tmp_path / "demo.kicad_dru").write_text(rules, encoding="utf-8")
    return tmp_path


def call(tmp_path: Path, ref: BoardRef | None = None, **kwargs):
    ref = ref or board_ref(str(tmp_path), "demo")
    session = make_session(FakeBackend(open_boards=[[ref]]))
    return session.run_tool(lambda s: design_rules(s, **kwargs))


def ok(tmp_path: Path, **kwargs):
    result = call(tmp_path, **kwargs)
    assert result["ok"] is True, result
    return result


def error_code(result) -> str:
    assert result["ok"] is False, result
    return result["error"]["code"]


def snapshot(tmp_path: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.iterdir()}


def test_minimums_classes_and_patterns_match_the_file(tmp_path):
    result = ok(write_project(tmp_path))

    assert result["board_minimums"] == {"present": True, "values": MINIMUMS}

    classes = {c["name"]: c for c in result["net_classes"]["classes"]}
    assert list(classes) == ["Default", "HV"]
    default = classes["Default"]
    for key in design_rules_mod._CLASS_LENGTHS:
        assert default[f"{key}_mm"] == DEFAULT_CLASS[key]
    assert default["priority"] == 2147483647
    assert default["patterns"] == [] and default["assigned_nets"] == []
    # Schematic widths are not millimetres and colours are not rules.
    assert default["other"] == {}

    hv = classes["HV"]
    assert (hv["clearance_mm"], hv["track_width_mm"]) == (1.5, 0.8)
    assert hv["via_diameter_mm"] is None and hv["via_drill_mm"] is None
    assert hv["patterns"] == ["/HV*"]
    assert hv["assigned_nets"] == ["/MAINS"]
    assert result["net_classes"]["undefined_class_patterns"] == []


def test_every_constraint_of_a_custom_rule_is_reported(tmp_path):
    custom = ok(write_project(tmp_path))["custom_rules"]

    assert custom["present"] is True
    assert custom["version"] == "1"
    hv, no_vias = custom["rules"]
    assert hv["name"] == "HV spacing"
    assert hv["severity"] == "warning"
    assert hv["layer"] == "outer"
    assert hv["condition"] == "A.NetClass == 'HV'"
    assert hv["constraints"] == [
        {"type": "clearance", "min": "2.5mm"},
        {"type": "track_width", "min": "40mil", "opt": "1.2mm", "max": "3mm"},
    ]
    assert "(constraint clearance (min 2.5mm))" in hv["text"]
    assert no_vias["severity"] is None and no_vias["condition"] is None
    assert no_vias["constraints"] == [{"type": "disallow", "values": ["via", "micro_via"]}]


def test_no_custom_rules_file_is_not_an_error(tmp_path):
    result = ok(write_project(tmp_path, rules=None))
    custom = result["custom_rules"]
    assert custom["present"] is False and custom["rules"] == []
    assert "No custom rules" in custom["reason"]
    assert [Path(f["path"]).name for f in result["files"]] == ["demo.kicad_pro"]


@pytest.mark.parametrize("missing", ["net_settings", "classes"])
def test_the_default_class_kicad_tools_would_fill_in_is_not_reported(tmp_path, missing):
    project = copy.deepcopy(PROJECT)
    if missing == "net_settings":
        del project["net_settings"]
    else:
        del project["net_settings"]["classes"]

    result = ok(write_project(tmp_path, project))

    section = result["net_classes"]
    assert section["present"] is False
    assert section["classes"] == []
    if missing == "classes":
        # What the file does say about the undefined class is still reported.
        assert section["undefined_class_patterns"] == [{"netclass": "HV", "pattern": "/HV*"}]
        assert section["undefined_class_assignments"] == {"HV": ["/MAINS"]}
    assert error_code(call(tmp_path, net_class="Default")) == "not_found"


def test_an_empty_project_has_no_rules(tmp_path):
    result = ok(write_project(tmp_path, {}, rules=None))
    assert result["board_minimums"]["present"] is False
    assert result["board_minimums"]["values"] == {}
    assert result["net_classes"]["classes"] == []


def test_result_has_source_note_and_file_hashes(tmp_path):
    result = ok(write_project(tmp_path))
    assert result["source"] == "saved_file"
    assert "Unsaved edits" in result["note"] and "rules dialog" in result["note"]
    assert result["files"] == [
        {
            "path": str(tmp_path / name),
            "sha256": hashlib.sha256((tmp_path / name).read_bytes()).hexdigest(),
        }
        for name in ("demo.kicad_pro", "demo.kicad_dru")
    ]


def test_filtered_results_keep_source_note_and_hashes(tmp_path):
    write_project(tmp_path)
    for kwargs in ({"net_class": "HV"}, {"rule": "no_vias"}, {"rule": "min_clearance"}):
        result = ok(tmp_path, **kwargs)
        assert result["source"] == "saved_file"
        assert "Unsaved edits" in result["note"]
        assert len(result["files"]) == 2


def test_net_class_filter(tmp_path):
    result = ok(write_project(tmp_path), net_class="HV")
    assert [c["name"] for c in result["net_classes"]["classes"]] == ["HV"]
    assert result["board_minimums"]["values"] == MINIMUMS
    assert len(result["custom_rules"]["rules"]) == 2


def test_rule_filter_matches_a_custom_rule_or_a_minimum(tmp_path):
    write_project(tmp_path)

    custom = ok(tmp_path, rule="no_vias")
    assert [r["name"] for r in custom["custom_rules"]["rules"]] == ["no_vias"]
    assert "board_minimums" not in custom and "net_classes" not in custom

    minimum = ok(tmp_path, rule="min_clearance")
    assert minimum["board_minimums"]["values"] == {"min_clearance": 0.17}
    assert "custom_rules" not in minimum and "net_classes" not in minimum

    both = ok(tmp_path, rule="min_clearance", net_class="HV")
    assert [c["name"] for c in both["net_classes"]["classes"]] == ["HV"]


@pytest.mark.parametrize("kwargs", [{"net_class": "hv"}, {"rule": "nope"}])
def test_unknown_name_is_not_found(tmp_path, kwargs):
    assert error_code(call(write_project(tmp_path), **kwargs)) == "not_found"


@pytest.mark.parametrize("kwargs", [{"net_class": 3}, {"rule": ["a"]}])
def test_non_string_filter_is_invalid(tmp_path, kwargs):
    assert error_code(call(write_project(tmp_path), **kwargs)) == "invalid_argument"


def test_missing_project_file_is_no_document(tmp_path):
    (tmp_path / "demo.kicad_dru").write_text(RULES, encoding="utf-8")
    assert error_code(call(tmp_path)) == "no_document"


@pytest.mark.parametrize(
    "ref",
    [
        BoardRef(None, "", None, None),
        BoardRef("/proj/demo.kicad_pcb", "demo.kicad_pcb"),
    ],
    ids=["never_saved", "no_project"],
)
def test_board_without_project_files_is_no_document(tmp_path, ref):
    assert error_code(call(tmp_path, ref=ref)) == "no_document"


@pytest.mark.parametrize(
    "project,rules",
    [
        ("{not json", None),
        ("[]", None),
        ({"net_settings": {"classes": {}}}, None),
        ({"net_settings": {"classes": [{"clearance": 1}]}}, None),
        ({"board": {"design_settings": {"rules": []}}}, None),
        (PROJECT, "(version 1)\n(rule x (constraint clearance (min 1mm))\n"),
        (PROJECT, "not a rules file"),
    ],
)
def test_unreadable_file_is_kicad_tools_failed(tmp_path, project, rules):
    result = call(write_project(tmp_path, project, rules))
    assert error_code(result) == "kicad_tools_failed"


def test_file_changed_during_the_read_is_stale_input(tmp_path, monkeypatch):
    write_project(tmp_path)
    real = design_rules_mod.load_project

    def load_then_rewrite(path):
        data = real(path)
        Path(path).write_text("{}", encoding="utf-8")
        return data

    monkeypatch.setattr(design_rules_mod, "load_project", load_then_rewrite)
    assert error_code(call(tmp_path)) == "stale_input"


@pytest.mark.parametrize("project", [PROJECT, {}], ids=["full", "empty"])
def test_no_project_file_is_created_or_changed(tmp_path, project):
    write_project(tmp_path, project)
    before = snapshot(tmp_path)
    ok(tmp_path)
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("saved", [True, False], ids=["saved", "never_saved"])
def test_session_status_says_whether_design_rules_is_supported(tmp_path, saved):
    ref = board_ref(str(tmp_path), "demo") if saved else BoardRef(None, "", None, None)
    session = make_session(FakeBackend(open_boards=[[ref]]))
    capability = session.run_tool(session_status)["capabilities"]["design_rules"]
    assert capability["supported"] is saved


def test_over_mcp(tmp_path):
    write_project(tmp_path)
    backend = FakeBackend(open_boards=[[board_ref(str(tmp_path), "demo")]])
    server = build_server(make_session(backend))

    async def go():
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("design_rules", {"net_class": "HV"})

    result = anyio.run(go)
    assert result.isError is False
    assert result.structuredContent["net_classes"]["classes"][0]["clearance_mm"] == 1.5
