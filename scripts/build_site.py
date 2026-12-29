#!/usr/bin/env python3
"""Deterministic static site generator for https://openkonnect.2amlogic.com/.

Introspects the real FastMCP tools registered in ``src/openkonnect/server.py``
and executes ``openkonnect``'s live tool functions against a deterministic
4-layer STM32G4 motor-controller fake IPC backend to emit ``site/dist/``
(``index.html``, ``404.html``, ``assets/styles.css``, ``assets/workbench.js``,
``assets/workbench-data.json``).
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import anyio  # noqa: E402
from mcp.shared.memory import create_connected_server_and_client_session  # noqa: E402

import openkonnect  # noqa: E402
from openkonnect.backend import NM_PER_MM, BoardRef  # noqa: E402
from openkonnect.errors import IPC_PREFERENCE, ErrorCode  # noqa: E402
from openkonnect.kct import KCT_ALLOW_LIST, CommandResult  # noqa: E402
from openkonnect.server import build_server  # noqa: E402
from openkonnect.session import Session, SessionConfig  # noqa: E402
from openkonnect.tools import (  # noqa: E402
    board_outline as board_outline_mod,
)
from openkonnect.tools import (  # noqa: E402
    board_summary as board_summary_mod,
)
from openkonnect.tools import (  # noqa: E402
    compare_with_disk as compare_mod,
)
from openkonnect.tools import (  # noqa: E402
    design_rules as design_rules_mod,
)
from openkonnect.tools import (  # noqa: E402
    fab_cost_estimate as cost_mod,
)
from openkonnect.tools import (  # noqa: E402
    footprint_pads as footprint_pads_mod,
)
from openkonnect.tools import (  # noqa: E402
    get_selection as get_selection_mod,
)
from openkonnect.tools import (  # noqa: E402
    layers_and_stackup as layers_and_stackup_mod,
)
from openkonnect.tools import (  # noqa: E402
    list_copper as list_copper_mod,
)
from openkonnect.tools import (  # noqa: E402
    list_footprints as list_footprints_mod,
)
from openkonnect.tools import (  # noqa: E402
    list_instances as list_instances_mod,
)
from openkonnect.tools import (  # noqa: E402
    list_nets as list_nets_mod,
)
from openkonnect.tools import (  # noqa: E402
    list_zones as list_zones_mod,
)
from openkonnect.tools import (  # noqa: E402
    mistake_scan as mistake_scan_mod,
)
from openkonnect.tools import (  # noqa: E402
    placement_report as placement_mod,
)
from openkonnect.tools import (  # noqa: E402
    quick_check as quick_check_mod,
)
from openkonnect.tools import (  # noqa: E402
    render_board as render_mod,
)
from openkonnect.tools import (  # noqa: E402
    run_kct_handoff as handoff_mod,
)
from openkonnect.tools import (  # noqa: E402
    save_before_external_write as save_mod,
)
from openkonnect.tools import (  # noqa: E402
    select_instance as select_instance_mod,
)
from openkonnect.tools import (  # noqa: E402
    session_status as session_status_mod,
)
from openkonnect.tools import (  # noqa: E402
    show_findings as show_findings_mod,
)
from openkonnect.tools import (  # noqa: E402
    signoff_check as signoff_mod,
)
from openkonnect.tools import (  # noqa: E402
    snapshot_board as snapshot_mod,
)
from openkonnect.tools import (  # noqa: E402
    sync_from_disk as sync_mod,
)
from openkonnect.tools import (  # noqa: E402
    view_state as view_state_mod,
)

README_PATH = ROOT / "README.md"
SITE_SRC = ROOT / "site" / "src"
DEFAULT_DIST = ROOT / "site" / "dist"

CANONICAL_PROJECT_DIR = "/Users/engineer/boards/motor-ctrl"
BOARD_STEM = "stm32g4-motor-ctrl"
BOARD_FILENAME = f"{BOARD_STEM}.kicad_pcb"
CANONICAL_BOARD_PATH = f"{CANONICAL_PROJECT_DIR}/{BOARD_FILENAME}"
SOCKET_URL = "ipc:///tmp/kicad/api.sock"

README_TOOL_ROW = re.compile(r"^\|\s*`([a-z_]+)`\s*\|\s*([A-Z]{3}-\d{2})\s*\|\s*(.+?)\s*\|$", re.M)


def _nm(mm_val: float) -> int:
    return round(mm_val * NM_PER_MM)


def _pt_nm(x_mm: float, y_mm: float) -> dict[str, int]:
    return {"x": _nm(x_mm), "y": _nm(y_mm)}


def _box_nm(x0: float, y0: float, x1: float, y1: float) -> dict[str, int]:
    return {
        "x0_nm": _nm(x0),
        "y0_nm": _nm(y0),
        "x1_nm": _nm(x1),
        "y1_nm": _nm(y1),
    }


# -- 1. Introspect Registered MCP Server -------------------------------------


def introspect_registered_tools() -> list[dict[str, Any]]:
    """Query FastMCP over an in-memory MCP client session for exact wire schemas."""

    async def _fetch() -> Any:
        dummy_session = Session(
            SessionConfig(),
            socket_finder=lambda _: [],
            process_probe=lambda: False,
            config_probe=lambda: False,
        )
        server = build_server(dummy_session)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.list_tools()

    listed = anyio.run(_fetch)
    readme_rows = {
        name: (spec_id, summary)
        for name, spec_id, summary in README_TOOL_ROW.findall(
            README_PATH.read_text(encoding="utf-8")
        )
    }

    tools: list[dict[str, Any]] = []
    for t in listed.tools:
        if t.name not in readme_rows:
            raise RuntimeError(f"Registered MCP tool {t.name!r} missing from README.md tool table")
        spec_id, readme_summary = readme_rows[t.name]
        ann_raw = t.annotations.model_dump() if t.annotations else {}
        tools.append(
            {
                "name": t.name,
                "spec_id": spec_id,
                "description": (t.description or "").replace("\u2014", " - "),
                "readme_summary": readme_summary.replace("\u2014", " - "),
                "input_schema": t.inputSchema or {},
                "annotations": {
                    "readOnlyHint": bool(ann_raw.get("readOnlyHint", False)),
                    "destructiveHint": bool(ann_raw.get("destructiveHint", False)),
                    "openWorldHint": bool(ann_raw.get("openWorldHint", False)),
                },
            }
        )

    registered_names = {t["name"] for t in tools}
    if registered_names != set(readme_rows):
        diff = registered_names.symmetric_difference(readme_rows)
        raise RuntimeError(f"Registered tools and README table drifted: {sorted(diff)}")
    return tools


# -- 2. Deterministic 4-Layer MCU Board Model & Fake KiCad 10 Backend --------


def build_mcu_board_model() -> dict[str, Any]:
    """Construct a realistic 52 x 38 mm 4-layer STM32G4 BLDC/CAN-FD controller board.

    File-frame origin is (100.0, 50.0) mm; board-frame is (0.0, 0.0) -> (52.0, 38.0) mm.
    """
    ox, oy = 100.0, 50.0
    bw, bh = 52.0, 38.0
    chamfer = 2.0

    outline_pts = [
        {"x_mm": ox + chamfer, "y_mm": oy},
        {"x_mm": ox + bw - chamfer, "y_mm": oy},
        {"x_mm": ox + bw, "y_mm": oy + chamfer},
        {"x_mm": ox + bw, "y_mm": oy + bh - chamfer},
        {"x_mm": ox + bw - chamfer, "y_mm": oy + bh},
        {"x_mm": ox + chamfer, "y_mm": oy + bh},
        {"x_mm": ox, "y_mm": oy + bh - chamfer},
        {"x_mm": ox, "y_mm": oy + chamfer},
    ]

    mounting_holes = [
        {"x_mm": ox + 3.5, "y_mm": oy + 3.5, "radius_mm": 1.35, "courtyard_r_mm": 2.4},
        {"x_mm": ox + bw - 3.5, "y_mm": oy + 3.5, "radius_mm": 1.35, "courtyard_r_mm": 2.4},
        {"x_mm": ox + bw - 3.5, "y_mm": oy + bh - 3.5, "radius_mm": 1.35, "courtyard_r_mm": 2.4},
        {"x_mm": ox + 3.5, "y_mm": oy + bh - 3.5, "radius_mm": 1.35, "courtyard_r_mm": 2.4},
    ]

    fp_specs: list[dict[str, Any]] = [
        {
            "id": "fp-j1",
            "ref": "J1",
            "value": "USB-C",
            "short_label": "USB-C",
            "library_id": "Connector_USB:USB_C_Receptacle_GCT_USB4105",
            "layer": "F.Cu",
            "xb": 5.5,
            "yb": 19.0,
            "w": 6.6,
            "h": 8.8,
            "rot": 90.0,
            "locked": True,
            "mounting": "smd",
            "fields": {"MPN": "USB4105-GF-A", "Manufacturer": "GCT"},
            "pads": [
                ("A1", "GND", 3.1, -2.6, 1.1, 0.45),
                ("A4", "/VBUS_5V", 3.1, -1.5, 1.1, 0.45),
                ("A6", "/USB_D+", 3.1, -0.45, 1.1, 0.4),
                ("A7", "/USB_D-", 3.1, 0.45, 1.1, 0.4),
                ("A5", "/CC1", 3.1, 1.5, 1.1, 0.45),
                ("B12", "GND", 3.1, 2.6, 1.1, 0.45),
            ],
        },
        {
            "id": "fp-u2",
            "ref": "U2",
            "value": "TPS54302",
            "short_label": "BUCK",
            "library_id": "Package_TO_SOT_SMD:SOT-23-6",
            "layer": "F.Cu",
            "xb": 14.8,
            "yb": 9.5,
            "w": 3.2,
            "h": 3.0,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"MPN": "TPS54302DDCR", "Manufacturer": "TI"},
            "pads": [
                ("1", "GND", -1.35, -0.95, 0.8, 0.5),
                ("2", "/SW_NODE", -1.35, 0.0, 0.8, 0.5),
                ("3", "/VBUS_5V", -1.35, 0.95, 0.8, 0.5),
                ("4", "/VDD_3V3", 1.35, 0.95, 0.8, 0.5),
                ("5", "/EN_3V3", 1.35, 0.0, 0.8, 0.5),
                ("6", "/SW_NODE", 1.35, -0.95, 0.8, 0.5),
            ],
        },
        {
            "id": "fp-l1",
            "ref": "L1",
            "value": "4.7uH",
            "short_label": "4.7uH",
            "library_id": "Inductor_SMD:L_Bourns_SRN4018",
            "layer": "F.Cu",
            "xb": 22.5,
            "yb": 9.5,
            "w": 4.2,
            "h": 4.0,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"MPN": "SRN4018-4R7M"},
            "pads": [
                ("1", "/SW_NODE", -1.65, 0.0, 1.1, 2.8),
                ("2", "/VDD_3V3", 1.65, 0.0, 1.1, 2.8),
            ],
        },
        {
            "id": "fp-c1",
            "ref": "C1",
            "value": "22uF",
            "short_label": "22uF",
            "library_id": "Capacitor_SMD:C_0805_2012Metric",
            "layer": "F.Cu",
            "xb": 28.8,
            "yb": 9.5,
            "w": 2.6,
            "h": 1.8,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"Voltage": "16V"},
            "pads": [
                ("1", "/VDD_3V3", -0.95, 0.0, 0.85, 1.25),
                ("2", "GND", 0.95, 0.0, 0.85, 1.25),
            ],
        },
        {
            "id": "fp-c2",
            "ref": "C2",
            "value": "100nF",
            "short_label": "100n",
            "library_id": "Capacitor_SMD:C_0402_1005Metric",
            "layer": "F.Cu",
            "xb": 19.2,
            "yb": 16.0,
            "w": 1.9,
            "h": 1.3,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {},
            "pads": [
                ("1", "/VDD_3V3", -0.65, 0.0, 0.6, 0.7),
                ("2", "GND", 0.65, 0.0, 0.6, 0.7),
            ],
        },
        {
            "id": "fp-u1",
            "ref": "U1",
            "value": "STM32G431CBU6",
            "short_label": "STM32G4",
            "library_id": "Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm",
            "layer": "F.Cu",
            "xb": 25.5,
            "yb": 20.5,
            "w": 7.2,
            "h": 7.2,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"MPN": "STM32G431CBU6", "Manufacturer": "STMicroelectronics"},
            "pads": [
                ("1", "/VDD_3V3", -3.45, -2.0, 0.85, 0.34),
                ("11", "/USB_D+", -3.45, -0.45, 0.85, 0.34),
                ("12", "/USB_D-", -3.45, 0.45, 0.85, 0.34),
                ("18", "/OSC_IN", -1.0, 3.45, 0.34, 0.85),
                ("19", "/OSC_OUT", 1.0, 3.45, 0.34, 0.85),
                ("28", "/SWDIO", -0.8, -3.45, 0.34, 0.85),
                ("29", "/SWCLK", 0.8, -3.45, 0.34, 0.85),
                ("33", "/PWM_UH", 3.45, -1.8, 0.85, 0.34),
                ("34", "/PWM_UL", 3.45, -0.8, 0.85, 0.34),
                ("41", "/CAN_TX", 3.45, 1.1, 0.85, 0.34),
                ("42", "/CAN_RX", 3.45, 2.1, 0.85, 0.34),
                ("49", "GND", 0.0, 0.0, 3.2, 3.2),
            ],
        },
        {
            "id": "fp-y1",
            "ref": "Y1",
            "value": "8MHz",
            "short_label": "8MHz",
            "library_id": "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm",
            "layer": "F.Cu",
            "xb": 25.5,
            "yb": 30.8,
            "w": 3.4,
            "h": 2.7,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"Tolerance": "10ppm"},
            "pads": [
                ("1", "/OSC_IN", -1.1, -0.85, 0.9, 0.75),
                ("2", "GND", 1.1, -0.85, 0.9, 0.75),
                ("3", "/OSC_OUT", 1.1, 0.85, 0.9, 0.75),
                ("4", "GND", -1.1, 0.85, 0.9, 0.75),
            ],
        },
        {
            "id": "fp-u3",
            "ref": "U3",
            "value": "DRV8323RS",
            "short_label": "DRV8323",
            "library_id": "Package_DFN_QFN:VQFN-40-1EP_6x6mm_P0.5mm",
            "layer": "F.Cu",
            "xb": 39.0,
            "yb": 13.0,
            "w": 6.2,
            "h": 6.2,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"MPN": "DRV8323RSRGZR", "Manufacturer": "TI"},
            "pads": [
                ("1", "/VDD_3V3", -2.95, -1.8, 0.8, 0.34),
                ("15", "/PWM_UH", -2.95, 0.2, 0.8, 0.34),
                ("16", "/PWM_UL", -2.95, 1.2, 0.8, 0.34),
                ("28", "/PHASE_U", 2.95, 0.0, 0.8, 0.45),
                ("41", "GND", 0.0, 0.0, 2.7, 2.7),
            ],
        },
        {
            "id": "fp-u4",
            "ref": "U4",
            "value": "TCAN332G",
            "short_label": "TCAN332",
            "library_id": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
            "layer": "F.Cu",
            "xb": 38.5,
            "yb": 27.5,
            "w": 4.4,
            "h": 5.2,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"MPN": "TCAN332GDR", "Manufacturer": "TI"},
            "pads": [
                ("1", "/CAN_TX", -2.15, -1.9, 1.1, 0.55),
                ("2", "GND", -2.15, -0.63, 1.1, 0.55),
                ("3", "/VDD_3V3", -2.15, 0.63, 1.1, 0.55),
                ("4", "/CAN_RX", -2.15, 1.9, 1.1, 0.55),
                ("6", "/CAN_L", 2.15, 0.95, 1.1, 0.55),
                ("7", "/CAN_H", 2.15, -0.95, 1.1, 0.55),
            ],
        },
        {
            "id": "fp-r1",
            "ref": "R1",
            "value": "120R",
            "short_label": "120R",
            "library_id": "Resistor_SMD:R_0603_1608Metric",
            "layer": "B.Cu",
            "xb": 43.8,
            "yb": 27.5,
            "w": 1.6,
            "h": 2.6,
            "rot": 90.0,
            "locked": False,
            "mounting": "smd",
            "fields": {"Role": "CAN_Termination"},
            "pads": [
                ("1", "/CAN_H", 0.0, -0.95, 0.9, 0.75),
                ("2", "/CAN_L", 0.0, 0.95, 0.9, 0.75),
            ],
        },
        {
            "id": "fp-c3",
            "ref": "C3",
            "value": "100nF",
            "short_label": "100n",
            "library_id": "Capacitor_SMD:C_0402_1005Metric",
            "layer": "B.Cu",
            "xb": 25.5,
            "yb": 15.2,
            "w": 1.9,
            "h": 1.3,
            "rot": 0.0,
            "locked": False,
            "mounting": "smd",
            "fields": {},
            "pads": [
                ("1", "/VDD_3V3", -0.65, 0.0, 0.6, 0.7),
                ("2", "GND", 0.65, 0.0, 0.6, 0.7),
            ],
        },
        {
            "id": "fp-j2",
            "ref": "J2",
            "value": "CAN_PWR_4P",
            "short_label": "CAN/PWR",
            "library_id": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
            "layer": "F.Cu",
            "xb": 47.6,
            "yb": 23.8,
            "w": 3.4,
            "h": 10.6,
            "rot": 0.0,
            "locked": True,
            "mounting": "through_hole",
            "fields": {"Connector": "JST-GH-4P"},
            "pads": [
                ("1", "/VBUS_5V", 0.0, -3.81, 1.5, 1.5),
                ("2", "/CAN_H", 0.0, -1.27, 1.5, 1.5),
                ("3", "/CAN_L", 0.0, 1.27, 1.5, 1.5),
                ("4", "GND", 0.0, 3.81, 1.5, 1.5),
            ],
        },
    ]

    footprints_ui: list[dict[str, Any]] = []
    footprints_backend: list[dict[str, Any]] = []
    pad_coords: dict[str, tuple[float, float]] = {}

    for spec in fp_specs:
        fx = round(ox + spec["xb"], 4)
        fy = round(oy + spec["yb"], 4)
        is_back = spec["layer"] == "B.Cu"
        pad_layers = (
            ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu", "F.Mask", "B.Mask"]
            if spec["mounting"] == "through_hole"
            else (["B.Cu", "B.Mask", "B.Paste"] if is_back else ["F.Cu", "F.Mask", "F.Paste"])
        )

        pads_ui: list[dict[str, Any]] = []
        pads_backend: list[dict[str, Any]] = []
        for num, net, dx, dy, pw, ph in spec["pads"]:
            px = round(fx + dx, 4)
            py = round(fy + dy, 4)
            pname = f"{spec['ref']}.{num}"
            pad_coords[pname] = (px, py)
            pads_ui.append(
                {
                    "id": f"pad-{spec['ref']}-{num}",
                    "name": pname,
                    "pad": num,
                    "net": net,
                    "x_file_mm": px,
                    "y_file_mm": py,
                    "w_mm": pw,
                    "h_mm": ph,
                    "layers": pad_layers,
                    "shape": "circle" if spec["mounting"] == "through_hole" else "rectangle",
                }
            )
            pads_backend.append(
                {
                    "id": f"pad-{spec['ref']}-{num}",
                    "kind": "pad",
                    "ref": spec["ref"],
                    "pad": num,
                    "net": net,
                    "layer": None,
                    "layers": pad_layers,
                    "shape": "circle" if spec["mounting"] == "through_hole" else "rectangle",
                    "size_nm": _pt_nm(pw, ph),
                    "position_nm": _pt_nm(px, py),
                    "bbox_nm": _box_nm(px - pw / 2, py - ph / 2, px + pw / 2, py + ph / 2),
                }
            )

        footprints_ui.append(
            {
                "id": spec["id"],
                "ref": spec["ref"],
                "value": spec["value"],
                "short_label": spec["short_label"],
                "library_id": spec["library_id"],
                "layer": spec["layer"],
                "side": "back" if is_back else "front",
                "x_file_mm": fx,
                "y_file_mm": fy,
                "w_mm": spec["w"],
                "h_mm": spec["h"],
                "rotation_deg": spec["rot"],
                "locked": spec["locked"],
                "pads": pads_ui,
            }
        )
        footprints_backend.append(
            {
                "id": spec["id"],
                "kind": "footprint",
                "ref": spec["ref"],
                "net": None,
                "layer": spec["layer"],
                "position_nm": _pt_nm(fx, fy),
                "bbox_nm": _box_nm(
                    fx - spec["w"] / 2,
                    fy - spec["h"] / 2,
                    fx + spec["w"] / 2,
                    fy + spec["h"] / 2,
                ),
                "pads": pads_backend,
                "value": spec["value"],
                "library_id": spec["library_id"],
                "orientation_deg": spec["rot"],
                "locked": spec["locked"],
                "attributes": {
                    "do_not_populate": False,
                    "exclude_from_bom": False,
                    "exclude_from_position_files": False,
                    "not_in_schematic": False,
                    "mounting": spec["mounting"],
                },
                "fields": spec["fields"],
            }
        )

    def _seg(
        cid: str,
        net: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        layer: str = "F.Cu",
        width: float = 0.2,
        locked: bool = False,
        is_new_route: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        length = round(math.hypot(x2 - x1, y2 - y1), 4)
        ui = {
            "id": cid,
            "kind": "track",
            "net": net,
            "layer": layer,
            "width_mm": width,
            "x1_file_mm": x1,
            "y1_file_mm": y1,
            "x2_file_mm": x2,
            "y2_file_mm": y2,
            "length_mm": length,
            "locked": locked,
            "is_new_route": is_new_route,
        }
        be = {
            "id": cid,
            "kind": "track",
            "net": net,
            "layer": layer,
            "width_nm": _nm(width),
            "start_nm": _pt_nm(x1, y1),
            "end_nm": _pt_nm(x2, y2),
            "length_nm": float(_nm(length)),
            "locked": locked,
            "bbox_nm": _box_nm(
                min(x1, x2) - width,
                min(y1, y2) - width,
                max(x1, x2) + width,
                max(y1, y2) + width,
            ),
        }
        return ui, be

    def _via(
        cid: str,
        net: str,
        x: float,
        y: float,
        *,
        layers: tuple[str, str] = ("F.Cu", "B.Cu"),
        diam: float = 0.65,
        drill: float = 0.3,
        via_type: str = "through",
        is_new_route: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        ui = {
            "id": cid,
            "kind": "via",
            "net": net,
            "layers": list(layers),
            "x_file_mm": x,
            "y_file_mm": y,
            "diameter_mm": diam,
            "drill_mm": drill,
            "via_type": via_type,
            "is_new_route": is_new_route,
        }
        be = {
            "id": cid,
            "kind": "via",
            "net": net,
            "layers": list(layers),
            "position_nm": _pt_nm(x, y),
            "diameter_nm": _nm(diam),
            "drill_nm": _nm(drill),
            "via_type": via_type,
            "locked": False,
            "bbox_nm": _box_nm(x - diam / 2, y - diam / 2, x + diam / 2, y + diam / 2),
        }
        return ui, be

    # Initial routed copper (USB diff pair, VBUS/SW_NODE/3V3 power, PWM arc, CAN_TX/RX)
    j1_dp = pad_coords["J1.A6"]
    j1_dm = pad_coords["J1.A7"]
    u1_dp = pad_coords["U1.11"]
    u1_dm = pad_coords["U1.12"]
    j1_vbus = pad_coords["J1.A4"]
    u2_vin = pad_coords["U2.3"]
    u2_sw = pad_coords["U2.6"]
    l1_1 = pad_coords["L1.1"]
    l1_2 = pad_coords["L1.2"]
    c1_1 = pad_coords["C1.1"]
    u1_pwm_h = pad_coords["U1.33"]
    u3_pwm_h = pad_coords["U3.15"]
    u1_pwm_l = pad_coords["U1.34"]
    u3_pwm_l = pad_coords["U3.16"]
    u1_ctx = pad_coords["U1.41"]
    u4_ctx = pad_coords["U4.1"]
    u1_crx = pad_coords["U1.42"]
    u4_crx = pad_coords["U4.4"]

    init_pairs = [
        _seg("trk-usb-dp-1", "/USB_D+", j1_dp[0], j1_dp[1], 116.0, j1_dp[1], width=0.16),
        _seg("trk-usb-dp-2", "/USB_D+", 116.0, j1_dp[1], 117.5, u1_dp[1], width=0.16),
        _seg("trk-usb-dp-3", "/USB_D+", 117.5, u1_dp[1], u1_dp[0], u1_dp[1], width=0.16),
        _seg("trk-usb-dm-1", "/USB_D-", j1_dm[0], j1_dm[1], 115.35, j1_dm[1], width=0.16),
        _seg("trk-usb-dm-2", "/USB_D-", 115.35, j1_dm[1], 116.85, u1_dm[1], width=0.16),
        _seg("trk-usb-dm-3", "/USB_D-", 116.85, u1_dm[1], u1_dm[0], u1_dm[1], width=0.16),
        _seg("trk-vbus-1", "/VBUS_5V", j1_vbus[0], j1_vbus[1], 111.0, 67.5, width=0.45),
        _seg("trk-vbus-2", "/VBUS_5V", 111.0, 67.5, 111.0, u2_vin[1], width=0.45),
        _seg("trk-vbus-3", "/VBUS_5V", 111.0, u2_vin[1], u2_vin[0], u2_vin[1], width=0.45),
        _seg("trk-sw-1", "/SW_NODE", u2_sw[0], u2_sw[1], 118.5, u2_sw[1], width=0.5),
        _seg("trk-sw-2", "/SW_NODE", 118.5, u2_sw[1], 119.45, l1_1[1], width=0.5),
        _seg("trk-sw-3", "/SW_NODE", 119.45, l1_1[1], l1_1[0], l1_1[1], width=0.5),
        _seg("trk-3v3-1", "/VDD_3V3", l1_2[0], l1_2[1], c1_1[0], c1_1[1], width=0.45),
        _seg("trk-pwmh-1", "/PWM_UH", u1_pwm_h[0], u1_pwm_h[1], 129.8, u1_pwm_h[1], width=0.2),
        _seg("trk-pwmh-2", "/PWM_UH", 129.8, u1_pwm_h[1], 135.3, u3_pwm_h[1], width=0.2),
        _seg("trk-pwmh-3", "/PWM_UH", 135.3, u3_pwm_h[1], u3_pwm_h[0], u3_pwm_h[1], width=0.2),
        _seg("trk-pwml-1", "/PWM_UL", u1_pwm_l[0], u1_pwm_l[1], 130.2, u1_pwm_l[1], width=0.2),
        _seg("trk-pwml-2", "/PWM_UL", 130.2, u1_pwm_l[1], 135.7, u3_pwm_l[1], width=0.2),
        _seg("trk-pwml-3", "/PWM_UL", 135.7, u3_pwm_l[1], u3_pwm_l[0], u3_pwm_l[1], width=0.2),
        _seg("trk-cantx-1", "/CAN_TX", u1_ctx[0], u1_ctx[1], 131.8, u1_ctx[1], width=0.2),
        _seg("trk-cantx-2", "/CAN_TX", 131.8, u1_ctx[1], 135.8, u4_ctx[1], width=0.2),
        _seg("trk-cantx-3", "/CAN_TX", 135.8, u4_ctx[1], u4_ctx[0], u4_ctx[1], width=0.2),
        _seg("trk-canrx-1", "/CAN_RX", u1_crx[0], u1_crx[1], 129.3, u1_crx[1], width=0.2),
        _seg("trk-canrx-2", "/CAN_RX", 129.3, u1_crx[1], 136.1, u4_crx[1], width=0.2),
        _seg("trk-canrx-3", "/CAN_RX", 136.1, u4_crx[1], u4_crx[0], u4_crx[1], width=0.2),
        _via("via-3v3-plane", "/VDD_3V3", 128.0, 61.8, layers=("F.Cu", "In2.Cu"), via_type="blind"),
        _via("via-gnd-u1", "GND", 125.5, 70.5, layers=("F.Cu", "B.Cu")),
        _via("via-bcu-c3", "/VDD_3V3", 124.85, 63.8, layers=("F.Cu", "B.Cu")),
        _seg("trk-bcu-c3", "/VDD_3V3", 124.85, 63.8, 124.85, 65.2, layer="B.Cu", width=0.25),
    ]

    copper_initial_ui = [p[0] for p in init_pairs]
    copper_initial_be = [p[1] for p in init_pairs]

    # Newly routed copper added when `run_kct_handoff` executes `kct route` on /CAN_H & /CAN_L
    u4_ch = pad_coords["U4.7"]
    u4_cl = pad_coords["U4.6"]
    r1_ch = pad_coords["R1.1"]
    r1_cl = pad_coords["R1.2"]
    j2_ch = pad_coords["J2.2"]
    j2_cl = pad_coords["J2.3"]

    routed_pairs = [
        _seg(
            "trk-canh-f1",
            "/CAN_H",
            u4_ch[0],
            u4_ch[1],
            142.4,
            u4_ch[1],
            layer="F.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _via("via-canh-1", "/CAN_H", 142.4, u4_ch[1], is_new_route=True),
        _seg(
            "trk-canh-b1",
            "/CAN_H",
            142.4,
            u4_ch[1],
            r1_ch[0],
            r1_ch[1],
            layer="B.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _seg(
            "trk-canh-f2",
            "/CAN_H",
            142.4,
            u4_ch[1],
            145.6,
            j2_ch[1],
            layer="F.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _seg(
            "trk-canh-f3",
            "/CAN_H",
            145.6,
            j2_ch[1],
            j2_ch[0],
            j2_ch[1],
            layer="F.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _seg(
            "trk-canl-f1",
            "/CAN_L",
            u4_cl[0],
            u4_cl[1],
            142.4,
            u4_cl[1],
            layer="F.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _via("via-canl-1", "/CAN_L", 142.4, u4_cl[1], is_new_route=True),
        _seg(
            "trk-canl-b1",
            "/CAN_L",
            142.4,
            u4_cl[1],
            r1_cl[0],
            r1_cl[1],
            layer="B.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _seg(
            "trk-canl-f2",
            "/CAN_L",
            142.4,
            u4_cl[1],
            145.6,
            j2_cl[1],
            layer="F.Cu",
            width=0.22,
            is_new_route=True,
        ),
        _seg(
            "trk-canl-f3",
            "/CAN_L",
            145.6,
            j2_cl[1],
            j2_cl[0],
            j2_cl[1],
            layer="F.Cu",
            width=0.22,
            is_new_route=True,
        ),
    ]

    copper_routed_ui = [p[0] for p in routed_pairs]
    copper_routed_be = [p[1] for p in routed_pairs]

    airwires_unrouted = [
        {
            "net": "/CAN_H",
            "from_pad": "U4.7",
            "to_pad": "R1.1",
            "x1_file_mm": u4_ch[0],
            "y1_file_mm": u4_ch[1],
            "x2_file_mm": r1_ch[0],
            "y2_file_mm": r1_ch[1],
        },
        {
            "net": "/CAN_H",
            "from_pad": "R1.1",
            "to_pad": "J2.2",
            "x1_file_mm": r1_ch[0],
            "y1_file_mm": r1_ch[1],
            "x2_file_mm": j2_ch[0],
            "y2_file_mm": j2_ch[1],
        },
        {
            "net": "/CAN_L",
            "from_pad": "U4.6",
            "to_pad": "R1.2",
            "x1_file_mm": u4_cl[0],
            "y1_file_mm": u4_cl[1],
            "x2_file_mm": r1_cl[0],
            "y2_file_mm": r1_cl[1],
        },
        {
            "net": "/CAN_L",
            "from_pad": "R1.2",
            "to_pad": "J2.3",
            "x1_file_mm": r1_cl[0],
            "y1_file_mm": r1_cl[1],
            "x2_file_mm": j2_cl[0],
            "y2_file_mm": j2_cl[1],
        },
    ]

    zones_be = [
        {
            "id": "zone-gnd-in1",
            "kind": "copper",
            "name": "GND_PLANE_IN1",
            "net": "GND",
            "layers": ["In1.Cu"],
            "priority": 2,
            "pad_connection": "thermal",
            "filled": True,
            "locked": False,
            "keepouts": None,
        },
        {
            "id": "zone-3v3-in2",
            "kind": "copper",
            "name": "VDD_3V3_PLANE_IN2",
            "net": "/VDD_3V3",
            "layers": ["In2.Cu"],
            "priority": 1,
            "pad_connection": "thermal",
            "filled": True,
            "locked": False,
            "keepouts": None,
        },
        {
            "id": "zone-keepout-l1",
            "kind": "rule_area",
            "name": "SW_NODE_INDUCTOR_KEEPOUT",
            "net": None,
            "layers": ["F.Cu", "In1.Cu"],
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

    zones_ui = [
        {
            **zones_be[2],
            "box_file_mm": {"x0": 120.2, "y0": 57.1, "x1": 124.8, "y1": 61.9},
        }
    ]

    return {
        "ui": {
            "name": BOARD_FILENAME,
            "path": CANONICAL_BOARD_PATH,
            "project_dir": CANONICAL_PROJECT_DIR,
            "frame_offset": {"x_mm": ox, "y_mm": oy},
            "width_mm": bw,
            "height_mm": bh,
            "outline_points_file_mm": outline_pts,
            "mounting_holes_file_mm": mounting_holes,
            "zones": zones_ui,
            "footprints": footprints_ui,
            "copper_initial": copper_initial_ui,
            "copper_routed_delta": copper_routed_ui,
            "airwires_unrouted": airwires_unrouted,
        },
        "backend": {
            "outline_nm": _box_nm(ox, oy, ox + bw, oy + bh),
            "outline_pts": outline_pts,
            "mounting_holes": mounting_holes,
            "footprints": footprints_backend,
            "copper_initial": copper_initial_be,
            "copper_routed_delta": copper_routed_be,
            "zones": zones_be,
            "pad_coords": pad_coords,
        },
    }


def _kicad_editor_sexpr(tag: str) -> str:
    """Valid KiCad 10.0.7 PCB S-expression matching openkonnect.kicad_text rules."""
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '\t(footprint "Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm" '
        '(version 20260206) (generator "pcbnew") (generator_version "10.0")\n'
        f'\t\t(layer "F.Cu") (at 125.5 70.5) (descr {json.dumps(tag)})\n'
        '\t\t(fp_text reference "U1" (at 0 0) (layer "F.SilkS") '
        "(effects (font (size 1 1) (thickness 0.15)))))\n"
        '\t(footprint "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm" (layer "F.Cu") (at 138.5 77.5)\n'
        '\t\t(property "Reference" "U4" (at 0 0) (layer "F.SilkS")))\n'
        '\t(gr_rect (start 100 50) (end 160 95) (layer "Edge.Cuts")))\n'
    )


def _kicad_disk_sexpr(editor_text: str) -> str:
    """How KiCad 10.0.7 writes editor_text on save (canonical token match)."""
    return editor_text.replace(
        ' (version 20260206) (generator "pcbnew") (generator_version "10.0")', ""
    ).replace(
        "(font (size 1 1) (thickness 0.15))",
        "(font\n\t\t\t(size 1 1)\n\t\t\t(thickness 0.15)\n\t\t)",
    )


class WorkbenchBackend:
    """Deterministic fake KiCad 10.0.7 IPC backend driving real openkonnect tools."""

    def __init__(
        self,
        ref: BoardRef,
        model_be: dict[str, Any],
        *,
        editor_text: str,
        selected_ids: list[str] | None = None,
    ) -> None:
        self.socket = SOCKET_URL
        self._token = "kicad10-pid48210-tok1"
        self.ref = ref
        self.model = model_be
        self.editor_text = editor_text
        self.selected: list[str] = list(selected_ids or [])
        self.routed = False

    def ping(self) -> None:
        return None

    def kicad_version(self) -> str:
        return "10.0.7"

    def instance_token(self) -> str | None:
        return self._token

    def open_boards(self) -> list[BoardRef]:
        return [self.ref]

    def close(self) -> None:
        return None

    def _active_copper(self) -> list[dict[str, Any]]:
        if self.routed:
            return self.model["copper_initial"] + self.model["copper_routed_delta"]
        return list(self.model["copper_initial"])

    def _all_nets(self) -> list[str]:
        nets: set[str] = set()
        for fp in self.model["footprints"]:
            for p in fp["pads"]:
                if p.get("net"):
                    nets.add(p["net"])
        return sorted(nets)

    def board_data(self, ref: BoardRef) -> dict[str, Any]:
        copper = self._active_copper()
        tracks = [c for c in copper if c["kind"] in ("track", "arc")]
        arcs = [c for c in copper if c["kind"] == "arc"]
        vias = [c for c in copper if c["kind"] == "via"]
        zones = self.model["zones"]
        return {
            "title_block": {
                "title": "STM32G431 BLDC & CAN-FD Motor Controller",
                "date": "2026-12-20",
                "revision": "revB",
                "company": "2AM Logic",
            },
            "copper_layers": 4,
            "enabled_layers": 13,
            "footprints": len(self.model["footprints"]),
            "nets": len(self._all_nets()),
            "track_segments": len(tracks) - len(arcs),
            "track_arcs": len(arcs),
            "vias": len(vias),
            "zones": len(zones),
            "rule_areas": sum(1 for z in zones if z["kind"] == "rule_area"),
            "edge_cuts_shapes": 12,
            "outline_nm": self.model["outline_nm"],
        }

    def outline(self, ref: BoardRef) -> dict[str, Any]:
        loops = [
            {
                "closed": True,
                "role": "outline",
                "points_nm": [_pt_nm(p["x_mm"], p["y_mm"]) for p in self.model["outline_pts"]],
                "source_shapes": 8,
                "gap_nm": None,
            }
        ]
        for mh in self.model["mounting_holes"]:
            pts = [
                _pt_nm(
                    round(mh["x_mm"] + mh["radius_mm"] * math.cos(math.radians(deg)), 4),
                    round(mh["y_mm"] + mh["radius_mm"] * math.sin(math.radians(deg)), 4),
                )
                for deg in range(0, 360, 45)
            ]
            loops.append(
                {
                    "closed": True,
                    "role": "hole",
                    "points_nm": pts,
                    "source_shapes": 1,
                    "gap_nm": None,
                }
            )
        return {
            "shape_count": 12,
            "loops": loops,
            "open_chains": [],
            "outline_nm": self.model["outline_nm"],
            "grid_origin_nm": _pt_nm(100.0, 50.0),
            "drill_origin_nm": _pt_nm(100.0, 50.0),
            "origins_reason": None,
            "chain_tolerance_nm": 10_000,
            "arc_step_deg": 5.0,
        }

    def view_state(self, ref: BoardRef) -> dict[str, Any]:
        def layer(name: str, user_name: str | None = None) -> dict[str, str]:
            return {"name": name, "user_name": user_name or name}

        inner_gnd = layer("In1.Cu", "GND.Cu")
        return {
            "active_layer": inner_gnd,
            "visible_layers": [layer("F.Cu"), inner_gnd, layer("B.Cu"), layer("Edge.Cuts")],
        }

    def layers_and_stackup(self, ref: BoardRef) -> dict[str, Any]:
        layer_names = [
            "F.Cu",
            "In1.Cu",
            "In2.Cu",
            "B.Cu",
            "F.SilkS",
            "B.SilkS",
            "F.Mask",
            "B.Mask",
            "F.Paste",
            "B.Paste",
            "Edge.Cuts",
            "F.CrtYd",
            "B.CrtYd",
        ]
        user_names = {"In1.Cu": "GND.Cu", "In2.Cu": "PWR_3V3.Cu"}
        return {
            "layers": [{"name": ln, "user_name": user_names.get(ln, ln)} for ln in layer_names],
            "copper_layers": 4,
            "stackup": [
                {
                    "kind": "soldermask",
                    "layer": "F.Mask",
                    "user_name": "F.Mask",
                    "enabled": True,
                    "thickness_nm": 10_000,
                    "material": "Liquid Photoimageable",
                    "dielectric": None,
                },
                {
                    "kind": "copper",
                    "layer": "F.Cu",
                    "user_name": "F.Cu",
                    "enabled": True,
                    "thickness_nm": 35_000,
                    "material": "Copper 1oz",
                    "dielectric": None,
                },
                {
                    "kind": "dielectric",
                    "layer": None,
                    "user_name": None,
                    "enabled": True,
                    "thickness_nm": 200_000,
                    "material": "FR4 Prepreg 7628",
                    "dielectric": {
                        "type": "prepreg",
                        "sub_layers": [
                            {
                                "material": "FR4 Prepreg 7628",
                                "epsilon_r": 4.4,
                                "loss_tangent": 0.02,
                                "thickness_nm": 200_000,
                            }
                        ],
                    },
                },
                {
                    "kind": "copper",
                    "layer": "In1.Cu",
                    "user_name": "GND.Cu",
                    "enabled": True,
                    "thickness_nm": 17_500,
                    "material": "Copper 0.5oz",
                    "dielectric": None,
                },
                {
                    "kind": "dielectric",
                    "layer": None,
                    "user_name": None,
                    "enabled": True,
                    "thickness_nm": 1_065_000,
                    "material": "FR4 Core TG150",
                    "dielectric": {
                        "type": "core",
                        "sub_layers": [
                            {
                                "material": "FR4 Core TG150",
                                "epsilon_r": 4.5,
                                "loss_tangent": 0.018,
                                "thickness_nm": 1_065_000,
                            }
                        ],
                    },
                },
                {
                    "kind": "copper",
                    "layer": "In2.Cu",
                    "user_name": "PWR_3V3.Cu",
                    "enabled": True,
                    "thickness_nm": 17_500,
                    "material": "Copper 0.5oz",
                    "dielectric": None,
                },
                {
                    "kind": "dielectric",
                    "layer": None,
                    "user_name": None,
                    "enabled": True,
                    "thickness_nm": 200_000,
                    "material": "FR4 Prepreg 7628",
                    "dielectric": {
                        "type": "prepreg",
                        "sub_layers": [
                            {
                                "material": "FR4 Prepreg 7628",
                                "epsilon_r": 4.4,
                                "loss_tangent": 0.02,
                                "thickness_nm": 200_000,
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
                    "material": "Copper 1oz",
                    "dielectric": None,
                },
                {
                    "kind": "soldermask",
                    "layer": "B.Mask",
                    "user_name": "B.Mask",
                    "enabled": True,
                    "thickness_nm": 10_000,
                    "material": "Liquid Photoimageable",
                    "dielectric": None,
                },
            ],
        }

    def footprints(self, ref: BoardRef) -> dict[str, Any]:
        fps = [
            {
                **{k: v for k, v in fp.items() if k not in ("pads", "bbox_nm")},
                "pad_count": len(fp["pads"]),
            }
            for fp in self.model["footprints"]
        ]
        return {"footprints": fps, "outline_nm": self.model["outline_nm"]}

    def pads(self, ref: BoardRef, refs: list[str] | None = None) -> dict[str, Any]:
        out = []
        for fp in self.model["footprints"]:
            if refs is not None and fp["ref"] not in refs:
                continue
            for p in fp["pads"]:
                out.append(
                    {
                        "ref": p["ref"],
                        "pad": p["pad"],
                        "position_nm": p["position_nm"],
                        "layers": p["layers"],
                        "shape": p["shape"],
                        "size_nm": p["size_nm"],
                        "net": p["net"],
                        "net_state": "connected" if p["net"] else "unconnected",
                    }
                )
        return {
            "footprints": [fp["ref"] for fp in self.model["footprints"]],
            "pads": out,
            "outline_nm": self.model["outline_nm"],
        }

    def _items_by_id(self) -> dict[str, dict[str, Any]]:
        by_id: dict[str, dict[str, Any]] = {}
        for fp in self.model["footprints"]:
            by_id[fp["id"]] = fp
            for p in fp["pads"]:
                by_id[p["id"]] = p
        for c in self._active_copper():
            by_id[c["id"]] = c
        return by_id

    def nets(self, ref: BoardRef, include_items: bool = False) -> dict[str, Any]:
        net_classes = {
            "/VBUS_5V": "Power_HV",
            "/SW_NODE": "Power_Switch",
            "/VDD_3V3": "Power_3V3",
            "GND": "Power_GND",
            "/USB_D+": "USB_Diff90",
            "/USB_D-": "USB_Diff90",
            "/CAN_H": "CAN_Diff120",
            "/CAN_L": "CAN_Diff120",
            "/PWM_UH": "GateDrive",
            "/PWM_UL": "GateDrive",
        }
        items_all = list(self._items_by_id().values())
        records = []
        for name in self._all_nets():
            on_net = [
                {k: v for k, v in it.items() if k in ("id", "kind", "ref", "pad")}
                for it in items_all
                if it.get("net") == name and it["kind"] != "footprint"
            ]
            entry: dict[str, Any] = {
                "name": name,
                "net_class": net_classes.get(name, "Default"),
                "pad_count": sum(1 for it in on_net if it["kind"] == "pad"),
            }
            if include_items:
                entry["items"] = on_net
            records.append(entry)
        return {"nets": records}

    def copper(self, ref: BoardRef) -> dict[str, Any]:
        return {
            "copper": [
                {k: v for k, v in c.items() if k != "bbox_nm"} for c in self._active_copper()
            ],
            "outline_nm": self.model["outline_nm"],
        }

    def zones(self, ref: BoardRef) -> dict[str, Any]:
        return {"zones": [dict(z) for z in self.model["zones"]]}

    def board_index(self, ref: BoardRef) -> dict[str, Any]:
        omit = ("value", "library_id", "orientation_deg", "locked", "attributes", "fields")
        return {
            "footprints": [
                {k: v for k, v in fp.items() if k not in omit} for fp in self.model["footprints"]
            ],
            "copper": self._active_copper(),
            "nets": self._all_nets(),
        }

    def selection(self, ref: BoardRef, kinds: list[str] | None = None) -> dict[str, Any]:
        by_id = self._items_by_id()
        items = [by_id[i] for i in self.selected if i in by_id]
        if kinds:
            items = [i for i in items if i["kind"] in kinds]
        return {
            "items": items,
            "undescribed": {},
            "outline_nm": self.model["outline_nm"],
        }

    def selected_ids(self, ref: BoardRef, kinds: list[str] | None = None) -> list[str]:
        by_id = self._items_by_id()
        return [i for i in self.selected if i in by_id and (not kinds or by_id[i]["kind"] in kinds)]

    def set_selection(self, ref: BoardRef, ids: list[str]) -> None:
        by_id = self._items_by_id()
        self.selected = [i for i in ids if i in by_id]

    def board_text(self, ref: BoardRef) -> str:
        return self.editor_text

    def save_board(self, ref: BoardRef) -> None:
        assert ref.path is not None
        path = Path(ref.path)
        old = path.stat() if path.exists() else None
        path.write_text(_kicad_disk_sexpr(self.editor_text), encoding="utf-8")
        if old is not None:
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 2_000_000_000))

    def revert_board(self, ref: BoardRef) -> None:
        assert ref.path is not None
        disk_text = Path(ref.path).read_text(encoding="utf-8")
        self.editor_text = disk_text
        if "routed_by_kct" in disk_text:
            self.routed = True


def _normalize(obj: Any, tmp_dir: str) -> Any:
    if isinstance(obj, str):
        return obj.replace(tmp_dir, CANONICAL_PROJECT_DIR)
    if isinstance(obj, list):
        return [_normalize(item, tmp_dir) for item in obj]
    if isinstance(obj, dict):
        return {k: _normalize(v, tmp_dir) for k, v in obj.items()}
    return obj


def _run_normalized(
    payload: dict[str, Any],
    tmp_dir: str,
    *,
    elapsed_ms: float,
    step3_duration_s: float | None = None,
) -> dict[str, Any]:
    clean = _normalize(payload, tmp_dir)
    if "meta" in clean and isinstance(clean["meta"], dict):
        clean["meta"]["elapsed_ms"] = elapsed_ms
    if step3_duration_s is not None and isinstance(clean.get("steps"), list):
        for st in clean["steps"]:
            if isinstance(st, dict) and st.get("step") == 3 and "duration_s" in st:
                st["duration_s"] = step3_duration_s
    return clean


def _write_project_rules(project_dir: Path) -> None:
    """The saved ``.kicad_pro`` and ``.kicad_dru`` that ``design_rules`` reads."""
    project = {
        "board": {
            "design_settings": {
                "rules": {
                    "min_clearance": 0.127,
                    "min_track_width": 0.127,
                    "min_via_diameter": 0.45,
                    "min_through_hole_diameter": 0.2,
                }
            }
        },
        "net_settings": {
            "classes": [
                {"name": "Default", "clearance": 0.15, "track_width": 0.2},
                {"name": "CAN", "diff_pair_width": 0.16, "diff_pair_gap": 0.15},
            ],
            "netclass_patterns": [{"netclass": "CAN", "pattern": "*CAN*"}],
        },
    }
    (project_dir / f"{BOARD_STEM}.kicad_pro").write_text(json.dumps(project), encoding="utf-8")
    (project_dir / f"{BOARD_STEM}.kicad_dru").write_text(
        '(version 1)\n(rule "Edge keepback"\n  (constraint edge_clearance (min 0.3mm)))\n',
        encoding="utf-8",
    )


def _blank_png(width: int, height: int) -> bytes:
    """A complete grayscale PNG, standing in for the renderer's output."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = zlib.compress((b"\x00" + b"\x10" * width) * height, 9)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


