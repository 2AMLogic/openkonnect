"""LAY-03 ``footprint_pads`` against a fake PCB editor, plus the kipy decoding path.

The decode tests at the bottom build real ``kipy`` ``FootprintInstance`` / ``Pad`` records
(the pattern of ``tests/test_get_selection.py``) and run ``_pads`` over them on a board fake
that records every IPC request. They are not a substitute for the ``live_kicad`` tests.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kipy.board_types import FootprintInstance, Pad
from kipy.proto.board import board_types_pb2
from kipy.proto.common.types import KiCadObjectType

from openkonnect.backend_readers import _pads
from openkonnect.tools.footprint_pads import candidate_refs, footprint_pads

from .conftest import MM, SELECTION_BOARD, EditorFake, FakeBackend, board_ref, make_session


def run(backend, refs):
    return make_session(backend).run_tool(lambda s: footprint_pads(s, refs))


def fixture_pad_nets() -> dict[str, str]:
    """``REF.PAD`` -> net name, read from the fixture file's footprint and pad blocks."""
    text = Path(SELECTION_BOARD).read_text(encoding="utf-8")
    nets: dict[str, str] = {}
    for fp in re.split(r"\n\t\(footprint ", text)[1:]:
        ref = re.search(r'\(property "Reference" "([^"]+)"', fp).group(1)
        for block in re.split(r"\n\t\t\(pad ", fp)[1:]:
            num = re.match(r'"([^"]+)"', block).group(1)
            nets[f"{ref}.{num}"] = re.search(r'\(net \d+ "([^"]+)"\)', block).group(1)
    return nets


def test_nets_match_the_fixture_file_literals():
    expected = {
        "R1.1": "VIN",
        "R1.2": "GND",
        "R2.1": "VIN",
        "R2.2": "SIG",
        "R3.1": "SIG",
        "R3.2": "GND",
    }
    assert fixture_pad_nets() == expected
    r = run(EditorFake(), ["R1", "R2", "R3"])
    assert r["ok"] is True, r
    assert {p["name"]: p["net"] for p in r["pads"]} == expected
    for p in r["pads"]:
        assert p["layers"] == ["F.Cu", "F.Mask", "F.Paste"]
        assert p["net_state"] == "connected"


def test_one_footprints_pads():
    r = run(EditorFake(), ["R1"])
    assert r["count"] == 2
    p1, p2 = r["pads"]
    assert (p1["name"], p1["number"], p1["ref"]) == ("R1.1", "1", "R1")
    assert p1["position_mm"] == {"frame": "file", "x_mm": 109.0, "y_mm": 60.0}
    assert p1["position_board_mm"] == {"frame": "board", "x_mm": 9.0, "y_mm": 10.0}
    assert p2["position_mm"]["x_mm"] == 111.0
    assert p1["shape"] == "rectangle"
    assert p1["size_mm"] == {"x_mm": 1.0, "y_mm": 1.2}
    assert r["frame_offset"]["present"] is True
    assert r["frame_offset"]["x_mm"] == 100.0 and r["frame_offset"]["y_mm"] == 50.0


def test_single_ref_pad():
    r = run(EditorFake(), ["R2.2"])
    assert [p["name"] for p in r["pads"]] == ["R2.2"]
    assert r["pads"][0]["net"] == "SIG"


def test_mix_of_ref_and_ref_pad_is_deduplicated():
    r = run(EditorFake(), ["R3.2", "R1", "R1.2"])
    assert [p["name"] for p in r["pads"]] == ["R1.1", "R1.2", "R3.2"]


def test_unknown_ref_is_not_found():
    r = run(EditorFake(), ["R1", "C9"])
    assert r["ok"] is False
    assert r["error"]["code"] == "not_found"
    assert r["error"]["details"]["not_found"] == ["C9"]
    assert r["error"]["details"]["found"] == ["R1.1", "R1.2"]


def test_unknown_pad_on_known_ref_is_not_found():
    for entry in ("R1.9", "R1.", "R1.1.1"):
        r = run(EditorFake(), [entry])
        assert r["error"]["code"] == "not_found", entry
        assert r["error"]["details"]["not_found"] == [entry]


