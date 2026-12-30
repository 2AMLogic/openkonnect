"""REV-02 on a saved copy of the selection fixture open in KiCad 10.

Open only the fixture copy, save it in KiCad, then run
`uv run pytest --live tests/live/test_live_signoff_check.py -rs`.
Sign-off runs with saving disabled. If the editor cannot prove the fixture
matches the file on disk, the test skips.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.common import require_boards
from openkonnect.tools.signoff_check import find_kicad_cli, signoff_check

from ..conftest import SELECTION_BOARD, require_open_fixture

pytestmark = pytest.mark.live_kicad


def test_live_signoff_check(opened):
    if find_kicad_cli() is None:
        pytest.skip("live_kicad: kicad-cli is not installed")
    boards = opened.run_tool(lambda s: {"boards": require_boards(s)})
    assert boards["ok"], boards
    paths = [board.path for board in boards["boards"]]
    if len(paths) != 1:
        pytest.skip("live_kicad: open only the selection fixture for this test")
    path = Path(require_open_fixture(SELECTION_BOARD, paths))
    before = file_state(str(path))
    prl = path.with_suffix(".kicad_prl")
    prl_before = prl.read_bytes() if prl.exists() else None

    r = signoff_check(opened, allow_save=False)
    if not r["ok"] and r["error"]["code"] in ("document_dirty", "dirty_state_unknown"):
        pytest.skip("live_kicad: KiCad could not confirm the fixture matches its saved file")
    assert r["ok"], r
    assert r["board"]["path"] == str(path)
    assert r["editor"]["action"] == "none" and r["editor"]["editor_matches_file"] is True
    assert r["engines"]["kct"]["ran"] and r["engines"]["kicad_cli"]["ran"], r
    assert r["pcb_sha256"] == before["sha256"] == file_state(str(path))["sha256"]
    assert (prl.read_bytes() if prl.exists() else None) == prl_before
    # The fixture's SIG and GND nets are unrouted, and it has no export bundle.
    assert r["verdict"] == "fail", r
    assert r["engines"]["kicad_cli"]["counts"]["unconnected_items"] > 0
