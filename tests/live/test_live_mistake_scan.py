"""REV-04 live: ``mistake_scan`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture open. Run ``uv run pytest --live -m live_kicad
-rs``. The result is passed to ``show_findings``, which changes the editor's
selection. The saved fixture must be the same before and after, and the
temporary directory the scan used must be gone.
"""

from __future__ import annotations

import tempfile

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.mistake_scan import mistake_scan
from openkonnect.tools.show_findings import show_findings

pytestmark = pytest.mark.live_kicad


def test_live_mistake_scan(opened, tmp_path, monkeypatch):
    board = opened.run_tool(lambda s: {"path": s.call(lambda b: b.open_boards())[0].path})
    path = board["path"]
    before = file_state(path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    r = mistake_scan(opened, ["power_trace"])

    assert file_state(path) == before
    assert list(tmp_path.iterdir()) == []
    assert r["ok"], r
    assert r["signoff"] is False and r["snapshot"]["id"]
    assert r["coverage_complete"] is True
    # The fixture's VIN track is 0.25 mm wide.
    assert [f["nets"] for f in r["findings"]] == [["VIN"]], r
    shown = opened.run_tool(lambda s: show_findings(s, r))
    assert shown["ok"], shown
    assert shown["staleness"]["possibly_stale"] is False
    assert shown["totals"]["findings"] == shown["totals"]["resolved"] == 1
