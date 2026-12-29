"""SES-12 live: ``compare_with_disk`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture open. Run ``uv run pytest --live -m live_kicad
-rs``. The saved fixture must be the same before and after, and the temporary
directory the comparison used must be gone.
"""

from __future__ import annotations

import tempfile

import pytest

from openkonnect.board_state import file_state
from openkonnect.tools.compare_with_disk import compare_with_disk

pytestmark = pytest.mark.live_kicad


def test_live_compare_with_disk(opened, tmp_path, monkeypatch):
    board = opened.run_tool(lambda s: {"path": s.call(lambda b: b.open_boards())[0].path})
    path = board["path"]
    before = file_state(path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    r = compare_with_disk(opened)

    assert file_state(path) == before
    assert list(tmp_path.iterdir()) == []
    assert r["ok"], r
    assert r["saved_file"]["sha256"] == before["sha256"]
    # "none" would mean the live board could not be captured or diffed.
    assert r["basis"] in ("bytes", "canonical", "kct_pcb_diff"), r
    if r["differs"] is False:
        assert r["basis"] in ("bytes", "canonical")
