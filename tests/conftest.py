"""Shared fixtures: a fake IPC backend and the ``live_kicad`` opt-in.

The fake stands in for :class:`openkonnect.backend.KipyBackend` and raises the
real ``kipy`` exception types with real ``ApiStatusCode`` values, so the
session layer's error mapping is exercised as it would be against KiCad.

The ``--live`` opt-in for ``live_kicad`` tests lives in ``tests/live_opt_in.py``.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest
from kipy.errors import ApiError
from kipy.errors import ConnectionError as KipyConnectionError
from kipy.proto.common import ApiStatusCode

from openkonnect.backend import BoardRef
from openkonnect.session import Session, SessionConfig

from .live_opt_in import pytest_addoption, pytest_collection_modifyitems

__all__ = ["pytest_addoption", "pytest_collection_modifyitems"]

pytest_plugins = ["pytester"]

SOCKET = "ipc:///tmp/kicad/api.sock"


def busy() -> ApiError:
    return ApiError("KiCad is busy", code=ApiStatusCode.AS_BUSY)


def token_mismatch() -> ApiError:
    return ApiError("token mismatch", code=ApiStatusCode.AS_TOKEN_MISMATCH)


def refused() -> KipyConnectionError:
    return KipyConnectionError("Failed to connect to KiCad: Connection refused")


def timed_out() -> KipyConnectionError:
    return KipyConnectionError("Error receiving reply from KiCad: Timed out")


CANNED_BOARD = {
    "title_block": {"title": "Fixture", "date": "2026-10-27", "revision": "A", "company": ""},
    "copper_layers": 2,
    "enabled_layers": 9,
    "footprints": 3,
    "nets": 4,
    "track_segments": 5,
    "track_arcs": 1,
    "vias": 2,
    "zones": 2,
    "rule_areas": 1,
    "edge_cuts_shapes": 4,
    "outline_nm": {
        "x0_nm": 100_000_000,
        "y0_nm": 50_000_000,
        "x1_nm": 130_000_000,
        "y1_nm": 70_000_000,
    },
}


class FakeBackend:
    """Scriptable fake. ``script`` maps an operation name to a list of steps.

    Each step is a value to return, an exception to raise, or a callable to run.
    The last step repeats once the list is exhausted.
    """

    def __init__(self, socket: str = SOCKET, token: str | None = "tok-1", **script: Any) -> None:
        self.socket = socket
        self.token = token
        self.calls: list[str] = []
        self.closed = False
        self.script: dict[str, list[Any]] = {
            "ping": [None],
            "kicad_version": ["10.0.7"],
            "open_boards": [[]],
            "board_data": [CANNED_BOARD],
        }
        for k, v in script.items():
            self.script[k] = v if isinstance(v, list) else [v]

    def _step(self, name: str, *args: Any) -> Any:
        self.calls.append(name)
        steps = self.script[name]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return step(*args)
        return step

    def ping(self) -> None:
        self._step("ping")

    def kicad_version(self) -> str:
        return self._step("kicad_version")

    def instance_token(self) -> str | None:
        return self.token

    def open_boards(self) -> list[BoardRef]:
        return self._step("open_boards")

    def board_data(self, ref: BoardRef) -> dict[str, Any]:
        return self._step("board_data", ref)

    def close(self) -> None:
        self.closed = True


def board_ref(project_dir: str = "/proj", name: str = "demo") -> BoardRef:
    return BoardRef(
        path=os.path.join(project_dir, f"{name}.kicad_pcb"),
        file_name=f"{name}.kicad_pcb",
        project_dir=project_dir,
        project_name=name,
    )


def make_session(
    backend: FakeBackend | Callable[[str, int], FakeBackend] | None = None,
    *,
    sockets: list[str] | None | Callable[[], list[str] | None] = (SOCKET,),
    running: bool | None = True,
    api_cfg: bool | None = True,
    sleeps: list[float] | None = None,
    **config: Any,
) -> Session:
    backend = backend if backend is not None else FakeBackend()
    factory = (
        backend
        if callable(backend) and not isinstance(backend, FakeBackend)
        else (lambda sock, ms: backend)
    )

    def finder(_explicit: str | None) -> list[str] | None:
        s = sockets() if callable(sockets) else sockets
        return None if s is None else list(s)

    def sleep(s: float) -> None:
        if sleeps is not None:
            sleeps.append(s)
        time.sleep(min(s, 0.001))

    config.setdefault("busy_backoff_s", 0.01)
    return Session(
        SessionConfig(**config),
        backend_factory=factory,
        socket_finder=finder,
        process_probe=lambda: running,
        config_probe=lambda: api_cfg,
        sleep=sleep,
    )


FIXTURE_BOARD = os.path.join(os.path.dirname(__file__), "fixtures", "board.kicad_pcb")


def remove_kct_artifacts(board: Path) -> None:
    """Delete the ``<stem>.route.json`` record ``kct route`` writes beside ``board``.

    Only the route record: KiCad's own ``.kicad_pro``/``.kicad_prl``/``.lck``
    files belong to the open editor and are ignored by ``.gitignore`` instead.
    """
    board.with_suffix(".route.json").unlink(missing_ok=True)


@pytest.fixture
def live_session() -> Session:
    """A real session. Skips unless KiCad 10 is reachable with a board open.

    Used only by ``live_kicad`` tests, which run only with ``--live`` and never
    in CI (no KiCad there).
    """
    from openkonnect.tools.session_status import session_status

    session = Session(SessionConfig.from_env())
    status = session.run_tool(session_status)
    if not status["ok"] or not status["ipc_reachable"]:
        reason = status.get("reason") or status.get("error") or {}
        pytest.skip(f"live_kicad: KiCad not reachable ({reason.get('code', 'unknown')})")
    return session


def require_open_fixture(fixture: str, paths: Iterable[str | None]) -> str:
    """The first of ``paths`` that is a saved copy of ``fixture``, or skip.

    The one board check behind the ``live_kicad`` fixtures that need a named
    fixture board open (#216). ``paths`` are what KiCad reports for its open
    boards; a board that was never saved reports ``None`` and is ignored. A board
    matches on its basename, so a saved copy of the fixture passes too.
    """
    saved = [p for p in paths if p]
    match = [p for p in saved if os.path.basename(p) == os.path.basename(fixture)]
    if not match:
        names = [os.path.basename(p) for p in saved]
        pytest.skip(f"live_kicad: open {fixture} in KiCad (open boards: {names})")
    return match[0]


@pytest.fixture
def opened(live_session):
    """The live session, but only with the selection fixture board open.

    Used only by ``live_kicad`` tests; skips unless KiCad has
    ``tests/fixtures/selection.kicad_pcb`` open in the PCB editor.
    """
    r = live_session.run_tool(lambda s: {"boards": s.call(lambda b: b.open_boards())})
    require_open_fixture(SELECTION_BOARD, [b.path for b in r.get("boards") or []])
    return live_session


# -- a fake PCB editor with a selection (#5) --------------------------------------

SELECTION_BOARD = os.path.join(os.path.dirname(__file__), "fixtures", "selection.kicad_pcb")
ZONES_BOARD = os.path.join(os.path.dirname(__file__), "fixtures", "zones.kicad_pcb")
MM = 1_000_000
LAY02_DETAIL_KEYS = ("value", "library_id", "orientation_deg", "locked", "attributes", "fields")


def _box(x0: float, y0: float, x1: float, y1: float) -> dict[str, int]:
    return {
        "x0_nm": round(x0 * MM),
        "y0_nm": round(y0 * MM),
        "x1_nm": round(x1 * MM),
        "y1_nm": round(y1 * MM),
    }


def _pt(x: float, y: float) -> dict[str, int]:
    return {"x": round(x * MM), "y": round(y * MM)}


def _track(
    item_id: str,
    net: str | None,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    length_mm: float,
    layer: str = "F.Cu",
    width_mm: float = 0.125,
    locked: bool = False,
) -> dict[str, Any]:
    """A straight track in the backend's ``copper`` form (LAY-05)."""
    return {
        "id": item_id,
        "kind": "track",
        "net": net,
        "layer": layer,
        "width_nm": round(width_mm * MM),
        "start_nm": _pt(*start),
        "end_nm": _pt(*end),
        "length_nm": float(length_mm * MM),
        "locked": locked,
    }


def selection_board_index() -> dict[str, Any]:
    """What KiCad reports for ``tests/fixtures/selection.kicad_pcb``, in board_index form.

    Written by hand from the fixture file: three footprints of two 1 x 1.2 mm pads,
    nets VIN (R1.1, R2.1, routed by three F.Cu segments), GND (R1.2, R3.2) and SIG
    (R2.2, R3.1, unrouted); Edge.Cuts 100,50 to 140,75 (mm, file frame).
    """
    fps = []
    for n, (ref, x, y, nets) in enumerate(
        [
            ("R1", 110, 60, ("VIN", "GND")),
            ("R2", 120, 60, ("VIN", "SIG")),
            ("R3", 130, 65, ("SIG", "GND")),
        ],
        start=1,
    ):
        pads = []
        for k, (num, dx) in enumerate((("1", -1), ("2", 1))):
            px = x + dx
            pads.append(
                {
                    "id": f"pad-{ref}-{num}",
                    "kind": "pad",
                    "ref": ref,
                    "pad": num,
                    "net": nets[k],
                    "layer": None,
                    "layers": ["F.Cu", "F.Mask", "F.Paste"],
                    "shape": "rectangle",
                    "size_nm": _pt(1, 1.2),
                    "position_nm": _pt(px, y),
                    "bbox_nm": _box(px - 0.5, y - 0.6, px + 0.5, y + 0.6),
                }
            )
        fps.append(
            {
                "id": f"fp-{n}",
                "kind": "footprint",
                "ref": ref,
                "net": None,
                "layer": "F.Cu",
                "position_nm": _pt(x, y),
                "bbox_nm": _box(x - 1.5, y - 0.6, x + 1.5, y + 0.6),
                "pads": pads,
                "value": "10k",
                "library_id": "openkonnect:R_Fixture",
                "orientation_deg": 0.0,
                "locked": False,
                "attributes": {
                    "do_not_populate": False,
                    "exclude_from_bom": False,
                    "exclude_from_position_files": False,
                    "not_in_schematic": False,
                    "mounting": "smd",
                },
                "fields": {},
            }
        )
    w = 0.125
    copper = [
        {
            "id": f"trk-{i}",
            "kind": "track",
            "net": "VIN",
            "layer": "F.Cu",
            "bbox_nm": _box(min(a, c) - w, min(b, d) - w, max(a, c) + w, max(b, d) + w),
        }
        for i, (a, b, c, d) in enumerate(
            [(109, 60, 109, 57), (109, 57, 119, 57), (119, 57, 119, 60)], start=1
        )
    ]
    return {
        "footprints": fps,
        "copper": copper,
        "nets": ["VIN", "GND", "SIG"],
        "outline_nm": _box(100, 50, 140, 75),
    }


#: ``tests/fixtures/zones.kicad_pcb`` in LAY-06 form, written by hand from the
#: file, in file order and without ``id``. Three zones and nothing else on the
#: board: a locked, filled F.Cu pour on GND (priority 2, thermal reliefs, a
#: hand-written rectangular fill); an unnamed, unfilled zone on F.Cu and B.Cu
#: on VIN with no pad connections; and a rule area on F.Cu and B.Cu that keeps
#: out copper, vias and tracks but not pads or footprints.
#: ``tests/test_list_zones.py`` holds this table to what the locked kicad-tools
#: reads in the file (all but ``locked``, which it does not expose);
#: ``tests/live/test_live_list_zones.py`` holds ``list_zones`` to it, live.
ZONES_FIXTURE: list[dict[str, Any]] = [
    {
        "kind": "copper",
        "name": "GND pour",
        "net": "GND",
        "layers": ["F.Cu"],
        "priority": 2,
        "pad_connection": "thermal",
        "filled": True,
        "locked": True,
        "keepouts": None,
    },
    {
        "kind": "copper",
        "name": None,
        "net": "VIN",
        "layers": ["F.Cu", "B.Cu"],
        "priority": 0,
        "pad_connection": "none",
        "filled": False,
        "locked": False,
        "keepouts": None,
    },
    {
        "kind": "rule_area",
        "name": "antenna keepout",
        "net": None,
        "layers": ["F.Cu", "B.Cu"],
        "priority": 0,
        "pad_connection": None,
        "filled": False,
        "locked": False,
        "keepouts": {
            "copper": True,
            "vias": True,
            "tracks": True,
            "pads": False,
            "footprints": False,
        },
    },
]


class EditorFake(FakeBackend):
    """A fake PCB editor holding ``index`` (board_index form) and a selection of IDs."""

    def __init__(
        self,
        index: dict[str, Any] | None = None,
        *,
        selected: list[str] | None = None,
        undescribed: dict[str, int] | None = None,
        text: str | None = None,
        net_classes: dict[str, str] | None = None,
        **script: Any,
    ) -> None:
        script.setdefault(
            "open_boards", [[board_ref(os.path.dirname(SELECTION_BOARD), "selection")]]
        )
        super().__init__(**script)
        self.index = index if index is not None else selection_board_index()
        self.selected: list[str] = list(selected or [])
        self.undescribed = dict(undescribed or {})
        self.text = text
        #: net name -> net class name; KiCad keeps classes in the project, not the board file.
        self.net_classes = net_classes if net_classes is not None else {"VIN": "Power"}
        self.set_calls: list[list[str]] = []
        #: ``REF.PAD`` names whose net the fake cannot read (LAY-03).
        self.unreadable_nets: set[str] = set()
        #: zones in the backend's ``zones`` form (LAY-06).
        self.zone_list: list[dict[str, Any]] = [
            {
                "id": "zone-1",
                "kind": "copper",
                "name": "GND pour",
                "net": "GND",
                "layers": ["F.Cu", "B.Cu"],
                "priority": 1,
                "pad_connection": "thermal",
                "filled": True,
                "locked": False,
                "keepouts": None,
            },
            {
                "id": "zone-2",
                "kind": "rule_area",
                "name": None,
                "net": None,
                "layers": ["F.Cu"],
                "priority": 0,
                "pad_connection": None,
                "filled": False,
                "locked": True,
                "keepouts": {
                    "copper": True,
                    "vias": True,
                    "tracks": False,
                    "pads": False,
                    "footprints": False,
                },
            },
        ]
        #: active and visible layers in the backend's ``view_state`` form (SES-16).
        self.view: dict[str, Any] = {
            "active_layer": {"name": "F.Cu", "user_name": "F.Cu"},
            "visible_layers": [
                {"name": "F.Cu", "user_name": "F.Cu"},
                {"name": "Edge.Cuts", "user_name": "Edge.Cuts"},
            ],
        }
        #: the board outline in the backend's ``outline`` form (LAY-08). The default
        #: is ``tests/fixtures/selection.kicad_pcb``: one 100,50-140,75 mm gr_rect.
        self.outline_data: dict[str, Any] = {
            "shape_count": 1,
            "loops": [
                {
                    "closed": True,
                    "role": "outline",
                    "points_nm": [
                        _pt(100, 50),
                        _pt(140, 50),
                        _pt(140, 75),
                        _pt(100, 75),
                    ],
                    "source_shapes": 1,
                    "gap_nm": None,
                }
            ],
            "open_chains": [],
            "outline_nm": self.index["outline_nm"],
            "grid_origin_nm": _pt(0, 0),
            "drill_origin_nm": _pt(0, 0),
            "origins_reason": None,
            "chain_tolerance_nm": 10_000,
            "arc_step_deg": 5.0,
        }

        #: tracks, arcs and vias in the backend's ``copper`` form (LAY-05).
        #: The three VIN segments are the fixture's own route (3 + 10 + 3 = 16 mm);
        #: the arc is a quarter circle of radius 2 mm around (120, 65), so its true
        #: arc length is pi mm and its chord is 2 * sqrt(2) mm -- the two differ.
        self.copper_list: list[dict[str, Any]] = [
            _track("trk-1", "VIN", (109, 60), (109, 57), length_mm=3),
            _track("trk-2", "VIN", (109, 57), (119, 57), length_mm=10),
            _track("trk-3", "VIN", (119, 57), (119, 60), length_mm=3, locked=True),
            {
                "id": "arc-1",
                "kind": "arc",
                "net": "GND",
                "layer": "B.Cu",
                "width_nm": round(0.2 * MM),
                "start_nm": _pt(122, 65),
                "mid_nm": _pt(121.414214, 66.414214),
                "end_nm": _pt(120, 67),
                "length_nm": 3_141_592.653589793,
                "locked": False,
            },
            {
                "id": "via-1",
                "kind": "via",
                "net": "VIN",
                "layers": ["F.Cu", "B.Cu"],
                "position_nm": _pt(119, 57),
                "diameter_nm": round(0.8 * MM),
                "drill_nm": round(0.4 * MM),
                "via_type": "through",
                "locked": False,
            },
            {
                "id": "via-2",
                "kind": "via",
                "net": None,  # edge: a via KiCad reports with no net
                "layers": ["F.Cu", "In1.Cu"],
                "position_nm": _pt(115, 62),
                "diameter_nm": round(0.6 * MM),
                "drill_nm": round(0.3 * MM),
                "via_type": "blind_buried",
                "locked": True,
            },
        ]

        #: enabled layers and stackup in the backend's ``layers_and_stackup`` form
        #: (LAY-07): nm thicknesses, presence already resolved to ``None``. The
        #: stackup rows are F.SilkS (no thickness reported), F.Cu (35 um), the FR4
        #: core (1.51 mm, one sub-layer), B.Cu (35 um) and B.Mask (a soldermask row
        #: with no detail submessage, the pre-10.0.6 KiCad shape). The rows with a
        #: thickness sum to 1.58 mm.
        self.layer_stackup: dict[str, Any] = {
            "layers": [
                {"name": "B.Cu", "user_name": "B.Cu"},
                {"name": "B.Mask", "user_name": "B.Mask"},
                {"name": "B.SilkS", "user_name": "B.SilkS"},
                {"name": "Cmts.User", "user_name": "Cmts.User"},
                {"name": "Dwgs.User", "user_name": "Dwgs.User"},
                {"name": "Edge.Cuts", "user_name": "Edge.Cuts"},
                {"name": "F.Cu", "user_name": "F.Cu"},
                {"name": "F.Mask", "user_name": "F.Mask"},
                {"name": "F.SilkS", "user_name": "F.SilkS"},
            ],
            "copper_layers": 2,
            "stackup": [
                {
                    "kind": "silkscreen",
                    "layer": None,
                    "user_name": None,
                    "enabled": True,
                    "thickness_nm": None,
                    "material": None,
                    "dielectric": None,
                },
                {
                    "kind": "copper",
                    "layer": "F.Cu",
                    "user_name": "F.Cu",
                    "enabled": True,
                    "thickness_nm": 35_000,
                    "material": None,
                    "dielectric": None,
                },
                {
                    "kind": "dielectric",
                    "layer": None,
                    "user_name": None,
                    "enabled": True,
                    "thickness_nm": 1_510_000,
                    "material": "FR4",
                    "dielectric": {
                        "type": "core",
                        "sub_layers": [
                            {
                                "material": "FR4",
                                "epsilon_r": 4.6,
                                "loss_tangent": 0.02,
                                "thickness_nm": 1_510_000,
                            }
                        ],
                    },
                },
                {
                    "kind": "copper",
                    "layer": "B.Cu",
                    "user_name": "B.Cu",
                    "enabled": True,
                    "thickness_nm": 35_000,
                    "material": None,
                    "dielectric": None,
                },
                {
                    "kind": "soldermask",
                    "layer": None,
                    "user_name": None,
                    "enabled": True,
                    "thickness_nm": None,
                    "material": None,
                    "dielectric": None,
                },
            ],
        }

    def items_by_id(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for fp in self.index["footprints"]:
            out[fp["id"]] = fp
            for p in fp["pads"]:
                out[p["id"]] = p
        for c in self.index["copper"]:
            out[c["id"]] = c
        return out

    def id_of(self, name: str) -> str:
        """Session ID of a footprint ref or ``REF.PAD`` (test helper)."""
        for item in self.items_by_id().values():
            if item["kind"] == "footprint" and item["ref"] == name:
                return item["id"]
            if item["kind"] == "pad" and f"{item['ref']}.{item['pad']}" == name:
                return item["id"]
        raise KeyError(name)

    def selection(self, ref: BoardRef, kinds: list[str] | None = None) -> dict[str, Any]:
        self.calls.append("selection")
        by_id = self.items_by_id()
        items = [by_id[i] for i in self.selected if i in by_id]
        if kinds:
            items = [i for i in items if i["kind"] in kinds]
        return {
            "items": items,
            "undescribed": {} if kinds else dict(self.undescribed),
            "outline_nm": self.index["outline_nm"],
        }

    def selected_ids(self, ref: BoardRef, kinds: list[str] | None = None) -> list[str]:
        self.calls.append("selected_ids")
        by_id = self.items_by_id()
        return [
            i
            for i in self.selected
            if i and i in by_id and (not kinds or by_id[i]["kind"] in kinds)
        ]

    def board_index(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("board_index")
        return {
            "footprints": [
                {k: v for k, v in fp.items() if k not in LAY02_DETAIL_KEYS}
                for fp in self.index["footprints"]
            ],
            "copper": self.index["copper"],
            "nets": self.index["nets"],
        }

    def footprints(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("footprints")
        fps = [
            {
                **{k: v for k, v in fp.items() if k not in ("pads", "bbox_nm")},
                "pad_count": len(fp["pads"]),
            }
            for fp in self.index["footprints"]
        ]
        return {"footprints": fps, "outline_nm": self.index["outline_nm"]}

    def nets(self, ref: BoardRef, include_items: bool = False) -> dict[str, Any]:
        self.calls.append("nets")
        out = []
        for name in self.index["nets"]:
            items = [
                {k: v for k, v in it.items() if k in ("id", "kind", "ref", "pad")}
                for it in self.items_by_id().values()
                if it.get("net") == name and it["kind"] != "footprint"
            ]
            entry: dict[str, Any] = {
                "name": name,
                "net_class": self.net_classes.get(name, "Default"),
                "pad_count": sum(1 for it in items if it["kind"] == "pad"),
            }
            if include_items:
                entry["items"] = items
            out.append(entry)
        return {"nets": out}

    def zones(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("zones")
        return {"zones": [dict(z) for z in self.zone_list]}

    def layers_and_stackup(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("layers_and_stackup")
        d = self.layer_stackup
        return {
            "layers": [dict(layer) for layer in d["layers"]],
            "copper_layers": d["copper_layers"],
            "stackup": [dict(row) for row in d["stackup"]],
        }

    def view_state(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("view_state")
        return {
            "active_layer": dict(self.view["active_layer"]),
            "visible_layers": [dict(layer) for layer in self.view["visible_layers"]],
        }

    def outline(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("outline")
        return dict(self.outline_data)

    def copper(self, ref: BoardRef) -> dict[str, Any]:
        self.calls.append("copper")
        return {
            "copper": [dict(c) for c in self.copper_list],
            "outline_nm": self.index["outline_nm"],
        }

    def pads(self, ref: BoardRef, refs: list[str] | None = None) -> dict[str, Any]:
        self.calls.append("pads")
        out = []
        for fp in self.index["footprints"]:
            if refs is not None and fp["ref"] not in refs:
                continue
            for p in fp["pads"]:
                d = {k: p[k] for k in ("ref", "pad", "position_nm", "layers", "shape", "size_nm")}
                if f"{p['ref']}.{p['pad']}" in self.unreadable_nets:
                    d.update(net=None, net_state="unknown", net_reason="ApiError: net not decoded")
                elif p["net"]:
                    d.update(net=p["net"], net_state="connected")
                else:
                    d.update(net=None, net_state="unconnected")
                out.append(d)
        return {
            "footprints": [fp["ref"] for fp in self.index["footprints"]],
            "pads": out,
            "outline_nm": self.index["outline_nm"],
        }

    def set_selection(self, ref: BoardRef, ids: list[str]) -> None:
        self.calls.append("set_selection")
        self.set_calls.append(list(ids))
        known = self.items_by_id()
        self.selected = [i for i in ids if i in known]

    def board_text(self, ref: BoardRef) -> str:
        self.calls.append("board_text")
        if self.text is None:
            raise ApiError("not implemented", code=ApiStatusCode.AS_UNIMPLEMENTED)
        return self.text
