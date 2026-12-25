"""SES-11 live: ``snapshot_board`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture open. Run ``uv run pytest --live -m live_kicad
-rs``. The snapshot goes to a temporary directory, and the saved fixture must be
the same before and after.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.snapshot_board import snapshot_board

pytestmark = pytest.mark.live_kicad


def test_live_snapshot_board(opened, tmp_path):
    board = opened.run_tool(lambda s: {"path": s.call(lambda b: b.open_boards())[0].path})
    path = board["path"]
    before = file_state(path)

    r = snapshot_board(opened, str(tmp_path))

    assert file_state(path) == before
    assert r["ok"], r
    assert r["saved_file"]["sha256"] == before["sha256"]
    snapshot = Path(r["snapshot"]["path"])
    assert snapshot.parent == tmp_path
    assert file_state(str(snapshot))["sha256"] == r["snapshot"]["sha256"]
    assert r["load_check"]["outcome"] == "ok"
