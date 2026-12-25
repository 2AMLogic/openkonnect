"""LAY-06 live: ``list_zones`` against ``tests/fixtures/zones.kicad_pcb`` open in KiCad.

Never runs in CI. Setup: start KiCad 10 with 'Enable KiCad API' on and open
``tests/fixtures/zones.kicad_pcb`` (unmodified) in the PCB editor, then run
``uv run pytest --live -m live_kicad -rs``. Without ``--live`` it is skipped; with
``--live`` it skips when KiCad is not reachable and, when another board is open,
naming this fixture. Keep it the only board open: the tools read the first board
KiCad lists. It only reads; it never edits, selects or saves.

This is the only test that proves the zone decode reads KiCad's own objects.
``tests/test_list_zones.py`` checks the decode against ``kipy`` objects built by
hand, which cannot catch a field KiCad populates differently from the binding's
default.

**Fixture board:** ``tests/fixtures/zones.kicad_pcb``, written for this repository
and not by KiCad: a 100,50 to 140,75 mm outline and three zones, nothing else. In
file order:

- "GND pour": locked, on F.Cu, net GND, priority 2, thermal reliefs, filled with a
  hand-written rectangle;
- an unnamed zone on F.Cu and B.Cu, net VIN, priority 0, no pad connections,
  unfilled;
- "antenna keepout": a rule area on F.Cu and B.Cu that keeps out copper, vias and
  tracks, not pads or footprints.

The expected rows are ``ZONES_FIXTURE`` in ``tests/conftest.py``, which
``tests/test_list_zones.py`` holds to what kicad-tools reads in the file.

**What only this run can confirm.** The file fixes what KiCad is asked to load,
not what it reports:

- ``filled``: that a zone with a stored ``filled_polygon`` comes back filled, one
  without does not, and a rule area is not filled;
- ``pad_connection``: that the file's default ``(connect_pads (clearance ..))``
  form is ``thermal`` and ``(connect_pads no ..)`` is ``none``;
- ``locked``, which kicad-tools 0.29.0 does not expose: ``(locked yes)`` on the
  GND pour, nothing on the other two;
- that an unnamed zone comes back with ``name: null``, and the order of a
  two-layer zone's ``layers``.

**Not covered:** ``pad_connection`` values other than ``thermal`` and ``none``
(``inherited``, ``full``, ``pth_thermal``); a copper zone with no net; zone kinds
other than ``copper`` and ``rule_area``; a rule area on one layer or without a
name; a fill KiCad computed itself; and zone outlines and fill geometry, which
``list_zones`` does not report.
"""

from __future__ import annotations

import pytest

from openkonnect.tools.list_zones import list_zones

from ..conftest import ZONES_BOARD, ZONES_FIXTURE, require_open_fixture

pytestmark = pytest.mark.live_kicad

#: The fixture's zones as ``list_zones`` orders them: by name, an unnamed zone first.
SORTED_NAMES = [None, "GND pour", "antenna keepout"]


@pytest.fixture
def zones_open(live_session):
    """The live session, but only with the zones fixture open.

    Used only by ``live_kicad`` tests; skips unless KiCad has
    ``tests/fixtures/zones.kicad_pcb`` open in the PCB editor.
    """
    r = live_session.run_tool(lambda s: {"boards": s.call(lambda b: b.open_boards())})
    require_open_fixture(ZONES_BOARD, [b.path for b in r.get("boards") or []])
    return live_session


def by_name(r):
    return {z["name"]: z for z in r["zones"]}


def test_live_zones_match_the_fixture(zones_open):
    r = zones_open.run_tool(lambda s: list_zones(s))
    assert r["ok"], r
    assert r["source"] == "live_editor" and r["count"] == 3 and "filters" not in r
    assert r["board"]["path"].endswith("zones.kicad_pcb")
    assert [z["name"] for z in r["zones"]] == SORTED_NAMES
    zones = by_name(r)
    assert set(zones) == {row["name"] for row in ZONES_FIXTURE}
    for row in ZONES_FIXTURE:
        z = zones[row["name"]]
        assert {k: z[k] for k in row} == row, row["name"]
        assert z["id_scope"] == "session" and z["no_file_reference"] is True
        assert isinstance(z["id"], str) and z["id"]


def test_live_filters(zones_open):
    def run(**kw):
        return zones_open.run_tool(lambda s: list_zones(s, **kw))

    assert [z["name"] for z in run(net="GND")["zones"]] == ["GND pour"]
    r = run(net="VIN")
    assert r["count"] == 1 and r["filters"] == {"net": "VIN"}
    # a rule area has no net, so a net filter never matches one
    assert run(net="antenna keepout")["zones"] == []
    # the GND pour is on F.Cu only; the VIN zone and the rule area are on both layers
    assert run(layer="F.Cu")["count"] == 3
    assert run(layer="B.Cu")["count"] == 2
    assert run(net="GND", layer="F.Cu")["count"] == 1
    # the GND pour is not on B.Cu: an empty list, not an error
    r = run(net="GND", layer="B.Cu")
    assert r["ok"] and r["count"] == 0 and r["zones"] == []
    assert r["filters"] == {"net": "GND", "layer": "B.Cu"}
    # a net the fixture does not have, and a layer no zone is on
    assert run(net="SIG")["zones"] == []
    assert run(layer="In1.Cu")["zones"] == []


def test_live_unknown_layer_is_invalid_argument(zones_open):
    r = zones_open.run_tool(lambda s: list_zones(s, layer="F.Copper"))
    assert r["ok"] is False and r["error"]["code"] == "invalid_argument"
