"""LAY-06 ``list_zones`` against a fake PCB editor, and the zones fixture on file.

The last section reads ``tests/fixtures/zones.kicad_pcb`` with the locked
kicad-tools and holds it to what ``tests/live/test_live_list_zones.py`` expects
from KiCad. No KiCad needed.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from kicad_tools.schema.pcb import PCB, Zone, ZoneKeepout

from openkonnect.tools.list_zones import list_zones

from .conftest import (
    ZONES_BOARD,
    ZONES_FIXTURE,
    EditorFake,
    FakeBackend,
    board_ref,
    make_session,
)


def run(backend, **kw):
    return make_session(backend).run_tool(lambda s: list_zones(s, **kw))


def by_id(r):
    return {z["id"]: z for z in r["zones"]}


def test_copper_zone_and_rule_area():
    r = run(EditorFake())
    assert r["ok"] is True, r
    assert r["count"] == 2 and "filters" not in r
    z = by_id(r)
    cu = z["zone-1"]
    assert cu["kind"] == "copper" and cu["net"] == "GND" and cu["name"] == "GND pour"
    assert cu["layers"] == ["F.Cu", "B.Cu"] and cu["priority"] == 1
    assert cu["pad_connection"] == "thermal" and cu["filled"] is True
    assert cu["keepouts"] is None  # edge: copper zone has no keepouts
    assert cu["id_scope"] == "session" and cu["no_file_reference"] is True
    ra = z["zone-2"]
    assert ra["kind"] == "rule_area" and ra["locked"] is True
    assert ra["net"] is None and ra["pad_connection"] is None and ra["name"] is None
    assert ra["keepouts"] == {
        "copper": True,
        "vias": True,
        "tracks": False,
        "pads": False,
        "footprints": False,
    }


def test_net_filter():
    r = run(EditorFake(), net="GND")
    assert [z["id"] for z in r["zones"]] == ["zone-1"]
    assert r["filters"] == {"net": "GND"}


def test_empty_net_filter_is_no_filter():
    # Characterization, provisional until #142 rules what an empty filter value
    # means: '' is the same as omitting the argument, not a name that matches
    # nothing.
    r = run(EditorFake(), net="")
    assert r["ok"] is True and r["count"] == 2
    assert "filters" not in r


def test_layer_filter():
    assert [z["id"] for z in run(EditorFake(), layer="B.Cu")["zones"]] == ["zone-1"]
    assert run(EditorFake(), layer="F.Cu")["count"] == 2


def test_empty_match_is_not_an_error():
    r = run(EditorFake(), net="NOPE")
    assert r["ok"] is True and r["count"] == 0 and r["zones"] == []
    assert run(EditorFake(), layer="In1.Cu")["zones"] == []


def test_filters_combine():
    assert run(EditorFake(), net="GND", layer="F.Cu")["count"] == 1


def test_unknown_layer_is_invalid_argument():
    fake = EditorFake()
    r = run(fake, layer="Nope.Cu")
    assert r["ok"] is False and r["error"]["code"] == "invalid_argument"
    assert "zones" not in fake.calls


def test_non_string_filter_is_invalid_argument():
    for bad in ({"net": 5}, {"layer": 5}):
        fake = EditorFake()
        r = run(fake, **bad)
        assert r["ok"] is False and r["error"]["code"] == "invalid_argument", bad
        assert "zones" not in fake.calls, bad


def test_no_document():
    r = run(FakeBackend(open_boards=[[]]))
    assert r["ok"] is False and r["error"]["code"] == "no_document"


# -- tests/fixtures/zones.kicad_pcb: the file behind the live test ----------------------
#
# ``tests/live/test_live_list_zones.py`` holds ``list_zones`` to ``ZONES_FIXTURE``
# (``tests/conftest.py``) with ``tests/fixtures/zones.kicad_pcb`` open in KiCad 10.
# That run needs a person at KiCad; this one needs only the file, so an edit to the
# fixture that would change what the live test must expect fails here first. The
# file is read the way the locked kicad-tools reads it, field by field, and what was
# read is mapped onto the LAY-06 row. ``locked`` is the one LAY-06 field kicad-tools
# 0.29.0 does not expose: a zone with ``(locked yes)`` and one without read the same
# here, so only the live test checks it.

ZONE_FIELDS = tuple(f.name for f in dataclasses.fields(Zone))

#: ``Zone`` fields after the locked 0.29.0 that are left unpinned: that release has
#: no such attribute, and ``list_zones`` reports nothing from them. Seen on upstream
#: main (0.38.0). Pin one in ``FILE_ZONES`` when a release that has it is adopted.
UNPINNED_ZONE_FIELDS = {"rule_area_contours"}

GND_POUR = "6f1d1a3e-4000-4000-8000-000000000002"
VIN_ZONE = "6f1d1a3e-4000-4000-8000-000000000003"
RULE_AREA = "6f1d1a3e-4000-4000-8000-000000000004"

FIXTURE_TEXT = Path(ZONES_BOARD).read_text(encoding="utf-8")


def _rect(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    """A rectangle given in the fixture's coordinates, as kicad-tools reports it.

    kicad-tools re-bases zone points on the board origin, the Edge.Cuts corner at
    (100, 50) mm.
    """
    return [
        (x0 - 100, y0 - 50),
        (x1 - 100, y0 - 50),
        (x1 - 100, y1 - 50),
        (x0 - 100, y1 - 50),
    ]


#: Every ``Zone`` field of kicad-tools 0.29.0 for each zone of the fixture, in file
#: order. A single-layer zone has ``layer`` set and ``layers`` empty; a multi-layer
#: zone has both. A set stands where kicad-tools releases read the file differently.
FILE_ZONES: list[dict[str, Any]] = [
    {
        "net_number": 2,
        "net_name": "GND",
        "layer": "F.Cu",
        "uuid": GND_POUR,
        "name": "GND pour",
        "layers": [],
        "keepout": None,
        "polygon": _rect(101, 51, 139, 63),
        "filled_polygons": [_rect(101, 51, 139, 63)],
        "filled_polygon_layers": ["F.Cu"],
        "priority": 2,
        "min_thickness": 0.25,
        "clearance": 0.3,
        "thermal_gap": 0.3,
        "thermal_bridge_width": 0.4,
        "connect_pads": "thermal_reliefs",
        "fill_type": "solid",
        "is_filled": True,
        "filled_areas_thickness": False,
        "file_version": 20241229,
        "parent_reference": "",
        "parent_uuid": "",
    },
    {
        "net_number": 1,
        "net_name": "VIN",
        "layer": "F.Cu",
        "uuid": VIN_ZONE,
        "name": "",
        "layers": ["F.Cu", "B.Cu"],
        "keepout": None,
        "polygon": _rect(101, 64, 119, 74),
        "filled_polygons": [],
        "filled_polygon_layers": [],
        "priority": 0,
        "min_thickness": 0.25,
        "clearance": 0.3,
        "thermal_gap": 0.3,
        "thermal_bridge_width": 0.4,
        "connect_pads": "none",
        "fill_type": "solid",
        "is_filled": False,
        "filled_areas_thickness": False,
        "file_version": 20241229,
        "parent_reference": "",
        "parent_uuid": "",
    },
    {
        "net_number": 0,
        "net_name": "",
        "layer": "F.Cu",
        "uuid": RULE_AREA,
        "name": "antenna keepout",
        "layers": ["F.Cu", "B.Cu"],
        "keepout": ZoneKeepout(
            tracks_allowed=False,
            vias_allowed=False,
            pads_allowed=True,
            copperpour_allowed=False,
            footprints_allowed=True,
        ),
        "polygon": _rect(121, 64, 139, 74),
        "filled_polygons": [],
        "filled_polygon_layers": [],
        "priority": 0,
        "min_thickness": 0.25,
        # the file says ``(clearance 0)``: kicad-tools 0.29.0 reads a falsy value as its
        # 0.2 default, later releases the 0. A set is what any release may report.
        "clearance": {0.0, 0.2},
        # the rule area has no ``(fill ...)`` block: kicad-tools' defaults
        "thermal_gap": 0.3,
        "thermal_bridge_width": 0.3,
        "connect_pads": "thermal_reliefs",
        "fill_type": "solid",
        "is_filled": False,
        "filled_areas_thickness": False,
        "file_version": 20241229,
        "parent_reference": "",
        "parent_uuid": "",
    },
]

#: How kicad-tools spells each LAY-06 ``pad_connection`` in the file.
PAD_CONNECTION = {"thermal_reliefs": "thermal", "solid": "full", "none": "none"}


def _lay06(zone: Zone) -> dict[str, Any]:
    """The LAY-06 row ``list_zones`` reports for ``zone``, read off kicad-tools' ``Zone``."""
    rule_area = zone.keepout is not None
    keepouts = None
    if rule_area:
        keepouts = {
            "copper": not zone.keepout.copperpour_allowed,
            "vias": not zone.keepout.vias_allowed,
            "tracks": not zone.keepout.tracks_allowed,
            "pads": not zone.keepout.pads_allowed,
            "footprints": not zone.keepout.footprints_allowed,
        }
    return {
        "kind": "rule_area" if rule_area else "copper",
        "name": zone.name or None,
        "net": None if rule_area else zone.net_name,
        "layers": list(zone.layers or [zone.layer]),
        "priority": zone.priority,
        "pad_connection": None if rule_area else PAD_CONNECTION.get(zone.connect_pads),
        "filled": zone.is_filled,
        "keepouts": keepouts,
    }


