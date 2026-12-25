"""SES-16 ``view_state`` (read half) against a fake PCB editor.

The fake backend here runs the real kipy decoders (``_view_state`` and
``_layers_and_stackup``) over one board fake with real ``BoardLayer`` values, so
the tool is tested end to end with no KiCad running, and the two tools' layer
names are compared as decoded rather than as two hand-written copies.
"""

from __future__ import annotations

from typing import Any

import pytest
from kipy.board import BoardStackup
from kipy.proto.board import board_pb2
from kipy.proto.board.board_types_pb2 import BoardLayer as L
from kipy.util.board_layer import canonical_name

from openkonnect.backend import BoardRef
from openkonnect.backend_readers import _layers_and_stackup, _view_state
from openkonnect.tools.layers_and_stackup import layers_and_stackup
from openkonnect.tools.view_state import view_state

from .conftest import FakeBackend, board_ref, busy, make_session, refused, timed_out

#: A number that is in no ``BoardLayer`` this client knows.
UNKNOWN_LAYER = 4242

ENABLED = [L.BL_F_Cu, L.BL_B_Cu, L.BL_F_SilkS, L.BL_Edge_Cuts]


class LayerBoard:
    """The board calls the two decoders make; every one is logged by name."""

    def __init__(self, log: list[str], active: int, visible: list[int], names: dict[int, str]):
        self.log, self.active, self.visible, self.names = log, active, visible, names

    def get_active_layer(self) -> int:
        self.log.append("get_active_layer")
        return self.active

    def get_visible_layers(self) -> list[int]:
        self.log.append("get_visible_layers")
        return list(self.visible)

    def get_layer_name(self, layer: int) -> str:
        self.log.append("get_layer_name")
        return self.names.get(layer, canonical_name(layer))

    def get_enabled_layers(self) -> list[int]:
        self.log.append("get_enabled_layers")
        return list(ENABLED)

    def get_copper_layer_count(self) -> int:
        self.log.append("get_copper_layer_count")
        return 2

    def get_stackup(self) -> BoardStackup:
        self.log.append("get_stackup")
        return BoardStackup(board_pb2.BoardStackup())


