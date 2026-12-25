"""Live test of ``select_instance`` against a real KiCad 10. Never run in CI.

Setup: start KiCad 10 with 'Enable KiCad API' on, and open
``tests/fixtures/board.kicad_pcb`` in the PCB editor. Then run
``uv run pytest --live -m live_kicad -rs``. Without a reachable KiCad this skips.
It changes nothing in KiCad.
"""

from __future__ import annotations

import pytest

from openkonnect.tools.board_summary import board_summary
from openkonnect.tools.list_instances import list_instances
from openkonnect.tools.select_instance import select_instance

from ..conftest import FIXTURE_BOARD, require_open_fixture

pytestmark = pytest.mark.live_kicad


def test_select_by_board_path_then_by_endpoint(live_session):
    instances = list_instances(live_session)["instances"]
    path = require_open_fixture(FIXTURE_BOARD, [i["board_path"] for i in instances])

    by_path = select_instance(live_session, board_path=path)
    assert by_path["ok"] is True, by_path
    assert by_path["instance"]["token"]
    assert by_path["kicad_version"].startswith("10.")

    by_endpoint = select_instance(live_session, endpoint=by_path["instance"]["socket"])
    assert by_endpoint["ok"] is True, by_endpoint
    assert by_endpoint["instance"] == by_path["instance"]

    summary = live_session.run_tool(board_summary)
    assert summary["ok"] is True, summary
    assert summary["board"]["path"] == path