def test_unreadable_net_is_null_with_a_reason_not_unconnected():
    fake = EditorFake()
    fake.unreadable_nets = {"R1.1"}
    r = run(fake, ["R1"])
    p1, p2 = r["pads"]
    assert p1["net"] is None and p1["net_state"] == "unknown"
    assert "net_reason" in p1
    assert p2["net"] == "GND" and "net_reason" not in p2


def test_unconnected_pad_is_distinct_from_unknown():
    fake = EditorFake()
    fake.index["footprints"][0]["pads"][0]["net"] = None
    r = run(fake, ["R1.1"])
    assert r["pads"][0]["net"] is None
    assert r["pads"][0]["net_state"] == "unconnected"


def test_board_frame_is_omitted_without_an_outline():
    fake = EditorFake()
    fake.index["outline_nm"] = None
    r = run(fake, ["R1.1"])
    assert "position_board_mm" not in r["pads"][0]
    assert r["frame_offset"]["present"] is False


def test_refs_must_be_a_non_empty_list_of_strings():
    # Characterization, provisional until #142 rules what an empty filter value
    # means: '' and [] are invalid_argument here, while list_footprints answers
    # refs=[] with count 0.
    for bad in (None, [], [1], [""], "", 5):
        r = run(EditorFake(), bad)
        assert r["error"]["code"] == "invalid_argument", bad
        assert (
            r["error"]["message"] == "refs must be a non-empty list of 'REF' or 'REF.PAD' values."
        )
        assert r["error"]["details"] == {}


def test_entries_accept_a_bare_string_and_are_stripped():
    assert [p["name"] for p in run(EditorFake(), "R1.2")["pads"]] == ["R1.2"]
    assert [p["name"] for p in run(EditorFake(), [" R1.2 ", "R2 "])["pads"]] == [
        "R1.2",
        "R2.1",
        "R2.2",
    ]


def test_no_document_when_no_board_is_open():
    r = run(FakeBackend(open_boards=[[]]), ["R1"])
    assert r["ok"] is False
    assert r["error"]["code"] == "no_document"


def test_candidate_refs_cover_every_dot_split():
    assert candidate_refs(["R1.2", "U.1.3"]) == ["R1", "R1.2", "U", "U.1", "U.1.3"]


# -- the KipyBackend decode path -------------------------------------------------

SHAPE_READ = ("get_items", [KiCadObjectType.KOT_PCB_SHAPE])  # the Edge.Cuts read of the outline


def _footprint(ref: str, fp_id: str, pads: list[tuple[str, str]]) -> FootprintInstance:
    """A footprint whose definition pads are ``(kiid, number)``."""
    msg = board_types_pb2.FootprintInstance()
    msg.id.value = fp_id
    msg.reference_field.text.text.text = ref
    msg.layer = board_types_pb2.BoardLayer.BL_F_Cu
    for pad_id, number in pads:
        pad = board_types_pb2.Pad()
        pad.id.value = pad_id
        pad.number = number
        msg.definition.items.add().Pack(pad)
    return FootprintInstance(msg)


def _pad(pad_id: str, number: str, net: str, x_mm: float, y_mm: float) -> Pad:
    """A live board pad, as ``Board.get_pads`` returns it: a 1 x 1.2 mm rectangle on F.Cu."""
    msg = board_types_pb2.Pad()
    msg.id.value = pad_id
    msg.number = number
    msg.net.name = net
    msg.position.x_nm, msg.position.y_nm = round(x_mm * MM), round(y_mm * MM)
    msg.pad_stack.layers.append(board_types_pb2.BoardLayer.BL_F_Cu)
    copper = msg.pad_stack.copper_layers.add()
    copper.layer = board_types_pb2.BoardLayer.BL_F_Cu
    copper.shape = board_types_pb2.PadStackShape.PSS_RECTANGLE
    copper.size.x_nm, copper.size.y_nm = MM, 1_200_000
    return Pad(msg)


class Untouched(FootprintInstance):
    """A footprint that does not match ``refs``: its ``definition.pads`` must never be read.

    Its ``definition.shapes`` are read, for the board outline.
    """

    def __init__(self, ref: str, fp_id: str, pads: list[tuple[str, str]]) -> None:
        super().__init__(_footprint(ref, fp_id, pads).proto)

    @property
    def definition(self) -> Any:
        ref = self.reference_field.text.value

        class _Definition:
            shapes: list[Any] = []

            @property
            def pads(self) -> Any:
                raise AssertionError(f"{ref}: definition.pads was traversed")

        return _Definition()