def _row(n: int) -> dict[str, Any]:
    """``ZONES_FIXTURE[n]`` without ``locked``, which kicad-tools does not expose."""
    return {k: v for k, v in ZONES_FIXTURE[n].items() if k != "locked"}


def fixture_problems(path: str | Path = ZONES_BOARD) -> list[str]:
    """How the zones in the board at ``path`` differ from the fixture; empty when they match."""
    parsed = PCB.load(str(path)).zones
    problems = []
    uuids = [z.uuid for z in parsed]
    if uuids != [w["uuid"] for w in FILE_ZONES]:
        problems.append(f"zone uuids {uuids}, the fixture has {[w['uuid'] for w in FILE_ZONES]}")
    by_uuid = {z.uuid: z for z in parsed}
    for n, want in enumerate(FILE_ZONES, start=1):
        zone = by_uuid.get(want["uuid"])
        label = want["name"] or f"zone {n}"
        if zone is None:
            problems.append(f"{label} is missing")
            continue
        for f, expected in want.items():
            got = getattr(zone, f, None)
            differs = (got not in expected) if isinstance(expected, set) else got != expected
            if differs:
                problems.append(f"{label}: {f} is {got!r}, the fixture has {expected!r}")
        row = _lay06(zone)
        if row != _row(n - 1):
            problems.append(f"{label}: LAY-06 row {row!r}, the fixture has {_row(n - 1)!r}")
    return problems