class LayerBackend(FakeBackend):
    """A fake backend whose layer reads go through the real decoders."""

    def __init__(
        self,
        active: int = L.BL_F_Cu,
        visible: list[int] | None = None,
        names: dict[int, str] | None = None,
        **script: Any,
    ) -> None:
        script.setdefault("open_boards", [[board_ref()]])
        super().__init__(**script)
        visible = list(ENABLED) if visible is None else visible
        self.board = LayerBoard(self.calls, active, visible, names or {})

    def _board(self, ref: BoardRef) -> LayerBoard:
        return self.board

    def view_state(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("view_state")
        return _view_state(self, ref)

    def layers_and_stackup(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("layers_and_stackup")
        return _layers_and_stackup(self, ref)


def run(backend: FakeBackend, tool=view_state, **config: Any) -> dict[str, Any]:
    return make_session(backend, **config).run_tool(lambda s: tool(s))


def layer(name: str, user_name: str | None = None) -> dict[str, str]:
    return {"name": name, "user_name": user_name or name}


# -- what is reported -------------------------------------------------------------


def test_active_copper_layer():
    r = run(LayerBackend(active=L.BL_B_Cu))
    assert r["ok"] is True, r
    assert r["source"] == "live_editor"
    assert r["active_layer"] == layer("B.Cu")
    assert r["board"] == {"path": "/proj/demo.kicad_pcb"}


def test_active_technical_layer():
    r = run(LayerBackend(active=L.BL_F_SilkS))
    assert r["active_layer"] == layer("F.SilkS")


def test_renamed_layer_keeps_its_canonical_name_beside_the_users():
    r = run(LayerBackend(active=L.BL_F_Cu, names={L.BL_F_Cu: "Top Signal"}))
    assert r["active_layer"] == layer("F.Cu", "Top Signal")
    assert r["visible_layers"][0] == layer("F.Cu", "Top Signal")


def test_subset_of_visible_layers_in_kicads_order():
    r = run(LayerBackend(visible=[L.BL_Edge_Cuts, L.BL_F_Cu]))
    assert r["visible_layers"] == [layer("Edge.Cuts"), layer("F.Cu")]


def test_no_visible_layers_is_an_empty_list():
    r = run(LayerBackend(visible=[]))
    assert r["ok"] is True, r
    assert r["visible_layers"] == []
    assert r["active_layer"] == layer("F.Cu")


def test_visible_layer_that_is_not_enabled_is_still_reported():
    assert L.BL_Dwgs_User not in ENABLED
    r = run(LayerBackend(visible=[L.BL_F_Cu, L.BL_Dwgs_User]))
    assert r["visible_layers"] == [layer("F.Cu"), layer("Dwgs.User")]


def test_viewport_is_stated_as_not_reported():
    r = run(LayerBackend())
    assert r["viewport"]["reported"] is False
    assert "viewport" in r["viewport"]["reason"]


def test_unknown_layer_values_are_explicit_entries():
    r = run(LayerBackend(active=UNKNOWN_LAYER, visible=[L.BL_F_Cu, UNKNOWN_LAYER]))
    assert r["ok"] is True, r
    unknown = {"name": None, "user_name": None, "kicad_layer_value": UNKNOWN_LAYER}
    assert r["active_layer"] == unknown
    assert r["visible_layers"] == [layer("F.Cu"), unknown]


@pytest.mark.parametrize("value", [L.BL_UNKNOWN, L.BL_UNDEFINED, L.BL_UNSELECTED])
def test_placeholder_layer_values_are_not_given_a_made_up_name(value):
    r = run(LayerBackend(active=value))
    assert r["active_layer"] == {"name": None, "user_name": None, "kicad_layer_value": value}


# -- the same names as layers_and_stackup -----------------------------------------


def assert_same_names(view: dict[str, Any], stack: dict[str, Any]) -> None:
    """Every layer both tools report has the same canonical and user name in each."""
    theirs = {entry["name"]: entry["user_name"] for entry in stack["layers"]}
    by_user_name = {entry["user_name"]: entry["name"] for entry in stack["layers"]}
    for entry in [view["active_layer"], *view["visible_layers"]]:
        name, user_name = entry["name"], entry["user_name"]
        if name in theirs:
            assert user_name == theirs[name], entry
        if user_name in by_user_name:
            assert name == by_user_name[user_name], entry


def _both(names: dict[int, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    backend = LayerBackend(active=L.BL_B_Cu, names=names)
    return run(backend), run(backend, layers_and_stackup)


def test_names_equal_those_of_layers_and_stackup():
    view, stack = _both({L.BL_F_Cu: "Top Signal", L.BL_B_Cu: "Bottom", L.BL_F_SilkS: "Legend"})
    assert view["visible_layers"] == stack["layers"]  # every enabled layer is visible here
    assert view["active_layer"] in stack["layers"]
    assert_same_names(view, stack)


@pytest.mark.parametrize("key", ["name", "user_name"])
def test_negative_control_one_layer_named_differently_fails(key):
    view, stack = _both({L.BL_F_Cu: "Top Signal"})
    view["visible_layers"][0][key] = "something else"
    with pytest.raises(AssertionError):
        assert_same_names(view, stack)


# -- reads only, and the shared error behaviour -----------------------------------


def test_call_log_holds_only_reads():
    backend = LayerBackend(visible=[L.BL_F_Cu, UNKNOWN_LAYER])
    r = run(backend)
    assert r["ok"] is True, r
    assert set(backend.calls) == {
        "ping",
        "open_boards",
        "view_state",
        "get_active_layer",
        "get_visible_layers",
        "get_layer_name",
    }


def test_no_board_is_no_document():
    backend = LayerBackend(open_boards=[[]])
    r = run(backend)
    assert r["ok"] is False and r["error"]["code"] == "no_document"
    assert "view_state" not in backend.calls


def test_unsaved_board_reports_null_path():
    ref = board_ref()
    ref.path = None
    r = run(LayerBackend(open_boards=[[ref]]))
    assert r["ok"] is True and r["board"] == {"path": None}


@pytest.mark.parametrize("failure", [refused, timed_out, busy])
def test_connection_errors_match_layers_and_stackup(failure):
    def outcome(tool) -> tuple[str, bool]:
        r = run(LayerBackend(ping=failure()), tool, busy_retries=0)
        assert r["ok"] is False
        return r["error"]["code"], r["error"]["retryable"]

    assert outcome(view_state) == outcome(layers_and_stackup)


def test_kicad_not_running():
    r = make_session(LayerBackend(), sockets=[], running=False).run_tool(view_state)
    assert r["ok"] is False and r["error"]["code"] == "kicad_not_running"
