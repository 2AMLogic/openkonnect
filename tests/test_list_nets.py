"""LAY-04 ``list_nets`` against a fake PCB editor, plus the kipy decoding path.

The decode tests at the bottom run the real ``KipyBackend.nets`` reader over a board fake
that records each IPC request, with real ``kipy`` pads whose position raises if read (the
pattern of ``tests/test_get_selection.py``): LAY-04 returns references, so no pad geometry
is decoded. They are not a substitute for a live run: see ``tests/live/test_live_nets.py``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from kipy.board_types import FootprintInstance, Net, Pad, Track, Via, Zone
from kipy.project_types import NetClass
from kipy.proto.board import board_types_pb2
from kipy.proto.common.types import project_settings_pb2

from openkonnect.backend import KipyBackend
from openkonnect.tools.list_nets import list_nets, version_tuple

from .conftest import SELECTION_BOARD, EditorFake, FakeBackend, board_ref, make_session


def run(backend, **kw):
    return make_session(backend).run_tool(lambda s: list_nets(s, **kw))


def by_name(r):
    return {n["name"]: n for n in r["nets"]}


def fixture_pad_counts() -> dict[str, int]:
    """Pads per net, counted from the fixture file's ``(pad ...)`` blocks."""
    text = Path(SELECTION_BOARD).read_text(encoding="utf-8")
    counts: dict[str, int] = {}
    for block in re.split(r"\n\t\t\(pad ", text)[1:]:
        m = re.search(r'\(net \d+ "([^"]+)"\)', block)
        if m:
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    return counts


def test_pad_counts_match_the_fixture_file():
    # Read off tests/fixtures/selection.kicad_pcb: R1.1 R2.1 on VIN, R1.2 R3.2 on GND,
    # R2.2 R3.1 on SIG. The fixture's three segments are copper, not pads.
    expected = {"GND": 2, "SIG": 2, "VIN": 2}
    assert fixture_pad_counts() == expected
    r = run(EditorFake())
    assert r["ok"] is True, r
    assert {n["name"]: n["pad_count"] for n in r["nets"]} == expected


def test_unfiltered_list_has_classes_and_skips_the_unnamed_net():
    fake = EditorFake()
    fake.index["nets"] = ["", *fake.index["nets"]]
    r = run(fake)
    assert r["count"] == 3
    assert [n["name"] for n in r["nets"]] == ["GND", "SIG", "VIN"]
    assert {n["name"]: n["net_class"] for n in r["nets"]} == {
        "GND": "Default",
        "SIG": "Default",
        "VIN": "Power",
    }
    assert "filters" not in r
    assert "pads" not in r["nets"][0]
    assert fake.calls.count("kicad_version") == 0


def test_pattern_filter_is_a_case_sensitive_glob():
    assert [n["name"] for n in run(EditorFake(), pattern="V*")["nets"]] == ["VIN"]
    assert [n["name"] for n in run(EditorFake(), pattern="?ND")["nets"]] == ["GND"]
    assert run(EditorFake(), pattern="vin")["nets"] == []
    r = run(EditorFake(), pattern="NOPE*")
    assert r["ok"] is True and r["count"] == 0 and r["nets"] == []
    assert r["filters"] == {"pattern": "NOPE*"}


def test_empty_pattern_is_no_filter():
    # Characterization, provisional until #142 rules what an empty filter value
    # means: '' is the same as omitting the argument, not a glob that matches
    # nothing.
    r = run(EditorFake(), pattern="")
    assert r["ok"] is True and r["count"] == 3
    assert "filters" not in r


def test_class_filter():
    r = run(EditorFake(), net_class="Power")
    assert [n["name"] for n in r["nets"]] == ["VIN"]
    assert [n["name"] for n in run(EditorFake(), net_class="Default")["nets"]] == ["GND", "SIG"]
    r = run(EditorFake(), net_class="Unknown")
    assert r["ok"] is True and r["nets"] == []


def test_filters_combine():
    assert run(EditorFake(), pattern="G*", net_class="Power")["nets"] == []
    assert [n["name"] for n in run(EditorFake(), pattern="G*", net_class="Default")["nets"]] == [
        "GND"
    ]


