"""SES-16 live: ``view_state`` against ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on, the fixture open and unmodified. Run ``uv run pytest --live
-m live_kicad -rs``. Read-only.

Which layer is active and which are visible is whatever the person at the
editor has set, so only shape and agreement with ``layers_and_stackup`` are
asserted, never particular layers.
"""

from __future__ import annotations

import pytest

from openkonnect.tools.layers_and_stackup import layers_and_stackup
from openkonnect.tools.view_state import view_state

pytestmark = pytest.mark.live_kicad


def test_live_view_state(opened):
    r = opened.run_tool(lambda s: view_state(s))
    assert r["ok"], r
    assert r["source"] == "live_editor"
    assert r["viewport"]["reported"] is False
    stack = opened.run_tool(lambda s: layers_and_stackup(s))
    assert stack["ok"], stack
    user_names = {layer["name"]: layer["user_name"] for layer in stack["layers"]}
    for layer in [r["active_layer"], *r["visible_layers"]]:
        # an unnamed layer here means the pinned client is behind this KiCad
        assert isinstance(layer["name"], str) and isinstance(layer["user_name"], str), layer
        if layer["name"] in user_names:
            assert layer["user_name"] == user_names[layer["name"]]