def test_every_zone_field_kicad_tools_exposes_is_pinned():
    # Fails on a kicad-tools bump that adds a ``Zone`` field: pin it in FILE_ZONES.
    pinned = set(FILE_ZONES[0])
    assert all(set(want) == pinned for want in FILE_ZONES)
    assert pinned <= set(ZONE_FIELDS), pinned - set(ZONE_FIELDS)
    unpinned = set(ZONE_FIELDS) - pinned
    assert unpinned <= UNPINNED_ZONE_FIELDS, unpinned - UNPINNED_ZONE_FIELDS


def test_kicad_tools_reads_the_zones_fixture_as_the_live_test_expects():
    assert fixture_problems() == []


def test_what_the_live_test_asserts_holds_for_the_fixture_rows():
    """The live test's own assertions, run on the fixture's rows through a fake editor.

    ``tests/live/test_live_list_zones.py`` needs KiCad 10, which is not here. Fed
    ``ZONES_FIXTURE`` instead, it must pass: its filter counts and its order agree
    with the table this module holds to the file. What KiCad itself reports is
    what the live run is for.
    """
    from .live.test_live_list_zones import (
        test_live_filters,
        test_live_unknown_layer_is_invalid_argument,
        test_live_zones_match_the_fixture,
    )

    rows = [dict(row, id=f"zone-{n}") for n, row in enumerate(ZONES_FIXTURE, start=1)]
    fake = EditorFake(open_boards=[[board_ref(os.path.dirname(ZONES_BOARD), "zones")]])
    fake.zone_list = rows
    session = make_session(fake)
    test_live_zones_match_the_fixture(session)
    test_live_filters(session)
    test_live_unknown_layer_is_invalid_argument(session)


def _zone_block(text: str, uuid: str) -> tuple[int, int]:
    """Where the top-level ``(zone ...)`` block holding ``uuid`` starts and ends in ``text``."""
    at = text.index(f'"{uuid}"')
    start = text.rindex("\n\t(zone\n", 0, at) + 1
    end = text.index("\n\t)\n", at) + len("\n\t)\n")
    return start, end