class BoardFake:
    """The kipy ``Board`` calls ``_pads`` makes, recording each IPC request."""

    def __init__(self, footprints=(), pads=()) -> None:
        self._footprints, self._pads = list(footprints), list(pads)
        self.calls: list[Any] = []

    def get_footprints(self) -> list[Any]:
        self.calls.append("get_footprints")
        return list(self._footprints)

    def get_pads(self) -> list[Any]:
        self.calls.append("get_pads")
        return list(self._pads)

    def get_items(self, types: Any) -> list[Any]:
        self.calls.append(("get_items", list(types)))
        return []  # no Edge.Cuts shapes: the outline is None


def decode(board: BoardFake, refs: list[str] | None = None) -> dict[str, Any]:
    return _pads(SimpleNamespace(_board=lambda ref: board), board_ref(), refs)


def test_decode_filtered_refs_read_only_the_matched_footprint_and_its_live_pads():
    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1"), ("pad-r1-2", "2")))
    board = BoardFake(
        [r1, Untouched("R2", "fp-r2", (("pad-r2-1", "1"), ("pad-r2-2", "2")))],
        [
            _pad("pad-r1-1", "1", "VIN", 109.0, 60.0),
            _pad("pad-r1-2", "2", "GND", 111.0, 60.0),
            _pad("pad-r2-1", "1", "VIN", 115.0, 60.0),
            _pad("pad-r2-2", "2", "SIG", 117.0, 60.0),
        ],
    )

    data = decode(board, ["R1"])

    assert board.calls == ["get_footprints", "get_pads", SHAPE_READ]
    assert data["footprints"] == ["R1", "R2"]
    [p1, p2] = data["pads"]
    assert (p1["ref"], p1["pad"]) == ("R1", "1") and (p2["ref"], p2["pad"]) == ("R1", "2")
    assert p1["position_nm"] == {"x": 109 * MM, "y": 60 * MM}
    assert p1["net"] == "VIN" and p1["net_state"] == "connected"
    assert p1["layers"] == ["F.Cu"] and p1["shape"] == "rectangle"
    assert p1["size_nm"] == {"x": MM, "y": 1_200_000}
    assert data["outline_nm"] is None


def test_decode_a_missing_ref_skips_get_pads_but_still_reports_the_board():
    r1 = Untouched("R1", "fp-r1", (("pad-r1-1", "1"),))
    live = _pad("pad-r1-1", "1", "VIN", 109.0, 60.0)
    board = BoardFake([r1, Untouched("R2", "fp-r2", ())], [live])

    data = decode(board, ["C999"])

    assert board.calls == ["get_footprints", SHAPE_READ]
    assert data == {"footprints": ["R1", "R2"], "pads": [], "outline_nm": None}


def test_decode_a_matched_zero_pad_footprint_skips_get_pads():
    h1 = _footprint("H1", "fp-h1", ())  # a mounting hole: on the board, no pads
    board = BoardFake([Untouched("R1", "fp-r1", (("pad-r1-1", "1"),)), h1])

    data = decode(board, ["H1"])

    assert board.calls == ["get_footprints", SHAPE_READ]
    assert data == {"footprints": ["R1", "H1"], "pads": [], "outline_nm": None}


def test_decode_without_refs_returns_every_footprints_pads():
    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1"), ("pad-r1-2", "2")))
    r2 = _footprint("R2", "fp-r2", (("pad-r2-1", "1"),))
    board = BoardFake(
        [r1, r2],
        [
            _pad("pad-r1-1", "1", "VIN", 109.0, 60.0),
            _pad("pad-r2-1", "1", "VIN", 115.0, 60.0),
            _pad("pad-r1-2", "2", "GND", 111.0, 60.0),
        ],
    )

    data = decode(board)

    assert board.calls == ["get_footprints", "get_pads", SHAPE_READ]
    assert data["footprints"] == ["R1", "R2"]
    assert [(p["ref"], p["pad"]) for p in data["pads"]] == [("R1", "1"), ("R2", "1"), ("R1", "2")]
