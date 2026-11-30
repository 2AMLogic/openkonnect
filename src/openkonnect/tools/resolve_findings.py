"""Resolve one finding's locators against the board. Pure: no IPC.

The resolution block of ``show_findings`` (SES-09, SES-10) moved here out of
``show_findings.py``: it turns the :class:`Locator` values ``findings.py`` reads
from a versioned finding into the items they name, over the ``board_index`` a
backend read, and nothing else.

* :class:`BoardIndex`, the board's names, built from a ``board_index``;
* :func:`resolve`, one finding's locators resolved to the item ids chosen, the
  footprints / pads / nets resolved, the locators that did not resolve with a
  reason, and how each point or bbox was used;
* the ``NO_POINT_*`` notes, ``BBOX_EMPTY_MESSAGE`` and :func:`_point_note`,
  which say how a finding that carries no point was resolved and invent no
  coordinate.

This module imports neither ``kipy`` nor a :class:`~openkonnect.session.Session`,
so the Phase 4 review tools reuse the resolver without importing the selection
tool. ``show_findings`` keeps the focus cursors, the staleness check and the
selection around it.
"""

from __future__ import annotations

from typing import Any

from ..backend import NM_PER_MM
from . import findings as F
from .common import pad_name

#: Points within this distance of an item's box count as inside it (SES-10: 1 um).
TOLERANCE_NM = 1_000


