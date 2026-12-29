"""REV-02 live: ``signoff_check`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture open, and ``kicad-cli`` installed. Run ``uv run
pytest --live -m live_kicad -rs``. The test passes ``allow_save=True``, so KiCad
saves the fixture in its own file form; the file is put back afterwards and the
editor re-synced to it. The board file and the ``.kicad_prl`` beside it must be
the same before and after the engines run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.signoff_check import find_kicad_cli, signoff_check
from openkonnect.tools.sync_from_disk import sync_from_disk

pytestmark = pytest.mark.live_kicad


def test_live_signoff_check(opened):
    if find_kicad_cli() is None:
        pytest.skip("live_kicad: kicad-cli is not installed")
    board = opened.run_tool(lambda s: {"path": s.call(lambda b: b.open_boards())[0].path})
    path = Path(board["path"])
    original = path.read_bytes()
    prl = path.with_suffix(".kicad_prl")
    prl_before = prl.read_bytes() if prl.exists() else None
    try:
        r = signoff_check(opened, allow_save=True)

        assert r["ok"], r
        assert r["engines"]["kct"]["ran"] and r["engines"]["kicad_cli"]["ran"], r
        assert r["pcb_sha256"] == file_state(str(path))["sha256"]
        assert (prl.read_bytes() if prl.exists() else None) == prl_before
        # The fixture's SIG and GND nets are unrouted, and it has no export bundle.
        assert r["verdict"] == "fail", r
        assert r["engines"]["kicad_cli"]["counts"]["unconnected_items"] > 0
    finally:
        path.write_bytes(original)
        synced = opened.run_tool(lambda s: sync_from_disk(s, "board", discard_unsaved=True))
        assert synced["ok"], synced