def _without_zone(text: str, uuid: str) -> str:
    """``text`` without the zone block holding ``uuid``."""
    start, end = _zone_block(text, uuid)
    return text[:start] + text[end:]


def _edit_zone(text: str, uuid: str, old: str, new: str) -> str:
    """``text`` with ``old`` replaced by ``new`` once, inside the zone block holding ``uuid``."""
    start, end = _zone_block(text, uuid)
    block = text[start:end]
    assert old in block, old
    return text[:start] + block.replace(old, new, 1) + text[end:]


def _drop_block(text: str, uuid: str, tag: str) -> str:
    """``text`` without the zone's child block ``(tag ...)`` (one node per line in the fixture)."""
    start, end = _zone_block(text, uuid)
    block = text[start:end]
    at = block.index(f"\n\t\t({tag}\n") + 1
    stop = block.index("\n\t\t)\n", at) + len("\n\t\t)\n")
    return text[:start] + block[:at] + block[stop:] + text[end:]


@pytest.fixture
def edited_board(tmp_path):
    """Write an edited copy of the zones fixture to a scratch board; returns its path."""

    def write(text: str) -> Path:
        board = tmp_path / "zones.kicad_pcb"
        board.write_text(text, encoding="utf-8")
        return board

    return write


@pytest.mark.parametrize(
    ("uuid", "label"),
    [(GND_POUR, "GND pour"), (VIN_ZONE, "zone 2"), (RULE_AREA, "antenna keepout")],
    ids=["GND pour", "VIN zone", "rule area"],
)
def test_a_zone_removed_from_the_fixture_is_reported(edited_board, uuid, label):
    problems = fixture_problems(edited_board(_without_zone(FIXTURE_TEXT, uuid)))
    assert problems[0].startswith("zone uuids [")
    assert f"{label} is missing" in problems


#: One edit per LAY-06 field that kicad-tools can see, and what must be reported.
MUTATIONS = [
    pytest.param(
        lambda t: _edit_zone(t, GND_POUR, '(name "GND pour")', '(name "VCC pour")'),
        "name is 'VCC pour'",
        id="name",
    ),
    pytest.param(
        lambda t: _edit_zone(t, GND_POUR, '(net_name "GND")', '(net_name "VCC")'),
        "net_name is 'VCC'",
        id="net",
    ),
    pytest.param(
        lambda t: _edit_zone(t, VIN_ZONE, '(layers "F.Cu" "B.Cu")', '(layers "B.Cu")'),
        "layers is ['B.Cu']",
        id="layers",
    ),
    pytest.param(
        lambda t: _edit_zone(t, GND_POUR, "(priority 2)", "(priority 0)"),
        "priority is 0",
        id="priority",
    ),
    pytest.param(
        lambda t: _edit_zone(t, VIN_ZONE, "(connect_pads no", "(connect_pads yes"),
        "connect_pads is 'solid'",
        id="pad_connection",
    ),
    pytest.param(
        lambda t: _edit_zone(t, GND_POUR, "(fill yes", "(fill"),
        "is_filled is False",
        id="filled",
    ),
    # kicad-tools takes ``is_filled`` from ``(fill yes)``, not from the stored fill, so
    # dropping the fill changes ``filled_polygons`` and leaves ``is_filled`` alone.
    # KiCad 10.0.8 goes the other way (its ``kicad-cli pcb drc`` stops reporting the
    # pour as isolated copper), so both fields are pinned.
    pytest.param(
        lambda t: _drop_block(t, GND_POUR, "filled_polygon"),
        "filled_polygons is []",
        id="fill polygons",
    ),
    pytest.param(
        lambda t: _edit_zone(t, RULE_AREA, "(pads allowed)", "(pads not_allowed)"),
        "pads_allowed=False",
        id="keepout flag",
    ),
    pytest.param(lambda t: _drop_block(t, RULE_AREA, "keepout"), "keepout is None", id="kind"),
]


@pytest.mark.parametrize(("mutate", "expected"), MUTATIONS)
def test_an_edited_zone_field_is_reported(edited_board, mutate: Callable[[str], str], expected):
    problems = fixture_problems(edited_board(mutate(FIXTURE_TEXT)))
    assert problems and any(expected in p for p in problems), problems
