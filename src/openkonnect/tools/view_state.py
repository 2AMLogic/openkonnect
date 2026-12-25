"""SES-16 ``view_state`` (read half): the active layer and the visible layers.

Read live over IPC. Nothing is changed: setting layers (``set_view_state``) is
not built.
"""

from __future__ import annotations

from typing import Any

from ..session import Session
from .common import require_board

DESCRIPTION = (
    "Report which layer the user is working on and which layers are visible in the PCB "
    "editor, live. active_layer is one layer and visible_layers a list, each with its "
    "canonical name (e.g. 'F.Cu') and the user's name, as layers_and_stackup names them. "
    "A visible layer may be one that is not enabled on the board. A layer this client "
    "cannot name has name and user_name null and KiCad's number in kicad_layer_value. "
    "No visible layers is an empty list. The viewport (zoom, position) is not reported. "
    "Read-only: it changes nothing."
)

#: Carried in every result, so a missing viewport is not read as an empty one.
VIEWPORT_NOTE = (
    "The viewport (zoom and position) is not reported, because KiCad documents no API for it."
)


def view_state(session: Session) -> dict[str, Any]:
    ref = require_board(session)
    data = session.call(lambda b: b.view_state(ref))
    return {
        "source": "live_editor",
        "active_layer": dict(data["active_layer"]),
        "visible_layers": [dict(layer) for layer in data["visible_layers"]],
        "viewport": {"reported": False, "reason": VIEWPORT_NOTE},
        "board": {"path": ref.path},
    }