def test_include_items_lists_pads_and_copper_by_reference():
    r = run(EditorFake(), include_items=True)
    assert r["ok"] is True, r
    nets = by_name(r)
    assert nets["VIN"]["pads"] == ["R1.1", "R2.1"]
    assert nets["GND"]["pads"] == ["R1.2", "R3.2"]
    assert nets["SIG"]["pads"] == ["R2.2", "R3.1"]
    assert nets["GND"]["other"] == []
    assert [o["id"] for o in nets["VIN"]["other"]] == ["trk-1", "trk-2", "trk-3"]
    assert nets["VIN"]["other"][0] == {
        "kind": "track",
        "id": "trk-1",
        "id_scope": "session",
        "no_file_reference": True,
    }


def test_net_with_zero_pads():
    fake = EditorFake()
    fake.index["nets"].append("NC")
    n = by_name(run(fake, include_items=True))["NC"]
    assert n["pad_count"] == 0 and n["pads"] == [] and n["other"] == []


def test_include_items_refused_on_10_0_0_before_any_read():
    fake = EditorFake(kicad_version="10.0.0")
    r = run(fake, include_items=True)
    assert r["ok"] is False
    assert r["error"]["code"] == "unsupported_on_this_kicad"
    assert r["error"]["details"]["min_kicad"] == "10.0.1"
    assert r["error"]["details"]["flag"] == "include_items"
    assert "nets" not in fake.calls


def test_plain_list_still_works_on_10_0_0():
    r = run(EditorFake(kicad_version="10.0.0"))
    assert r["ok"] is True and r["count"] == 3


def test_include_items_allowed_on_10_0_1():
    assert run(EditorFake(kicad_version="10.0.1"), include_items=True)["ok"] is True


def test_no_document_when_no_board_is_open():
    r = run(FakeBackend())
    assert r["ok"] is False
    assert r["error"]["code"] == "no_document"


def test_bad_argument_types():
    r = run(EditorFake(), pattern=5)
    assert r["ok"] is False and r["error"]["code"] == "invalid_argument"


def test_version_tuple():
    assert version_tuple("10.0.1") == (10, 0, 1)
    assert version_tuple("10.0.1-rc1 (x86_64)") == (10, 0, 1)
    assert version_tuple("10.1") == (10, 1, 0)
    assert version_tuple("9.0.7") < (10, 0, 1)
    assert version_tuple("") is None and version_tuple(None) is None


# -- the KipyBackend decode path -------------------------------------------------

NET_READS = ["get_nets", "get_netclass_for_nets", "get_pads"]
ITEM_READS = ["get_footprints", "get_tracks", "get_vias", "get_zones"]


class NoGeometryPad(Pad):
    """A live board pad whose position must never be read: LAY-04 returns references only."""

    @property
    def position(self) -> Any:
        raise AssertionError("the nets reader read a pad's position")


def _pad(pad_id: str, number: str, net: str) -> NoGeometryPad:
    """A live board pad as ``Board.get_pads`` returns it; an empty ``pad_id`` is no KIID."""
    msg = board_types_pb2.Pad()
    msg.id.value = pad_id
    msg.number = number
    msg.net.name = net
    msg.position.x_nm, msg.position.y_nm = 110_000_000, 60_000_000
    return NoGeometryPad(msg)


def _footprint(ref: str, fp_id: str, pads: list[tuple[str, str]]) -> FootprintInstance:
    """A footprint whose definition pads are ``(kiid, number)``, the source of pad owners."""
    msg = board_types_pb2.FootprintInstance()
    msg.id.value = fp_id
    msg.reference_field.text.text.text = ref
    for pad_id, number in pads:
        pad = board_types_pb2.Pad()
        pad.id.value = pad_id
        pad.number = number
        msg.definition.items.add().Pack(pad)
    return FootprintInstance(msg)


def _copper(wrapper: type, kiid: str, net: str) -> Any:
    """A ``Track``, ``Via`` or ``Zone`` on ``net``, as the ``Board.get_*`` calls return copper."""
    item = wrapper()
    item.id.value = kiid
    item.net = Net(name=net)
    return item


def _netclass(name: str) -> NetClass:
    return NetClass(project_settings_pb2.NetClass(name=name))


