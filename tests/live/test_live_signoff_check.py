"""REV-02 live: ``signoff_check`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture as the only open board, unmodified, and
``kicad-cli`` installed. Run ``uv run
pytest --live -m live_kicad -rs``. The test passes ``allow_save=True``, so KiCad
saves the fixture in its own file form; the file is put back afterwards and the
editor re-synced to it. The board file and the ``.kicad_prl`` beside it must be
the same before and after the engines run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.compare_with_disk import compare_with_disk
from openkonnect.tools.signoff_check import find_kicad_cli, signoff_check
from openkonnect.tools.sync_from_disk import sync_from_disk

from ..conftest import SELECTION_BOARD, require_open_fixture

pytestmark = pytest.mark.live_kicad


def open_paths(session) -> list[str | None]:
    r = session.run_tool(lambda s: {"boards": s.call(lambda b: b.open_boards())})
    assert r["ok"], r
    return [b.path for b in r["boards"]]


def test_live_signoff_check(opened):
    if find_kicad_cli() is None:
        pytest.skip("live_kicad: kicad-cli is not installed")
    # The test saves and then discards unsaved edits, so nothing else may be open
    # and the fixture must hold nobody's work.
    paths = open_paths(opened)
    if len(paths) != 1:
        pytest.skip("live_kicad: open only the selection fixture for this test")
    path = Path(require_open_fixture(SELECTION_BOARD, paths))
    if file_state(str(path))["sha256"] != file_state(SELECTION_BOARD)["sha256"]:
        pytest.skip("live_kicad: the open selection fixture differs from the repo copy")
    compared = compare_with_disk(opened)
    assert compared["ok"], compared
    if compared["differs"] is True:
        pytest.skip("live_kicad: the open selection fixture has unsaved edits")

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
        # Reload only if the fixture is still the one open board.
        assert open_paths(opened) == [str(path)], "open boards changed; reload skipped"
        synced = opened.run_tool(lambda s: sync_from_disk(s, "board", discard_unsaved=True))
        assert synced["ok"], synced