class BoardIndex:
    """The live board's names, for resolving locators (built from ``board_index``)."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.refs: dict[str, list[dict[str, Any]]] = {}
        self.pads: dict[str, list[dict[str, Any]]] = {}
        self.pads_by_net: dict[str, list[dict[str, Any]]] = {}
        self.copper_by_net: dict[str, list[dict[str, Any]]] = {}
        self.nets = set(data.get("nets") or [])
        for fp in data.get("footprints") or []:
            self.refs.setdefault(fp["ref"], []).append(fp)
            for pad in fp.get("pads") or []:
                name = pad_name(pad)
                if name:
                    self.pads.setdefault(name, []).append(pad)
                if pad.get("net"):
                    self.pads_by_net.setdefault(pad["net"], []).append(pad)
                    self.nets.add(pad["net"])
        self.copper = list(data.get("copper") or [])
        for item in self.copper:
            if item.get("net"):
                self.copper_by_net.setdefault(item["net"], []).append(item)
                self.nets.add(item["net"])

    def all_items(self) -> list[dict[str, Any]]:
        out = []
        for fps in self.refs.values():
            for fp in fps:
                out.append(fp)
                out.extend(fp.get("pads") or [])
        return out + self.copper


def _candidates(index: BoardIndex, kind: str, name: str) -> list[tuple[str, Any]]:
    c: list[tuple[str, Any]] = []
    if kind == "ref" and name in index.refs:
        c.extend(("footprint", fp) for fp in index.refs[name])
    if kind == "pad" and name in index.pads:
        c.extend(("pad", p) for p in index.pads[name])
    if kind == "net" and name in index.nets:
        c.append(("net", name))
    return c


def _miss_reason(index: BoardIndex, kind: str, name: str) -> tuple[str, str]:
    if kind == "ref":
        return "ref_not_on_board", f"No footprint {name} on the board."
    if kind == "pad":
        ref, _, num = name.partition(".")
        if ref in index.refs:
            return "pad_not_on_footprint", f"Footprint {ref} has no pad {num}."
        return "ref_not_on_board", f"No footprint {ref} on the board."
    return "net_not_on_board", f"No net {name} on the board (renamed or removed?)."


def _area(box: dict[str, int]) -> int:
    return (box["x1_nm"] - box["x0_nm"]) * (box["y1_nm"] - box["y0_nm"])


def _on_layer(item: dict[str, Any], layer: str | None) -> bool:
    if not layer:
        return True
    if item.get("layers"):
        return layer in item["layers"]
    return item.get("layer") in (None, layer)


def _nm(v: float) -> int:
    return round(v * NM_PER_MM)


def _intersects(box: dict[str, int], x0: int, y0: int, x1: int, y1: int) -> bool:
    t = TOLERANCE_NM
    return (
        box["x0_nm"] - t <= x1
        and x0 <= box["x1_nm"] + t
        and box["y0_nm"] - t <= y1
        and y0 <= box["y1_nm"] + t
    )


def _smallest_hits(
    index: BoardIndex, x0: int, y0: int, x1: int, y1: int, layer: str | None
) -> list[dict[str, Any]]:
    """Every item tied for the smallest bounding box meeting the bounds.

    The one spatial selection rule for both locator shapes: a point is the
    bounds (x, y, x, y), which the intersection predicate treats exactly as
    containment of the point. Tied items keep board order.
    """
    hits = [
        i
        for i in index.all_items()
        if i.get("bbox_nm") and _intersects(i["bbox_nm"], x0, y0, x1, y1) and _on_layer(i, layer)
    ]
    if not hits:
        return []
    smallest = min(_area(i["bbox_nm"]) for i in hits)
    return [i for i in hits if _area(i["bbox_nm"]) == smallest]


NO_POINT_NOTE = (
    "The finding carries no point: its point is null or missing (optional in the "
    "versioned finding format). It was resolved from its references, pads and nets "
    "only, and no location was checked."
)

NO_POINT_BBOX_NOTE = (
    "The finding carries no point: its point is null or missing (optional in the "
    "versioned finding format). It was resolved from the region (bbox) the finding "
    "carries, and no single point was checked."
)

NO_POINT_NAMES_BBOX_NOTE = (
    "The finding carries no point: its point is null or missing (optional in the "
    "versioned finding format). It was resolved from its references, pads and nets "
    "only, and no single point was checked; the region (bbox) the finding carries "
    "was checked against those items."
)

NO_POINT_BBOX_EMPTY_NOTE = (
    "The finding carries no point: its point is null or missing (optional in the "
    "versioned finding format). Nothing was resolved from references, pads or "
    "nets; the region (bbox) the finding carries was checked, but no item's "
    "bounding box overlaps it."
)

_POINT_MESSAGES = {
    "empty_area": "No item's bounding box contains this point.",
}

BBOX_EMPTY_MESSAGE = "No item's bounding box overlaps this finding's region."


def _point_note(points: list[dict[str, Any]], resolved: dict[str, Any]) -> str | None:
    """A no-point finding's note, from what resolved it and what was checked.

    States what resolved the finding -- its names, the bbox region, or
    nothing -- and what was checked; ``None`` when nothing resolved and
    nothing was checked, where the unresolved report already says why.
    """
    if any(
        p.get("kind") == "bbox" and p.get("used_for") == "resolve" and p.get("resolved_to")
        for p in points
    ):
        return NO_POINT_BBOX_NOTE
    names_resolved = bool(resolved.get("item_count")) or bool(resolved.get("nets"))
    # Past the resolved-by-bbox return above, every bbox entry was either
    # only checked against the resolved items, or probed and matched nothing.
    bbox_seen = any(p.get("kind") == "bbox" for p in points)
    if names_resolved:
        return NO_POINT_NAMES_BBOX_NOTE if bbox_seen else NO_POINT_NOTE
    return NO_POINT_BBOX_EMPTY_NOTE if bbox_seen else None


def resolve(index: BoardIndex, locs: list[F.Locator]) -> dict[str, Any]:
    """Resolve one finding's locators. Pure: no IPC."""
    chosen: dict[str, dict[str, Any]] = {}
    footprints: set[str] = set()
    pads: set[str] = set()
    nets: set[str] = set()
    unresolved: list[dict[str, Any]] = []

    def take(item: dict[str, Any]) -> None:
        if item.get("id"):
            chosen.setdefault(item["id"], item)

    def record(items: list[dict[str, Any]]) -> int:
        for i in items:
            take(i)
            if i["kind"] == "footprint":
                footprints.add(i["ref"])
            elif i["kind"] == "pad" and pad_name(i):
                pads.add(pad_name(i))
            elif i.get("net"):
                nets.add(i["net"])
        return len(items)

    for loc in locs:
        if loc.kind in ("point", "bbox"):
            continue
        cands = _candidates(index, loc.kind, loc.value)
        if not cands:
            reason, msg = _miss_reason(index, loc.kind, loc.value)
            unresolved.append({"locator": loc.to_dict(), "reason": reason, "message": msg})
            continue
        if len(cands) > 1:
            unresolved.append(
                {
                    "locator": loc.to_dict(),
                    "reason": "ambiguous_reference",
                    "message": f"{loc.value!r} matches more than one item: "
                    + ", ".join(sorted({k for k, _ in cands}))
                    + ". Nothing was guessed.",
                }
            )
            continue
        kind, target = cands[0]
        if kind == "footprint":
            footprints.add(target["ref"])
            take(target)
        elif kind == "pad":
            pads.add(loc.value)
            take(target)
        else:
            nets.add(target)

    net_basis: dict[str, str] = {}
    for net in sorted(nets):
        copper = index.copper_by_net.get(net, [])
        if copper:
            for item in copper:
                take(item)
            net_basis[net] = f"copper ({len(copper)} item(s))"
            continue
        own = [p for p in index.pads_by_net.get(net, []) if pad_name(p) in pads]
        if own:
            net_basis[net] = "no copper; represented by the finding's pads on it"
            continue
        all_pads = index.pads_by_net.get(net, [])
        for p in all_pads:
            take(p)
            name = pad_name(p)
            if name:
                pads.add(name)
        net_basis[net] = f"no copper; its {len(all_pads)} pad(s)"

    named = bool(chosen) or bool(nets)
    points: list[dict[str, Any]] = []

    # Upstream's bbox spans the locations a finding concerns; when it is
    # supplied and no name resolved, it resolves instead of the point. When
    # names did resolve, it only checks that the region overlaps what the
    # names selected -- it never widens the selection or fails the finding.
    for loc in locs:
        if loc.kind != "bbox":
            continue
        entry = loc.to_dict()
        x0, y0, x1, y1 = (_nm(c) for c in loc.value)
        entry["file_mm"] = {
            "x0_mm": x0 / NM_PER_MM,
            "y0_mm": y0 / NM_PER_MM,
            "x1_mm": x1 / NM_PER_MM,
            "y1_mm": y1 / NM_PER_MM,
        }
        if named:
            entry["used_for"] = "check"
            entry["within_resolved_items"] = any(
                i.get("bbox_nm") and _intersects(i["bbox_nm"], x0, y0, x1, y1)
                for i in chosen.values()
            )
        else:
            entry["used_for"] = "resolve"
            selected = _smallest_hits(index, x0, y0, x1, y1, loc.layer)
            if not selected:
                entry["reason"] = "empty_area"
                unresolved.append(
                    {
                        "locator": loc.to_dict(),
                        "reason": "empty_area",
                        "message": BBOX_EMPTY_MESSAGE,
                    }
                )
            else:
                entry["resolved_to"] = record(selected)
                named = True
        points.append(entry)

    for loc in locs:
        if loc.kind != "point":
            continue
        entry = loc.to_dict()
        x, y = (_nm(c) for c in loc.value)
        entry["file_mm"] = {"x_mm": x / NM_PER_MM, "y_mm": y / NM_PER_MM}
        if named:
            entry["used_for"] = "check"
            entry["within_resolved_items"] = any(
                i.get("bbox_nm") and _intersects(i["bbox_nm"], x, y, x, y) for i in chosen.values()
            )
        else:
            entry["used_for"] = "resolve"
            selected = _smallest_hits(index, x, y, x, y, loc.layer)
            if not selected:
                entry["reason"] = "empty_area"
                unresolved.append(
                    {
                        "locator": loc.to_dict(),
                        "reason": "empty_area",
                        "message": _POINT_MESSAGES["empty_area"],
                    }
                )
            else:
                entry["resolved_to"] = record(selected)
        points.append(entry)

    if not chosen and not nets:
        status = "unresolved"
    elif unresolved:
        status = "partial"
    else:
        status = "resolved"
    return {
        "status": status,
        "ids": list(chosen),
        "resolved": {
            "footprints": sorted(footprints),
            "pads": sorted(pads),
            "nets": sorted(nets),
            "item_count": len(chosen),
        },
        "net_basis": net_basis,
        "unresolved": unresolved,
        "points": points,
    }