def _render_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
    """``kct screenshot`` for the trace: writes a blank image and reports its layers."""
    Path(argv[argv.index("-o") + 1]).write_bytes(_blank_png(1568, 980))
    layers = ["F.Cu", "B.Cu", "Edge.Cuts", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask"]
    return CommandResult(0, json.dumps({"success": True, "layers_rendered": layers}), "")


def _placement_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
    """The three kct responses for the workbench's placement trace."""
    if argv[1] == "placement":
        return CommandResult(0, "[]", "")
    if argv[1] == "optimize-placement":
        report = {
            "success": True,
            "saved": False,
            "dry_run": True,
            "scores": {"current": {"feasible": True, "total": 85.0}},
            "objective": "optimizer objective (bbox overlap area / bbox-clearance DRC)",
        }
    elif argv[1] == "detect-mistakes":
        report = {
            "schema_version": 1,
            "findings": [],
            "summary": {"errors": 0, "warnings": 0, "info": 0, "waived": 0},
            "coverage_complete": False,
            "coverage": [
                {
                    "check_name": "BypassCapDistanceCheck",
                    "category": "bypass_capacitor",
                    "rule_id": "mistake.bypass_cap_distance",
                    "status": "incomplete",
                    "reason": "no schematic found next to the PCB",
                }
            ],
        }
    else:
        raise ValueError(f"Unexpected placement command {argv[1]}")
    return CommandResult(0, json.dumps(report), "")


def _check_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
    """``kct check`` for the trace: a short report for the snapshot it was given."""

    def finding(severity: str, rule: str, message: str, refs: list[str], net: str) -> dict:
        return {
            "schema_version": 1,
            "rule_id": rule,
            "severity": severity,
            "message": message,
            "refs": refs,
            "pads": [],
            "nets": [net],
            "point": None,
            "bbox": None,
            "layer": None,
            "waived": False,
        }

    unchecked = {"state": "skipped", "reason": "no_net_class_map"}
    report = {
        "schema_version": 1,
        "pcb_sha256": hashlib.sha256(Path(argv[2]).read_bytes()).hexdigest(),
        "manufacturer": "jlcpcb",
        "verdict": "fail",
        "summary": {"errors": 1, "warnings": 0},
        "coverage": {
            "clearance": {"state": "checked", "reason": None},
            "connectivity": {"state": "checked", "reason": None},
            "match_group_length_skew": unchecked,
        },
        "meta_checks": {
            "drc": {"status": "FAILED", "detail": "1 error(s)"},
            "erc": {"status": "NOT RUN", "detail": "no schematic discovered next to PCB"},
            "lvs": {"status": "NOT RUN", "detail": "no schematic discovered; cannot compare"},
            "manifest": {"status": "NOT RUN", "detail": "no manufacturing bundle"},
        },
        "findings": [
            finding(
                "error",
                "connectivity",
                "Net '/CAN_H' is partially routed",
                ["U4", "J2"],
                "/CAN_H",
            )
        ],
    }
    return CommandResult(2, json.dumps(report), "")


def _signoff_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
    """Both ``signoff_check`` engines for the trace: clean, but no export bundle yet."""
    if argv[1] == "check":
        meta = {
            name: {"status": "PASSED", "detail": "0 error(s)"} for name in ("drc", "erc", "lvs")
        }
        meta["manifest"] = {
            "status": "NOT RUN",
            "detail": "no manufacturing bundle; run `kct export` first",
        }
        report = {
            "schema_version": 1,
            "pcb_sha256": hashlib.sha256(Path(argv[2]).read_bytes()).hexdigest(),
            "manufacturer": "jlcpcb",
            "verdict": "incomplete",
            "summary": {"errors": 0, "warnings": 0, "coverage_blocking_unknown": []},
            "coverage": {
                "clearance": {"state": "checked", "reason": None},
                "connectivity": {"state": "checked", "reason": None},
            },
            "meta_checks": {
                **meta,
                "schematic": {"path": BOARD_STEM + ".kicad_sch", "source": "--schematic"},
            },
            "findings": [],
        }
        return CommandResult(2, json.dumps(report), "")
    report = {
        "source": Path(argv[-1]).name,
        "kicad_version": "10.0.7",
        "ignored_checks": [],
        "violations": [],
        "unconnected_items": [],
    }
    Path(argv[argv.index("-o") + 1]).write_text(json.dumps(report), encoding="utf-8")
    return CommandResult(0, "", "")


def _mistake_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
    """``kct detect-mistakes`` for the trace: the category list, then one category a run."""
    if "--list-categories" in argv:
        checks = {
            "bypass_capacitor": 1,
            "crystal_oscillator": 2,
            "differential_pair": 1,
            "power_trace": 1,
            "thermal_management": 1,
            "emi_shielding": 0,
            "decoupling": 2,
            "grounding": 0,
            "via_placement": 1,
            "manufacturability": 2,
            "connectivity": 2,
            "bom_health": 1,
        }
        listing = "".join(f"\n{n}\n  {n}\n  Checks: {c}\n" for n, c in checks.items())
        return CommandResult(0, f"{listing}\nTotal categories: {len(checks)}\n", "")

    found: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    if "--category=power_trace" in argv:
        found.append(
            {
                "schema_version": 1,
                "rule_id": "mistake.power_trace_width",
                "severity": "warning",
                "message": (
                    "Power trace too narrow: Power trace on +3V3 is only 0.2mm wide. Narrow "
                    "power traces cause voltage drop and can overheat under load."
                ),
                "refs": [],
                "pads": [],
                "nets": ["+3V3"],
                "point": None,
                "bbox": None,
                "layer": None,
                "waived": False,
            }
        )
        coverage.append(
            {
                "check_name": "PowerTraceWidthCheck",
                "category": "power_trace",
                "status": "ran",
                "reason": None,
                "rule_id": "mistake.power_trace_width",
            }
        )
    report = {
        "schema_version": 1,
        "summary": {"errors": 0, "warnings": len(found), "info": 0, "waived": 0},
        "findings": found,
        "coverage": coverage,
        "coverage_complete": True,
    }
    return CommandResult(0, json.dumps(report), "")


def _cost_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
    """``kct estimate cost`` for the trace: an offline report for a few parts."""

    def item(ref: str, value: str, quantity: int, unit: float, extended: float) -> dict:
        return {
            "reference": ref,
            "value": value,
            "mpn": None,
            "lcsc": None,
            "quantity": quantity,
            "unit_cost": unit,
            "extended_cost": extended,
            "in_stock": True,
            "is_basic": False,
            "pricing_source": "estimated",
            "lookup_unavailable": False,
        }

    report = {
        "manufacturer": "jlcpcb",
        "quantity": 10,
        "currency": "USD",
        "summary": {
            "pcb_cost_per_unit": 1.87,
            "component_cost_per_unit": 0.61,
            "assembly_cost_per_unit": 1.0,
            "total_per_unit": 3.48,
            "total_for_quantity": 34.8,
        },
        "pcb": {
            "cost_per_unit": 1.87,
            "total_cost": 18.7,
            "breakdown": {"base": 2.0, "area": 4.0, "layers": 16.0, "finish": 0.0},
            "specs": {"width_mm": 50.0, "height_mm": 40.0, "layer_count": 4},
        },
        "components": {
            "cost_per_unit": 0.61,
            "total_parts": 5,
            "unique_parts": 4,
            "breakdown": {"Capacitors": 0.006, "Connectors": 0.1, "Resistors": 0.004, "ICs": 0.5},
            "items": [
                item("C12", "100n", 2, 0.003, 0.01),
                item("J2", "CAN", 1, 0.1, 0.1),
                item("R9", "120", 1, 0.004, 0.0),
                item("U4", "SN65HVD230", 1, 0.5, 0.5),
            ],
        },
        "assembly": {
            "cost_per_unit": 1.0,
            "total_cost": 10.0,
            "breakdown": {"smt": 0.34, "through_hole": 0.0, "setup": 9.5},
            "specs": {"smt_parts": 5, "through_hole_parts": 0, "double_sided": False},
        },
        "cost_drivers": ["4-layer board adds $16.00"],
        "optimization_suggestions": ["Consider 2-layer design to save $1.60/unit"],
    }
    return CommandResult(0, json.dumps(report), "")


# -- 3. Generate All 5 Realistic Multi-Step Live-Session Traces --------------


def generate_traces(model: dict[str, Any]) -> list[dict[str, Any]]:
    """Execute openkonnect's real tool implementations to build 5 session traces."""
    be_model = model["backend"]
    pad_xy = be_model["pad_coords"]

    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        patch.object(session_status_mod, "find_kct", lambda: "/usr/local/bin/kct"),
        patch.object(handoff_mod, "find_kct", lambda: "/usr/local/bin/kct"),
        patch.object(snapshot_mod, "_new_id", lambda _when: "20261225T120000Z-5f3a9c1e"),
    ):
        board_file = Path(tmp_dir) / BOARD_FILENAME
        sch_file = Path(tmp_dir) / f"{BOARD_STEM}.kicad_sch"
        sch_file.write_text('(kicad_sch (version 20260206) (generator "eeschema"))\n')

        initial_disk = _kicad_disk_sexpr(_kicad_editor_sexpr("saved_revB_baseline"))
        unsaved_editor = _kicad_editor_sexpr("unsaved_can_transceiver_placement")
        board_file.write_text(initial_disk, encoding="utf-8")
        _write_project_rules(Path(tmp_dir))

        ref = BoardRef(
            path=str(board_file),
            file_name=BOARD_FILENAME,
            project_dir=tmp_dir,
            project_name=BOARD_STEM,
        )
        backend = WorkbenchBackend(
            ref,
            be_model,
            editor_text=unsaved_editor,
            selected_ids=["fp-u4", "fp-j2", "pad-U4-6", "pad-U4-7", "trk-cantx-2"],
        )
        session = Session(
            SessionConfig(),
            backend_factory=lambda _sock, _ms: backend,
            socket_finder=lambda _exp: [SOCKET_URL],
            process_probe=lambda: True,
            config_probe=lambda: True,
            sleep=lambda _s: None,
        )

        # -- Trace 1: Session Status & 4-Layer Board Overview -----------------
        t1_s1 = _run_normalized(
            session.run_tool(session_status_mod.session_status), tmp_dir, elapsed_ms=1.4
        )
        t1_s2 = _run_normalized(
            session.run_tool(board_summary_mod.board_summary), tmp_dir, elapsed_ms=2.3
        )
        t1_s3 = _run_normalized(
            session.run_tool(board_outline_mod.board_outline), tmp_dir, elapsed_ms=2.8
        )
        t1_s4 = _run_normalized(
            session.run_tool(layers_and_stackup_mod.layers_and_stackup),
            tmp_dir,
            elapsed_ms=1.9,
        )
        t1_s5 = _run_normalized(
            snapshot_mod.snapshot_board(
                session,
                str(Path(tmp_dir) / "snapshots"),
                runner=lambda _argv, _timeout, _cwd: CommandResult(0, "", ""),
                kct="/usr/local/bin/kct",
            ),
            tmp_dir,
            elapsed_ms=38.5,
        )
        t1_s5["snapshot"]["time"] = "2026-12-25T12:00:00.000+00:00"
        t1_s6 = _run_normalized(
            session.run_tool(design_rules_mod.design_rules), tmp_dir, elapsed_ms=2.0
        )
        t1_s7 = _run_normalized(
            session.run_tool(view_state_mod.view_state), tmp_dir, elapsed_ms=1.2
        )
        # The unsaved edit here is one kct pcb diff does not compare, so it reports nothing.
        t1_s8 = _run_normalized(
            compare_mod.compare_with_disk(
                session,
                runner=lambda _argv, _timeout, _cwd: CommandResult(0, '{"items": []}', ""),
                kct="/usr/local/bin/kct",
            ),
            tmp_dir,
            elapsed_ms=52.0,
        )
        t1_s8["time"] = "2026-12-25T12:00:00.000+00:00"
        t1_s9 = _run_normalized(
            render_mod.render_board(session, runner=_render_runner, kct="/usr/local/bin/kct")[0],
            tmp_dir,
            elapsed_ms=2400.0,
        )
        t1_s9["snapshot"]["time"] = "2026-12-25T12:00:00.000+00:00"
        t1_s10 = _run_normalized(
            quick_check_mod.quick_check(session, runner=_check_runner, kct="/usr/local/bin/kct"),
            tmp_dir,
            elapsed_ms=1800.0,
        )
        t1_s10["snapshot"]["time"] = "2026-12-25T12:00:00.000+00:00"
        mistake_args = {"categories": ["power_trace", "emi_shielding"]}
        t1_s11 = _run_normalized(
            mistake_scan_mod.mistake_scan(
                session,
                **mistake_args,
                runner=_mistake_runner,
                kct="/usr/local/bin/kct",
            ),
            tmp_dir,
            elapsed_ms=2100.0,
        )
        t1_s11["snapshot"]["time"] = "2026-12-25T12:00:00.000+00:00"
        t1_s12 = _run_normalized(
            cost_mod.fab_cost_estimate(session, runner=_cost_runner, kct="/usr/local/bin/kct"),
            tmp_dir,
            elapsed_ms=900.0,
        )
        t1_s12["snapshot"]["time"] = "2026-12-25T12:00:00.000+00:00"

        t1_s13 = _run_normalized(
            placement_mod.placement_report(
                session, ["U4"], runner=_placement_runner, kct="/usr/local/bin/kct"
            ),
            tmp_dir,
            elapsed_ms=1600.0,
        )
        t1_s13["snapshot"]["time"] = "2026-12-25T12:00:00.000+00:00"

        trace_1 = {
            "id": "trace-01-overview",
            "index_label": (
                "01 · SES-01 / LAY-01 / LAY-08 / LAY-07 / SES-11 / LAY-09 / "
                "SES-16 / SES-12 / LAY-18 / REV-01 / REV-04 / MFG-04 / PLC-01"
            ),
            "name": "Session & 4L Board Overview",
            "short_desc": (
                "Probe the IPC socket, live 4L summary, outline, stackup, snapshot, rules, view, "
                "compare, render, design rules, cost and placement checks."
            ),
            "steps": [
                {
                    "step_num": 1,
                    "label": "session_status",
                    "tool": "session_status",
                    "spec_id": "SES-01",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Probes ipc:///tmp/kicad/api.sock in one bounded call, returning open "
                        "documents, dirty tri-state ('unknown' on KiCad 10), and supported tools."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "session_status", "arguments": {}},
                    },
                    "response": t1_s1,
                    "protocol_notes": [
                        {
                            "title": "KiCad 10 Dirty Tri-State",
                            "contract": "SES-01",
                            "body": (
                                "KiCad 10's IPC API exposes no modified-since-save flag (deferred "
                                "to KiCad 11). session_status reports dirty: 'unknown' with "
                                "dirty_basis: 'none', and every write-handoff tool treats unknown "
                                "as dirty."
                            ),
                        },
                        {
                            "title": "Inferred Schematic Provenance",
                            "contract": "Fact #3",
                            "body": (
                                "KiCad 10 serves the PCB editor only. The project schematic path "
                                "is reported with path_basis: 'inferred_from_project' and open: "
                                "'unknown'."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "highlight_refs": ["U1", "U2", "U3", "U4"],
                        "dirty_badge": {"tone": "orange", "label": 'dirty: "unknown" (KiCad 10)'},
                    },
                },
                {
                    "step_num": 2,
                    "label": "board_summary",
                    "tool": "board_summary",
                    "spec_id": "LAY-01",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Reads live board counts directly from the open PCB editor buffer "
                        "(4 copper layers, 12 footprints, 14 nets, 52×38 mm Edge.Cuts extents)."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "board_summary", "arguments": {}},
                    },
                    "response": t1_s2,
                    "protocol_notes": [
                        {
                            "title": "Editor Is Source of Truth",
                            "contract": "C-7 / LAY-01",
                            "body": (
                                "Reads unsaved editor state over IPC and never falls back to "
                                "parsing stale .kicad_pcb files on disk."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": True,
                        "highlight_refs": [],
                        "dirty_badge": {"tone": "orange", "label": "source: live_editor (52×38mm)"},
                    },
                },
                {
                    "step_num": 3,
                    "label": "board_outline",
                    "tool": "board_outline",
                    "spec_id": "LAY-08",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Extracts the closed chamfered Edge.Cuts polygon plus 4 M2.5 mounting-hole "
                        "rings, C-1 frame_offset (100, 50) mm, and grid/drill origins."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "board_outline", "arguments": {}},
                    },
                    "response": t1_s3,
                    "protocol_notes": [
                        {
                            "title": "Dual Coordinate Frames & Honest Closure",
                            "contract": "C-1 / LAY-08",
                            "body": (
                                "Reports file-frame coordinates alongside frame_offset (100.0, "
                                "50.0) mm. Unclosed Edge.Cuts chains report closed: false with "
                                "gap_mm rather than inventing a fallback bounding rectangle."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": True,
                        "dirty_badge": {"tone": "cyan", "label": "loops: 5 closed (offset 100,50)"},
                    },
                },
                {
                    "step_num": 4,
                    "label": "layers_and_stackup",
                    "tool": "layers_and_stackup",
                    "spec_id": "LAY-07",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Reads the live 4-layer FR4 physical stackup (F.Cu / In1.Cu GND.Cu / "
                        "In2.Cu PWR_3V3.Cu / B.Cu, εr = 4.4–4.5, total 1.59 mm)."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "layers_and_stackup", "arguments": {}},
                    },
                    "response": t1_s4,
                    "protocol_notes": [
                        {
                            "title": "Zero Guessed Defaults",
                            "contract": "C-5 / LAY-07",
                            "body": (
                                "Every dielectric sub-layer reports exact epsilon_r, loss_tangent, "
                                "and thickness_mm from KiCad 10.0.6+; unreported fields are null."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "stackup: 4L FR4 · 1.59 mm"},
                    },
                },
                {
                    "step_num": 5,
                    "label": "snapshot_board",
                    "tool": "snapshot_board",
                    "spec_id": "SES-11",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Writes the editor's board, unsaved changes included, to a new "
                        ".kicad_pcb for kct to analyse. The board is not saved."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "snapshot_board",
                            "arguments": {"output_dir": f"{CANONICAL_PROJECT_DIR}/snapshots"},
                        },
                    },
                    "response": t1_s5,
                    "protocol_notes": [
                        {
                            "title": "Differs Is Not The Same As Edited",
                            "contract": "SES-11",
                            "body": (
                                "differs: true means the snapshot is not shown equal to the saved "
                                "file by the named comparison. Editor text and a KiCad save can "
                                "differ in form alone."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "snapshot written, not saved"},
                    },
                },
                {
                    "step_num": 6,
                    "label": "design_rules",
                    "tool": "design_rules",
                    "spec_id": "LAY-09",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Reads the board minimums, net classes and custom rules from the saved "
                        "project files through kicad-tools, with the hash of each file."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "design_rules", "arguments": {}},
                    },
                    "response": t1_s6,
                    "protocol_notes": [
                        {
                            "title": "Saved Files, Not the Editor",
                            "contract": "C-8 / LAY-09",
                            "body": (
                                "The result is source: 'saved_file'. Unsaved edits in KiCad's "
                                "rules dialog are not visible on KiCad 10, and values the file "
                                "does not set are null rather than filled in."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "source: saved_file"},
                    },
                },
                {
                    "step_num": 7,
                    "label": "view_state",
                    "tool": "view_state",
                    "spec_id": "SES-16",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Reads which layer the engineer is working on (In1.Cu, renamed GND.Cu) "
                        "and which layers are visible, named as layers_and_stackup names them."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "view_state", "arguments": {}},
                    },
                    "response": t1_s7,
                    "protocol_notes": [
                        {
                            "title": "Read Half Only, No Viewport",
                            "contract": "SES-16",
                            "body": (
                                "Changes nothing. Zoom and position are not reported because "
                                "KiCad documents no API for them; setting layers is not built."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "active: In1.Cu (GND.Cu)"},
                    },
                },
                {
                    "step_num": 8,
                    "label": "compare_with_disk",
                    "tool": "compare_with_disk",
                    "spec_id": "SES-12",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Asks how the editor's board differs from the saved file. The texts are "
                        "not equal and kct pcb diff finds no item that differs, so the answer is "
                        "unknown."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "compare_with_disk", "arguments": {}},
                    },
                    "response": t1_s8,
                    "protocol_notes": [
                        {
                            "title": "No Items Is Not A Match",
                            "contract": "SES-12 / C-5",
                            "body": (
                                "kct pcb diff compares only part of a board. differs is false "
                                "only when the editor's text equals the saved file."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "differs: unknown"},
                    },
                },
                {
                    "step_num": 9,
                    "label": "render_board",
                    "tool": "render_board",
                    "spec_id": "LAY-18",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Asks for a picture of the board as it is in the editor. kicad-tools "
                        "plots a temporary snapshot; the PNG comes back with the result."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "render_board", "arguments": {}},
                    },
                    "response": t1_s9,
                    "protocol_notes": [
                        {
                            "title": "An Image Of A Snapshot",
                            "contract": "LAY-18 / C-8",
                            "body": (
                                "The result is source: 'snapshot' and names the snapshot ID. "
                                "Unsaved edits are in the image; the temporary files are removed."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "rendered, not saved"},
                    },
                },
                {
                    "step_num": 10,
                    "label": "quick_check",
                    "tool": "quick_check",
                    "spec_id": "REV-01",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Asks whether the board in the editor breaks a design rule. kct check "
                        "runs on a temporary snapshot; its findings can go to show_findings."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "quick_check", "arguments": {}},
                    },
                    "response": t1_s10,
                    "protocol_notes": [
                        {
                            "title": "Feedback, Not Sign-Off",
                            "contract": "REV-01 / C-5",
                            "body": (
                                "Every result has signoff: false. Checks that did not run, such "
                                "as ERC and LVS on a snapshot, are listed in not_run."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "signoff: false"},
                    },
                },
                {
                    "step_num": 11,
                    "label": "mistake_scan",
                    "tool": "mistake_scan",
                    "spec_id": "REV-04",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Looks for common design mistakes in two categories. kct detect-mistakes "
                        "runs on a temporary snapshot, once per category."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "mistake_scan", "arguments": mistake_args},
                    },
                    "response": t1_s11,
                    "protocol_notes": [
                        {
                            "title": "Coverage Is Reported",
                            "contract": "REV-04 / C-5",
                            "body": (
                                "emi_shielding has no check in kicad-tools, so it is listed in "
                                "categories_not_checked and coverage_complete is false."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "signoff: false"},
                    },
                },
                {
                    "step_num": 12,
                    "label": "fab_cost_estimate",
                    "tool": "fab_cost_estimate",
                    "spec_id": "MFG-04",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Asks what the board in the editor may cost to fabricate and assemble. "
                        "kct estimate cost runs on a temporary snapshot, offline by default."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "fab_cost_estimate", "arguments": {}},
                    },
                    "response": t1_s12,
                    "protocol_notes": [
                        {
                            "title": "An Estimate, Partly Built",
                            "contract": "MFG-04",
                            "body": (
                                "Not a quote. Assembly details are inferred from the PCB and "
                                "listed in assumptions; caller-supplied assembly options are "
                                "pending."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "quote: false"},
                    },
                },
                {
                    "step_num": 13,
                    "label": "placement_report",
                    "tool": "placement_report",
                    "spec_id": "PLC-01",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Checks the placement of U4 before a move. The score covers the board. "
                        "The bypass-capacitor distance check needs a schematic."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "placement_report", "arguments": {"scope": ["U4"]}},
                    },
                    "response": t1_s13,
                    "protocol_notes": [
                        {
                            "title": "Snapshot coverage",
                            "contract": "PLC-01 / C-5",
                            "body": "U4 has no conflicts listed. Coverage is incomplete.",
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": False,
                        "highlight_outline": False,
                        "dirty_badge": {"tone": "cyan", "label": "placement: incomplete"},
                    },
                },
            ],
        }

        # -- Trace 2: Component, Pad, Net & Copper Query ----------------------
        fp_box_arg = {"x0_mm": 1.8, "y0_mm": 1.8, "x1_mm": 32.5, "y1_mm": 35.0, "frame": "board"}
        t2_s1 = _run_normalized(
            session.run_tool(
                lambda s: list_footprints_mod.list_footprints(
                    s, refs=None, side="front", box=fp_box_arg, selected_only=False
                )
            ),
            tmp_dir,
            elapsed_ms=2.6,
        )
        pad_refs_arg = ["J1.A6", "J1.A7", "U1.11", "U1.12", "U4"]
        t2_s2 = _run_normalized(
            session.run_tool(lambda s: footprint_pads_mod.footprint_pads(s, pad_refs_arg)),
            tmp_dir,
            elapsed_ms=2.1,
        )
        t2_s3 = _run_normalized(
            session.run_tool(
                lambda s: list_nets_mod.list_nets(s, pattern="*CAN*", include_items=True)
            ),
            tmp_dir,
            elapsed_ms=2.4,
        )
        t2_s4 = _run_normalized(
            session.run_tool(lambda s: list_copper_mod.list_copper(s, layer="F.Cu")),
            tmp_dir,
            elapsed_ms=3.1,
        )
        t2_s5 = _run_normalized(
            session.run_tool(lambda s: list_zones_mod.list_zones(s)),
            tmp_dir,
            elapsed_ms=1.7,
        )

        trace_2 = {
            "id": "trace-02-query",
            "index_label": "02 · LAY-02 / LAY-03 / LAY-04 / LAY-05 / LAY-06",
            "name": "Footprint, Pad & Net Query",
            "short_desc": (
                "Region-filter footprints, resolve REF.PAD pins, net classes, copper & zones."
            ),
            "steps": [
                {
                    "step_num": 1,
                    "label": "list_footprints",
                    "tool": "list_footprints",
                    "spec_id": "LAY-02",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Filters front-side footprints inside board-frame box "
                        "[1.8..32.5, 1.8..35.0] mm, "
                        "returning dual file/board coordinates, attributes, and MPN fields."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "list_footprints",
                            "arguments": {"side": "front", "box": fp_box_arg},
                        },
                    },
                    "response": t2_s1,
                    "protocol_notes": [
                        {
                            "title": "Explicit Box Frame Required",
                            "contract": "C-1 / LAY-02",
                            "body": (
                                "box.frame ('board' or 'file') is mandatory so an agent never "
                                "mixes KiCad page coordinates with board-relative kct coordinates."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "highlight_refs": ["J1", "U2", "L1", "C1", "C2", "U1", "Y1"],
                        "marquee_file_mm": {"x0": 101.8, "y0": 51.8, "x1": 132.5, "y1": 85.0},
                        "marquee_kind": "query",
                        "dirty_badge": {"tone": "cyan", "label": "matched: 7 front footprints"},
                    },
                },
                {
                    "step_num": 2,
                    "label": "footprint_pads",
                    "tool": "footprint_pads",
                    "spec_id": "LAY-03",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Resolves individual USB-C differential pads (J1.A6, J1.A7, U1.11, U1.12) "
                        "and all 6 pads of CAN transceiver U4 in one IPC call."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "footprint_pads", "arguments": {"refs": pad_refs_arg}},
                    },
                    "response": t2_s2,
                    "protocol_notes": [
                        {
                            "title": "Dot-Safe REF.PAD Resolution",
                            "contract": "C-2 / LAY-03",
                            "body": (
                                "Splits REF.PAD only where the prefix matches a real footprint on "
                                "the board, and reports unreadable nets as net_state: 'unknown' "
                                "rather than unconnected."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "highlight_refs": ["J1", "U1", "U4"],
                        "highlight_pads": [
                            "J1.A6",
                            "J1.A7",
                            "U1.11",
                            "U1.12",
                            "U4.1",
                            "U4.2",
                            "U4.3",
                            "U4.4",
                            "U4.6",
                            "U4.7",
                        ],
                        "highlight_nets": ["/USB_D+", "/USB_D-"],
                        "dirty_badge": {"tone": "cyan", "label": "resolved: 10 REF.PAD entries"},
                    },
                },
                {
                    "step_num": 3,
                    "label": "list_nets",
                    "tool": "list_nets",
                    "spec_id": "LAY-04",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Lists '*CAN*' nets with net classes and include_items=true "
                        "(KiCad 10.0.1+): /CAN_TX and /CAN_RX have copper tracks, while "
                        "/CAN_H and /CAN_L have pads only."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "list_nets",
                            "arguments": {"pattern": "*CAN*", "include_items": True},
                        },
                    },
                    "response": t2_s3,
                    "protocol_notes": [
                        {
                            "title": "Version-Gated Net Items",
                            "contract": "LAY-04",
                            "body": (
                                "include_items requires KiCad 10.0.1+ and returns pads as REF.PAD "
                                "plus session-scoped copper IDs (matching SES-08 get_selection)."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": True,
                        "highlight_refs": ["U1", "U4", "R1", "J2"],
                        "highlight_nets": ["/CAN_TX", "/CAN_RX", "/CAN_H", "/CAN_L"],
                        "dirty_badge": {"tone": "orange", "label": "4 CAN nets (2 unrouted)"},
                    },
                },
                {
                    "step_num": 4,
                    "label": "list_copper",
                    "tool": "list_copper",
                    "spec_id": "LAY-05",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Lists F.Cu 45-degree octilinear tracks and vias "
                        "touching F.Cu, plus filtered total_length_mm_by_net."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "list_copper", "arguments": {"layer": "F.Cu"}},
                    },
                    "response": t2_s4,
                    "protocol_notes": [
                        {
                            "title": "True Segment Length & Filtered Net Totals",
                            "contract": "LAY-05",
                            "body": (
                                "Copper tracks and arcs report exact geometry length; "
                                "vias match either end of their drill span and contribute 0 length."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "highlight_nets": [
                            "/USB_D+",
                            "/USB_D-",
                            "/VBUS_5V",
                            "/SW_NODE",
                            "/VDD_3V3",
                            "/PWM_UH",
                            "/PWM_UL",
                            "/CAN_TX",
                            "/CAN_RX",
                        ],
                        "dirty_badge": {"tone": "cyan", "label": "F.Cu copper: 28 items"},
                    },
                },
                {
                    "step_num": 5,
                    "label": "list_zones",
                    "tool": "list_zones",
                    "spec_id": "LAY-06",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Inspects the In1.Cu GND pour, In2.Cu 3V3 plane, and the locked "
                        "SW_NODE_INDUCTOR_KEEPOUT rule area beneath L1."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "list_zones", "arguments": {}},
                    },
                    "response": t2_s5,
                    "protocol_notes": [
                        {
                            "title": "Copper Zones vs Rule-Area Keepouts",
                            "contract": "LAY-06",
                            "body": (
                                "Rule areas carry structured keepout booleans (copper, vias, "
                                "tracks, pads, footprints) with net: null and pad_connection: null."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "highlight_refs": ["L1"],
                        "dirty_badge": {"tone": "cyan", "label": "2 pours + 1 inductor keepout"},
                    },
                },
            ],
        }

        # -- Trace 3: Selection Sync & DRC Finding Round-Trip -----------------
        t3_s1 = _run_normalized(
            session.run_tool(
                lambda s: get_selection_mod.get_selection(s, kinds=None, include_geometry=True)
            ),
            tmp_dir,
            elapsed_ms=1.8,
        )

        kct_findings_payload = {
            "schema_version": 1,
            "pcb_name": BOARD_FILENAME,
            "verdict": "fail",
            "findings": [
                {
                    "schema_version": 1,
                    "rule_id": "unconnected_items",
                    "severity": "error",
                    "message": "Net /CAN_H unrouted between U4.7, R1.1 (B.Cu) and J2.2",
                    "refs": ["U4", "R1", "J2"],
                    "pads": ["U4.7", "R1.1", "J2.2"],
                    "nets": ["/CAN_H"],
                    "point": list(pad_xy["U4.7"]),
                    "bbox": [
                        pad_xy["U4.7"][0],
                        pad_xy["J2.2"][1],
                        pad_xy["J2.2"][0],
                        pad_xy["U4.7"][1],
                    ],
                    "layer": None,
                    "waived": False,
                },
                {
                    "schema_version": 1,
                    "rule_id": "unconnected_items",
                    "severity": "error",
                    "message": "Net /CAN_L unrouted between U4.6, R1.2 (B.Cu) and J2.3",
                    "refs": ["U4", "R1", "J2"],
                    "pads": ["U4.6", "R1.2", "J2.3"],
                    "nets": ["/CAN_L"],
                    "point": list(pad_xy["U4.6"]),
                    "bbox": [
                        pad_xy["U4.6"][0],
                        pad_xy["J2.3"][1],
                        pad_xy["J2.3"][0],
                        pad_xy["U4.6"][1],
                    ],
                    "layer": None,
                    "waived": False,
                },
                {
                    "schema_version": 1,
                    "rule_id": "switching_keepout_clearance",
                    "severity": "warning",
                    "message": "Verify L1 switching node copper clears SW_NODE_INDUCTOR_KEEPOUT",
                    "refs": ["L1"],
                    "pads": ["L1.1"],
                    "nets": ["/SW_NODE"],
                    "point": list(pad_xy["L1.1"]),
                    "bbox": None,
                    "layer": "F.Cu",
                    "waived": False,
                },
            ],
        }

        t3_s2 = _run_normalized(
            session.run_tool(
                lambda s: show_findings_mod.show_findings(
                    s, kct_findings_payload, mode="select", focus="all", zoom=True
                )
            ),
            tmp_dir,
            elapsed_ms=3.4,
        )

        trace_3 = {
            "id": "trace-03-findings",
            "index_label": "03 · SES-08 / SES-09 / SES-10",
            "name": "Selection & DRC Findings",
            "short_desc": (
                "Read live KiCad selection for kct, then select kct check findings in-editor."
            ),
            "steps": [
                {
                    "step_num": 1,
                    "label": "get_selection",
                    "tool": "get_selection",
                    "spec_id": "SES-08",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Converts the engineer's live marquee selection around U4/J2 into stable "
                        "file-level references (U4, J2, U4.6, U4.7, /CAN_TX) ready for kct check."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "get_selection",
                            "arguments": {"include_geometry": True},
                        },
                    },
                    "response": t3_s1,
                    "protocol_notes": [
                        {
                            "title": "Zero Manual Coordinate Math",
                            "contract": "C-2 / SES-08",
                            "body": (
                                "Translates KiCad internal session KIIDs into reference "
                                "designators, REF.PAD strings, and net names that kct CLI commands "
                                "accept directly."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": True,
                        "selected_refs": ["J2", "U4"],
                        "selected_pads": ["U4.6", "U4.7"],
                        "selected_copper": ["trk-cantx-2"],
                        "marquee_file_mm": {"x0": 135.5, "y0": 66.2, "x1": 149.8, "y1": 81.2},
                        "marquee_kind": "selection",
                        "dirty_badge": {"tone": "cyan", "label": "selection: 5 live items"},
                    },
                },
                {
                    "step_num": 2,
                    "label": "show_findings",
                    "tool": "show_findings",
                    "spec_id": "SES-09",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Resolves kct check --format json (schema_version 1) findings onto the "
                        "live board, replacing KiCad's selection with the unrouted CAN pads & L1."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "show_findings",
                            "arguments": {
                                "findings": kct_findings_payload,
                                "mode": "select",
                                "focus": "all",
                                "zoom": True,
                            },
                        },
                    },
                    "response": t3_s2,
                    "protocol_notes": [
                        {
                            "title": "Honest Zoom Limitation on KiCad 10",
                            "contract": "SES-09 / SES-14",
                            "body": (
                                "kicad-python 0.8 documents no zoom or net-highlight IPC request. "
                                "openkonnect selects all 12 resolved items and reports "
                                "unsupported_on_this_kicad for zoom rather than calling unstable "
                                "run_action."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": True,
                        "selected_refs": ["J2", "L1", "R1", "U4"],
                        "selected_pads": ["J2.2", "J2.3", "L1.1", "R1.1", "R1.2", "U4.6", "U4.7"],
                        "selected_copper": ["trk-sw-1", "trk-sw-2", "trk-sw-3"],
                        "finding_markers": [
                            {
                                "x_file_mm": pad_xy["U4.7"][0],
                                "y_file_mm": pad_xy["U4.7"][1],
                                "severity": "error",
                            },
                            {
                                "x_file_mm": pad_xy["U4.6"][0],
                                "y_file_mm": pad_xy["U4.6"][1],
                                "severity": "error",
                            },
                            {
                                "x_file_mm": pad_xy["L1.1"][0],
                                "y_file_mm": pad_xy["L1.1"][1],
                                "severity": "warning",
                            },
                        ],
                        "dirty_badge": {"tone": "red", "label": "3 findings selected in KiCad"},
                    },
                },
            ],
        }

        # -- Trace 4: Dirty-Editor Guard & Safe run_kct_handoff Round-Trip ----
        # Step 1: Dirty guard refuses when allow_save=False
        t4_s1 = _run_normalized(
            session.run_tool(
                lambda s: save_mod.save_before_external_write(s, "board", allow_save=False)
            ),
            tmp_dir,
            elapsed_ms=2.2,
        )

        # Step 2: Full clean 7-step run_kct_handoff with allow_save=True
        routed_disk_text = _kicad_disk_sexpr(_kicad_editor_sexpr("routed_by_kct_0_29_can_diff120"))

        def _clean_kct_runner(argv: list[str], _timeout: float, _cwd: str | None) -> CommandResult:
            board_file.write_text(routed_disk_text, encoding="utf-8")
            stdout = json.dumps(
                {
                    "status": "routed",
                    "nets_routed": ["/CAN_H", "/CAN_L"],
                    "unrouted_remaining": 0,
                    "vias_added": 2,
                    "segments_added": 8,
                    "drc_errors": 0,
                }
            )
            return CommandResult(returncode=0, stdout=stdout, stderr="")

        t4_s2 = _run_normalized(
            handoff_mod.run_kct_handoff(
                session,
                command=["route", "{board}", "-o", "{board}", "--timeout", "0"],
                documents="board",
                allow_save=True,
                discard_unsaved=False,
                timeout_s=120.0,
                runner=_clean_kct_runner,
                kct="/usr/local/bin/kct",
            ),
            tmp_dir,
            elapsed_ms=42.6,
            step3_duration_s=0.382,
        )

        # Step 3: Concurrent human edit in KiCad while kct runs -> refused at step 6!
        # First put editor back into canonical saved KiCad 10.0.7 form so step 2 matches
        backend.editor_text = _kicad_editor_sexpr("routed_by_kct_0_29_can_diff120")
        board_file.write_text(_kicad_disk_sexpr(backend.editor_text), encoding="utf-8")
        optimized_disk_text = _kicad_disk_sexpr(
            _kicad_editor_sexpr("routed_by_kct_0_29_optimized_traces")
        )

        def _concurrent_edit_runner(
            argv: list[str], _timeout: float, _cwd: str | None
        ) -> CommandResult:
            board_file.write_text(optimized_disk_text, encoding="utf-8")
            # Simulate human nudging C1 in KiCad while kct optimize-traces ran!
            backend.editor_text = _kicad_editor_sexpr("human_nudged_C1_during_kct_run")
            return CommandResult(
                returncode=0,
                stdout=json.dumps({"status": "optimized", "mitered_corners": 6}),
                stderr="",
            )

        t4_s3 = _run_normalized(
            handoff_mod.run_kct_handoff(
                session,
                command=["optimize-traces", "{board}"],
                documents="board",
                allow_save=True,
                discard_unsaved=False,
                timeout_s=60.0,
                runner=_concurrent_edit_runner,
                kct="/usr/local/bin/kct",
            ),
            tmp_dir,
            elapsed_ms=36.8,
            step3_duration_s=0.214,
        )

        # Step 4: Explicit sync_from_disk recovery with discard_unsaved=True & expected_hash
        expected_opt_sha = t4_s3["steps"][2]["sha256_after"]
        t4_s4 = _run_normalized(
            session.run_tool(
                lambda s: sync_mod.sync_from_disk(
                    s,
                    documents="board",
                    discard_unsaved=True,
                    expected_hash=expected_opt_sha,
                )
            ),
            tmp_dir,
            elapsed_ms=3.1,
        )

        # Step 5: Two-engine sign-off on the board just synced.
        t4_s5 = _run_normalized(
            signoff_mod.signoff_check(
                session,
                allow_save=True,
                runner=_signoff_runner,
                kct="/usr/local/bin/kct",
                kicad_cli="/usr/bin/kicad-cli",
            ),
            tmp_dir,
            elapsed_ms=4200.0,
        )

        trace_4 = {
            "id": "trace-04-handoff",
            "index_label": "04 · SES-04 / SES-06 / SES-05 / REV-02",
            "name": "Dirty Guard & kct Handoff",
            "short_desc": (
                "Guard unsaved edits, hand off to kicad-tools C++ router & reload KiCad 10."
            ),
            "steps": [
                {
                    "step_num": 1,
                    "label": "save_before_external_write (guard)",
                    "tool": "save_before_external_write",
                    "spec_id": "SES-04",
                    "ipc_badge": {"state": "warn", "text": "IPC: GUARD REFUSED · UNSAVED STATE"},
                    "narrative": (
                        "Refuses with dirty_state_unknown when allow_save=false because editor "
                        "buffer tokens differ from disk, protecting unsaved placement work."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "save_before_external_write",
                            "arguments": {"documents": "board", "allow_save": False},
                        },
                    },
                    "response": t4_s1,
                    "protocol_notes": [
                        {
                            "title": "Protect Unsaved Work by Default",
                            "contract": "SES-04 / Principle 3",
                            "body": (
                                "Because editor tokens differ from the saved .kicad_pcb and "
                                "allow_save is false, openkonnect aborts before touching the disk."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": False,
                        "show_airwires": True,
                        "highlight_refs": ["U4", "R1", "J2"],
                        "dirty_badge": {"tone": "red", "label": "refused: dirty_state_unknown"},
                    },
                },
                {
                    "step_num": 2,
                    "label": "run_kct_handoff (kct route)",
                    "tool": "run_kct_handoff",
                    "spec_id": "SES-06",
                    "ipc_badge": {"state": "ready", "text": "IPC: RELOADED · kct route 0 DRC"},
                    "narrative": (
                        "Saves editor (canonical token match on 10.0.7), runs allow-listed "
                        "kct route {board} -o {board} --timeout 0 to route /CAN_H & /CAN_L, "
                        "and reloads!"
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "run_kct_handoff",
                            "arguments": {
                                "command": ["route", "{board}", "-o", "{board}", "--timeout", "0"],
                                "documents": "board",
                                "allow_save": True,
                                "timeout_s": 120.0,
                            },
                        },
                    },
                    "response": t4_s2,
                    "protocol_notes": [
                        {
                            "title": "The Snapshot Rule & Canonical Token Match",
                            "contract": "SES-06 (#37)",
                            "body": (
                                "Step 2 saves in KiCad 10.0.7 and proves editor_matches_file: true "
                                "via strict token comparison (match_basis: 'canonical'), recording "
                                "an internal editor SHA-256 snapshot. Step 6 verifies the editor "
                                "still matches that snapshot and reloads without needing "
                                "discard_unsaved."
                            ),
                        },
                        {
                            "title": "Allow-Listed Write Commands Only",
                            "contract": "SES-06 (#59, #63)",
                            "body": (
                                "Validates argv before contacting KiCad: requires {board}, "
                                "enforces -o {board} on route/route-auto and --timeout 0 on route, "
                                "and blocks shell strings "
                                "or output-redirecting flags (--checkpoint, --auto-layers)."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "show_airwires": False,
                        "highlight_refs": ["U4", "R1", "J2"],
                        "highlight_nets": ["/CAN_H", "/CAN_L"],
                        "dirty_badge": {
                            "tone": "cyan",
                            "label": "reloaded: /CAN_H & /CAN_L routed",
                        },
                    },
                },
                {
                    "step_num": 3,
                    "label": "run_kct_handoff (mid-run edit guard)",
                    "tool": "run_kct_handoff",
                    "spec_id": "SES-06",
                    "ipc_badge": {"state": "warn", "text": "IPC: RELOAD REFUSED · document_dirty"},
                    "narrative": (
                        "Engineer moved C1 in KiCad while kct optimize-traces ran: Step 6 detects "
                        "the editor diverged from Step 2's snapshot and refuses to clobber it!"
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "run_kct_handoff",
                            "arguments": {
                                "command": ["optimize-traces", "{board}"],
                                "documents": "board",
                                "allow_save": True,
                            },
                        },
                    },
                    "response": t4_s3,
                    "protocol_notes": [
                        {
                            "title": "Concurrent Human Edit Protection",
                            "contract": "SES-06 Step 6",
                            "body": (
                                "The session lock is released while kct runs. Because the fresh "
                                "editor SHA-256 at Step 6 differs from Step 2's snapshot, "
                                "sync_from_disk refuses with document_dirty so neither side's "
                                "work is silently lost."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "highlight_refs": ["C1"],
                        "dirty_badge": {"tone": "red", "label": "step 6 refused: document_dirty"},
                    },
                },
                {
                    "step_num": 4,
                    "label": "sync_from_disk (explicit reload)",
                    "tool": "sync_from_disk",
                    "spec_id": "SES-05",
                    "ipc_badge": {"state": "ready", "text": "IPC: SYNCED · expected_hash verified"},
                    "narrative": (
                        "Operator chooses kct's output on disk: calls sync_from_disk with "
                        "expected_hash and discard_unsaved=true to reload and verify SHA-256."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "sync_from_disk",
                            "arguments": {
                                "documents": "board",
                                "discard_unsaved": True,
                                "expected_hash": expected_opt_sha,
                            },
                        },
                    },
                    "response": t4_s4,
                    "protocol_notes": [
                        {
                            "title": "Third-Party Write Guard & Undo Note",
                            "contract": "SES-05 / C-6",
                            "body": (
                                "expected_hash prevents reloading if another process touched the "
                                "file meanwhile (stale_input). Reports undo_note reminding the "
                                "caller that Board.revert() is not a Ctrl+Z undo step."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "highlight_nets": ["/CAN_H", "/CAN_L"],
                        "dirty_badge": {"tone": "cyan", "label": "synced: verified true"},
                    },
                },
                {
                    "step_num": 5,
                    "label": "signoff_check",
                    "tool": "signoff_check",
                    "spec_id": "REV-02",
                    "ipc_badge": {"state": "warn", "text": "SIGN-OFF: INCOMPLETE"},
                    "narrative": (
                        "Asks whether the saved board is done. kct check and kicad-cli find no "
                        "errors, but no export bundle exists yet, so the verdict is not a pass."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "signoff_check", "arguments": {"allow_save": True}},
                    },
                    "response": t4_s5,
                    "protocol_notes": [
                        {
                            "title": "Two Engines, and Not Run Is Not a Pass",
                            "contract": "REV-02 / C-5",
                            "body": (
                                "verdict is pass only if both engines ran with 0 errors. kct's "
                                "manifest check did not run, so reasons names it and the verdict "
                                "is incomplete."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "dirty_badge": {"tone": "orange", "label": "sign-off: incomplete"},
                    },
                },
            ],
        }

        # -- Trace 5: Diagnostic Recovery (kicad_not_running / ipc_disabled) --
        session_down = Session(
            SessionConfig(),
            backend_factory=lambda _sock, _ms: backend,
            socket_finder=lambda _exp: [],
            process_probe=lambda: False,
            config_probe=lambda: False,
            sleep=lambda _s: None,
        )
        t5_s1 = _run_normalized(
            session_down.run_tool(board_summary_mod.board_summary), tmp_dir, elapsed_ms=0.6
        )

        session_ipc_off = Session(
            SessionConfig(),
            backend_factory=lambda _sock, _ms: backend,
            socket_finder=lambda _exp: [],
            process_probe=lambda: True,
            config_probe=lambda: False,
            sleep=lambda _s: None,
        )
        t5_s2 = _run_normalized(
            session_ipc_off.run_tool(session_status_mod.session_status), tmp_dir, elapsed_ms=0.9
        )

        t5_s3 = _run_normalized(list_instances_mod.list_instances(session), tmp_dir, elapsed_ms=1.5)
        t5_s4 = _run_normalized(
            select_instance_mod.select_instance(session, endpoint=SOCKET_URL),
            tmp_dir,
            elapsed_ms=1.6,
        )
        t5_s5 = _run_normalized(
            session.run_tool(session_status_mod.session_status), tmp_dir, elapsed_ms=1.3
        )

        trace_5 = {
            "id": "trace-05-diagnostics",
            "index_label": "05 · SES-07 / SES-01 / SES-02 / SES-03",
            "name": "IPC Diagnostics & Recovery",
            "short_desc": (
                "Recover cleanly from kicad_not_running and ipc_disabled (Enable KiCad API)."
            ),
            "steps": [
                {
                    "step_num": 1,
                    "label": "board_summary (kicad_not_running)",
                    "tool": "board_summary",
                    "spec_id": "SES-07",
                    "ipc_badge": {"state": "down", "text": "IPC: OFFLINE · kicad_not_running"},
                    "narrative": (
                        "When KiCad 10 is closed, board tools fail fast within C-4 bounds with "
                        "structured error.code = 'kicad_not_running' and zero disk fallback."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "board_summary", "arguments": {}},
                    },
                    "response": t5_s1,
                    "protocol_notes": [
                        {
                            "title": "Fail Fast & Never Hang",
                            "contract": "SES-07 / C-3 / C-4",
                            "body": (
                                "Every tool except session_status and list_instances runs "
                                "require_reachable() first and returns a structured, actionable "
                                "remediation message."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "kicad_not_running",
                        "routed_can": False,
                        "dirty_badge": {"tone": "red", "label": "error: kicad_not_running"},
                    },
                },
                {
                    "step_num": 2,
                    "label": "session_status (ipc_disabled)",
                    "tool": "session_status",
                    "spec_id": "SES-01",
                    "ipc_badge": {"state": "warn", "text": "IPC: DISABLED · Enable KiCad API"},
                    "narrative": (
                        "KiCad 10 is running with default settings: session_status returns "
                        "ok: true with state = 'ipc_disabled' and names "
                        "'Preferences > Plugins > Enable KiCad API'."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "session_status", "arguments": {}},
                    },
                    "response": t5_s2,
                    "protocol_notes": [
                        {
                            "title": "Connection Diagnostics Returned as Data",
                            "contract": "SES-01",
                            "body": (
                                f"Inspects process state and kicad_common.json (api.enable_server) "
                                f"to distinguish ipc_disabled from kicad_not_running, directing "
                                f"the user to '{IPC_PREFERENCE}'."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "ipc_disabled",
                        "routed_can": False,
                        "dirty_badge": {"tone": "orange", "label": "state: ipc_disabled"},
                    },
                },
                {
                    "step_num": 3,
                    "label": "list_instances (socket live)",
                    "tool": "list_instances",
                    "spec_id": "SES-02",
                    "ipc_badge": {"state": "ready", "text": "IPC: 1 SOCKET · KiCad 10.0.7"},
                    "narrative": (
                        "After enabling 'Preferences > Plugins > Enable KiCad API' and "
                        "restarting, list_instances probes ipc:///tmp/kicad/api.sock and "
                        "reads the open board."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "list_instances", "arguments": {}},
                    },
                    "response": t5_s3,
                    "protocol_notes": [
                        {
                            "title": "Per-Socket Bounded Discovery",
                            "contract": "SES-02",
                            "body": (
                                "Probes each discovered KiCad UNIX socket sequentially under "
                                "timeout_s, reporting KiCad version and open board path."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "highlight_outline": True,
                        "dirty_badge": {"tone": "cyan", "label": "answered: true (10.0.7)"},
                    },
                },
                {
                    "step_num": 4,
                    "label": "select_instance (by endpoint)",
                    "tool": "select_instance",
                    "spec_id": "SES-03",
                    "ipc_badge": {"state": "ready", "text": "IPC: SELECTED · KiCad 10.0.7"},
                    "narrative": (
                        "The agent binds later calls to the instance it chose, by the "
                        "endpoint list_instances reported or by the board it has open."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {
                            "name": "select_instance",
                            "arguments": {"endpoint": SOCKET_URL},
                        },
                    },
                    "response": t5_s4,
                    "protocol_notes": [
                        {
                            "title": "No Silent Switch",
                            "contract": "SES-03",
                            "body": (
                                "If the selected instance restarts or another one answers, "
                                "every call fails with instance_changed until the agent "
                                "selects again."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "highlight_outline": True,
                        "dirty_badge": {"tone": "cyan", "label": "selected: 1 instance"},
                    },
                },
                {
                    "step_num": 5,
                    "label": "session_status (reachable)",
                    "tool": "session_status",
                    "spec_id": "SES-01",
                    "ipc_badge": {"state": "ready", "text": "IPC: REACHABLE · KiCad 10.0.7"},
                    "narrative": (
                        "Session reaches state = 'reachable': all live board inspection and "
                        "run_kct_handoff capabilities report supported: true."
                    ),
                    "request": {
                        "method": "tools/call",
                        "params": {"name": "session_status", "arguments": {}},
                    },
                    "response": t5_s5,
                    "protocol_notes": [
                        {
                            "title": "Instance Token Pinning",
                            "contract": "SES-01 / C-3",
                            "body": (
                                "Records the KiCad instance token on contact so an unexpected "
                                "editor restart surfaces immediately as instance_changed."
                            ),
                        },
                    ],
                    "canvas_state": {
                        "ipc_mode": "reachable",
                        "routed_can": True,
                        "highlight_refs": ["U1", "U2", "U3", "U4", "J1", "J2"],
                        "dirty_badge": {"tone": "cyan", "label": "capabilities: all ready"},
                    },
                },
            ],
        }

    return [trace_1, trace_2, trace_3, trace_4, trace_5]


# -- 4. HTML Templates ------------------------------------------------------


def _scrub_em_dashes(obj: Any) -> Any:
    if isinstance(obj, str):
        return obj.replace("\u2014", " - ")
    if isinstance(obj, list):
        return [_scrub_em_dashes(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _scrub_em_dashes(v) for k, v in obj.items()}
    return obj


def render_index_html(data: dict[str, Any]) -> str:
    counts = data["counts"]
    embedded_payload = {
        "version": data["version"],
        "counts": counts,
        "session_defaults": data["session_defaults"],
        "live_tools": data["live_tools"],
        "board": data["board"],
        "traces": data["traces"],
    }
    embedded_json = json.dumps(embedded_payload, sort_keys=True, ensure_ascii=False).replace(
        "</script>", "<\\/script>"
    )
    tpl = (SITE_SRC / "index.html").read_text(encoding="utf-8")
    replacements = {
        "{{VERSION}}": html.escape(data["version"]),
        "{{LIVE_TOOLS_COUNT}}": str(counts["live_tools"]),
        "{{KCT_ALLOW_COUNT}}": str(counts["kct_allow_list"]),
        "{{ERROR_CODES_COUNT}}": str(counts["emitted_error_codes"]),
        "{{TIMEOUT_S}}": f"{data['session_defaults']['timeout_s']:g}",
        "{{EMBEDDED_JSON}}": embedded_json,
    }
    for token, val in replacements.items():
        tpl = tpl.replace(token, val)
    return tpl


def render_404_html(version: str) -> str:
    err_payload = json.dumps(
        {
            "ok": False,
            "error": {
                "code": "not_found",
                "message": (
                    "No route matched this URL on openkonnect.2amlogic.com. "
                    "Return to / for the interactive KiCad 10 IPC workbench."
                ),
                "retryable": False,
                "details": {"site": "https://openkonnect.2amlogic.com/"},
            },
            "meta": {"timeout_s": 5.0, "request_timeout_s": 2.0, "busy_retries_max": 3},
        },
        indent=2,
    )
    tpl = (SITE_SRC / "404.html").read_text(encoding="utf-8")
    tpl = tpl.replace("{{VERSION}}", html.escape(version))
    tpl = tpl.replace("{{ERROR_JSON}}", html.escape(err_payload))
    return tpl


# -- 5. Entrypoint -----------------------------------------------------------


def build_site(output_dir: Path = DEFAULT_DIST) -> dict[str, Any]:
    """Build the deterministic static site into ``output_dir`` and return summary stats."""
    live_tools = introspect_registered_tools()
    board_model = build_mcu_board_model()
    traces = generate_traces(board_model)
    cfg = SessionConfig()

    data: dict[str, Any] = {
        "version": openkonnect.__version__,
        "counts": {
            "live_tools": len(live_tools),
            "kct_allow_list": len(KCT_ALLOW_LIST),
            "emitted_error_codes": len(ErrorCode),
        },
        "session_defaults": {
            "timeout_s": cfg.timeout_s,
            "request_timeout_s": cfg.request_timeout_s,
            "busy_retries": cfg.busy_retries,
            "ipc_preference": IPC_PREFERENCE,
        },
        "live_tools": live_tools,
        "board": board_model["ui"],
        "traces": _scrub_em_dashes(traces),
    }

    if output_dir.exists():
        shutil.rmtree(output_dir)
    assets_dir = output_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    brand_src = SITE_SRC / "assets" / "brand"
    if brand_src.is_dir():
        brand_dst = assets_dir / "brand"
        brand_dst.mkdir(parents=True, exist_ok=True)
        for asset in sorted(brand_src.iterdir()):
            if asset.is_file():
                shutil.copyfile(asset, brand_dst / asset.name)

    shutil.copyfile(SITE_SRC / "styles.css", assets_dir / "styles.css")
    shutil.copyfile(SITE_SRC / "workbench.js", assets_dir / "workbench.js")
    (assets_dir / "workbench-data.json").write_text(
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (output_dir / "index.html").write_text(render_index_html(data), encoding="utf-8")
    (output_dir / "404.html").write_text(render_404_html(openkonnect.__version__), encoding="utf-8")

    return {
        "output_dir": str(output_dir),
        "live_tools": len(live_tools),
        "traces": len(traces),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build openkonnect static workbench site.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_DIST,
        help="Output directory (default: site/dist)",
    )
    args = parser.parse_args(argv)
    summary = build_site(args.output)
    print(
        f"Built openkonnect site -> {summary['output_dir']} "
        f"({summary['live_tools']} live MCP tools, "
        f"{summary['traces']} interactive traces)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
