"""PLC-01 with a saved copy of selection.kicad_pcb open in KiCad 10."""

import tempfile

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.placement_report import placement_report
from openkonnect.tools.snapshot_board import capture_board

pytestmark = pytest.mark.live_kicad


def test_live_placement_report(opened, tmp_path, monkeypatch):
    def editor_state(session):
        capture = capture_board(session)
        return {"path": capture.board_path, "text": capture.text}

    before = opened.run_tool(editor_state)
    assert before["ok"], before
    saved = file_state(before["path"])
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    r = placement_report(opened, ["R1"])
    assert r["ok"], r
    assert r["source"] == "snapshot" and r["snapshot"]["id"]
    assert r["scope"]["refs"] == ["R1"] and r["score"]["scope"] == "board"
    assert r["verdict"] == "incomplete"
    assert any("schematic" in g["reason"] for g in r["not_run"])
    assert list(tmp_path.iterdir()) == []
    assert opened.run_tool(editor_state)["text"] == before["text"]
    assert file_state(before["path"]) == saved
