"""LAY-02 ``list_footprints``: the footprints on the open board, read live over IPC.

Reads the editor's own state, unsaved changes included. Coordinates are in mm in
the ``file`` frame, with the ``board`` frame position beside it and the offset
between the two (C-1). A field KiCad 10's IPC API does not supply is ``null``,
never guessed. A filter that matches nothing gives an empty list; an empty ``refs``
(``[]`` or ``""``) is no reference filter at all, the same as leaving it out.
"""

from __future__ import annotations

from typing import Any

from .. import errors as E
from ..session import Session
from .common import (
    board_point_mm,
    frame_offset,
    parse_box,
    point_in_box,
    point_mm,
    require_board,
    require_box_frame,
    str_list,
)

DESCRIPTION = (
    "List the footprints on the open board, live (unsaved changes included): refdes, "
    "value, library_id, position_mm (file frame, plus position_board_mm when the board "
    "has an outline) with the frame_offset between the two, rotation_deg, side "
    "('front' or 'back'), locked, attributes (do_not_populate, exclude_from_bom, "
    "exclude_from_position_files, not_in_schematic, mounting) and fields. Optional "
    "filters: refs (reference designators), side ('front'|'back'), box "
    "({x0_mm, y0_mm, x1_mm, y1_mm, frame: 'file'|'board'}; the frame is required; "
    "keeps footprints whose position is inside), selected_only (only what is selected "
    'in the editor). An empty refs ([] or "") means no reference filter, the same as '
    "omitting it. A filter matching nothing is an empty list: that happens when an "
    "explicit filter (a non-empty refs, a side, a box or selected_only) excludes every "
    "footprint, and refs_not_on_board names any requested reference that is absent."
)

SIDES = ("front", "back")


def side_of(layer: str | None) -> str | None:
    if layer == "F.Cu":
        return "front"
    if layer == "B.Cu":
        return "back"
    return None


def parse_refs(refs: Any) -> set[str] | None:
    """Return explicit reference designators, or None for an empty filter."""
    if refs == "":
        return None
    items = str_list("refs", refs, message="refs must be a list of reference designators.")
    return set(items) if items else None


def parse_side(side: Any) -> str | None:
    if side is None:
        return None
    if side not in SIDES:
        raise E.invalid_argument("side must be 'front' or 'back'.", allowed=list(SIDES))
    return side


def describe_footprint(fp: dict[str, Any], offset_nm: dict[str, int] | None) -> dict[str, Any]:
    """One footprint of the backend's ``footprints`` reader as a LAY-02 entry (no IPC)."""
    pos = point_mm(fp.get("position_nm"))
    entry: dict[str, Any] = {
        "ref": fp["ref"],
        "value": fp.get("value"),
        "library_id": fp.get("library_id"),
        "position_mm": pos,
    }
    if pos is not None and offset_nm is not None:
        entry["position_board_mm"] = board_point_mm(fp["position_nm"], offset_nm)
    entry["rotation_deg"] = fp.get("orientation_deg")
    entry["side"] = side_of(fp.get("layer"))
    entry["layer"] = fp.get("layer")
    entry["locked"] = fp.get("locked")
    entry["attributes"] = fp.get("attributes")
    entry["fields"] = fp.get("fields")
    entry["pad_count"] = fp["pad_count"] if "pad_count" in fp else len(fp.get("pads", []))
    return entry


def _inside(fp: dict[str, Any], box: dict[str, Any], offset_nm: dict[str, int] | None) -> bool:
    return point_in_box(fp.get("position_nm"), box, offset_nm)


def list_footprints(
    session: Session,
    refs: Any = None,
    side: Any = None,
    box: Any = None,
    selected_only: bool = False,
) -> dict[str, Any]:
    wanted = parse_refs(refs)
    want_side = parse_side(side)
    area = parse_box(box)
    board = require_board(session)
    data = session.call(lambda b: b.footprints(board))
    offset = data.get("outline_nm")
    require_box_frame(area, offset)
    selected_ids: set[str] | None = None
    if selected_only:
        selected_ids = set(session.call(lambda b: b.selected_ids(board, ["footprint"])))

    kept = []
    for fp in data["footprints"]:
        if wanted is not None and fp["ref"] not in wanted:
            continue
        if want_side and side_of(fp.get("layer")) != want_side:
            continue
        if area and not _inside(fp, area, offset):
            continue
        if selected_ids is not None and fp["id"] not in selected_ids:
            continue
        kept.append(fp)
    kept.sort(key=lambda f: f["ref"])

    result: dict[str, Any] = {
        "source": "live_editor",
        "count": len(kept),
        "footprints": [describe_footprint(f, offset) for f in kept],
        "frame_offset": frame_offset(offset),
        "filters": {
            "refs": sorted(wanted) if wanted is not None else None,
            "side": want_side,
            "box": area,
            "selected_only": bool(selected_only),
        },
        "board": {"path": board.path},
    }
    if wanted is not None:
        have = {f["ref"] for f in data["footprints"]}
        result["refs_not_on_board"] = sorted(wanted - have)
    return result
