"""MFG-04 live: ``fab_cost_estimate`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture open. Run ``uv run pytest --live -m live_kicad
-rs``. Online pricing stays off, so nothing is looked up. The saved fixture must
be the same before and after, and the temporary directory the estimate used must
be gone.
"""

from __future__ import annotations

import tempfile

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.fab_cost_estimate import fab_cost_estimate

pytestmark = pytest.mark.live_kicad


def test_live_fab_cost_estimate(opened, tmp_path, monkeypatch):
    board = opened.run_tool(lambda s: {"path": s.call(lambda b: b.open_boards())[0].path})
    path = board["path"]
    before = file_state(path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    r = fab_cost_estimate(opened, {"quantity": 7, "mfr": "pcbway"})

    assert file_state(path) == before
    assert list(tmp_path.iterdir()) == []
    assert r["ok"], r
    assert r["quote"] is False and r["snapshot"]["id"]
    assert r["quantity"] == 7 and r["manufacturer"]["used"] == "pcbway"
    # R1, R2 and R3 of the fixture.
    assert r["components"]["total_parts"] == 3, r["components"]
    assert r["pricing"]["sources"] == {"estimated": 2}