class BoardFake:
    """The kipy ``Board`` calls ``KipyBackend.nets`` makes, recording each request by name."""

    def __init__(self, nets=(), classes=None, pads=(), footprints=(), tracks=(), vias=(), zones=()):
        self._nets, self._classes = list(nets), dict(classes or {})
        self._pads, self._footprints = list(pads), list(footprints)
        self._tracks, self._vias, self._zones = list(tracks), list(vias), list(zones)
        self.calls: list[str] = []

    def get_nets(self):
        self.calls.append("get_nets")
        return list(self._nets)

    def get_netclass_for_nets(self, nets):
        self.calls.append("get_netclass_for_nets")
        return dict(self._classes)

    def get_pads(self):
        self.calls.append("get_pads")
        return list(self._pads)

    def get_footprints(self):
        self.calls.append("get_footprints")
        return list(self._footprints)

    def get_tracks(self):
        self.calls.append("get_tracks")
        return list(self._tracks)

    def get_vias(self):
        self.calls.append("get_vias")
        return list(self._vias)

    def get_zones(self):
        self.calls.append("get_zones")
        return list(self._zones)


def _backend(board: BoardFake) -> KipyBackend:
    """A ``KipyBackend`` over ``board``; ``nets`` sends nothing, so there is no client."""
    backend = KipyBackend.__new__(KipyBackend)
    backend._board = lambda ref: board
    return backend


def _board() -> BoardFake:
    """VIN: two owned pads and a track, a via and a zone. GND: a pad no footprint defines, a pad
    without a KIID and a track. SIG: no class. NC: no pads. Plus an unnamed net, a pad and a
    track on no net."""
    return BoardFake(
        nets=[Net(name=n) for n in ("VIN", "", "GND", "SIG", "NC")],
        classes={
            "VIN": _netclass("Power"),
            "GND": _netclass("Default"),
            "NC": _netclass("Default"),
        },
        pads=[
            _pad("pad-r1-1", "1", "VIN"),
            _pad("pad-r1-2", "2", ""),
            _pad("pad-x", "1", "GND"),
            _pad("", "2", "GND"),
            _pad("pad-r2-1", "1", "VIN"),
            _pad("pad-r1-3", "3", "SIG"),
        ],
        footprints=[
            _footprint("R1", "fp-r1", (("pad-r1-1", "1"), ("pad-r1-2", "2"), ("pad-r1-3", "3"))),
            _footprint("R2", "fp-r2", (("pad-r2-1", "1"),)),
        ],
        tracks=[
            _copper(Track, "trk-1", "VIN"),
            _copper(Track, "trk-2", "GND"),
            _copper(Track, "trk-3", ""),
        ],
        vias=[_copper(Via, "via-1", "VIN")],
        zones=[_copper(Zone, "zn-1", "VIN")],
    )


WITHOUT_ITEMS = {
    "nets": [
        {"name": "VIN", "net_class": "Power", "pad_count": 2},
        {"name": "GND", "net_class": "Default", "pad_count": 2},
        {"name": "SIG", "net_class": None, "pad_count": 1},
        {"name": "NC", "net_class": "Default", "pad_count": 0},
    ]
}

WITH_ITEMS = {
    "nets": [
        {
            "name": "VIN",
            "net_class": "Power",
            "pad_count": 2,
            "items": [
                {"id": "pad-r1-1", "kind": "pad", "ref": "R1", "pad": "1"},
                {"id": "pad-r2-1", "kind": "pad", "ref": "R2", "pad": "1"},
                {"id": "trk-1", "kind": "track"},
                {"id": "via-1", "kind": "via"},
                {"id": "zn-1", "kind": "zone"},
            ],
        },
        {
            "name": "GND",
            "net_class": "Default",
            "pad_count": 2,
            "items": [
                {"id": "pad-x", "kind": "pad"},
                {"id": None, "kind": "pad"},
                {"id": "trk-2", "kind": "track"},
            ],
        },
        {
            "name": "SIG",
            "net_class": None,
            "pad_count": 1,
            "items": [{"id": "pad-r1-3", "kind": "pad", "ref": "R1", "pad": "3"}],
        },
        {"name": "NC", "net_class": "Default", "pad_count": 0, "items": []},
    ]
}


def test_decode_without_items_reads_nets_classes_and_pads_only(monkeypatch):
    board = _board()

    def forbidden(name):
        def fail(*args):
            raise AssertionError(f"the nets reader called Board.{name}")

        return fail

    for name in ITEM_READS:
        monkeypatch.setattr(board, name, forbidden(name))

    data = _backend(board).nets(board_ref())

    assert board.calls == NET_READS
    assert data == WITHOUT_ITEMS


def test_decode_with_items_lists_pads_then_track_via_zone_per_net():
    board = _board()

    data = _backend(board).nets(board_ref(), include_items=True)

    assert board.calls == [*NET_READS, *ITEM_READS]
    assert data == WITH_ITEMS
