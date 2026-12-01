"""SES-09 ``show_findings``: point the user at the items kicad-tools findings concern.

Takes the versioned finding payload a finding-emitting ``kct`` command prints
with ``--format json`` (``kct check``, ``kct drc``, ``kct detect-mistakes``,
``kct net-status``, or the ``measure_clearance`` MCP tool): every emitter
spreads ``schema_version`` and a ``findings`` array into its JSON. That array
alone, a bare findings array, or one finding is accepted too. Each finding's
locators (references, ``REF.PAD`` names, net names, a point or bbox in the
file frame, a layer) are read from the finding's explicit fields
(``findings.py``), resolved against the live board, and the resolved items
are **selected** in the PCB editor (replace semantics).

KiCad 10 gap (spec limitation 7, SES-14, SES-15): kicad-python 0.8 documents
no request to zoom the view or highlight a net. The only route is
``KiCad.run_action``, which kicad-python marks unstable and not for general
use, and this tool does not call it. ``mode`` ``highlight``/``both`` and
``zoom: true`` therefore report ``unsupported_on_this_kicad`` for that part,
while the selection still happens; the editor draws the selection
highlighted.

How locators become items:

* a reference designator selects the footprint; ``REF.PAD`` selects the pad;
* a net selects its copper (tracks, arcs, vias, zones). A net with no copper
  is represented by the finding's own pads on it if it names any, else by all
  of the net's pads;
* when the finding resolved no name and carries a ``bbox``, the smallest
  item(s) whose bounding box overlaps that region are selected;
* otherwise a point is used only when the finding resolved no name: it
  selects the smallest item whose bounding box contains it (on the finding's
  layer, when given). Otherwise it is checked against the resolved items.

A point is optional. A finding whose point is null, missing or not an
``(x, y)`` pair is resolved from its references, pads and nets alone, or
from the region its ``bbox`` spans when no name resolved; its result has
``has_point: false`` and a ``point_note`` saying which, and whether a
bbox was only checked against the resolved items (or matched none), and
no coordinate is invented. A finding with no point, no bbox and no name
is reported ``unresolved`` with a ``no_locator`` reason and no
``point_note``; the rest of the payload is still resolved and shown.
"""

from __future__ import annotations

import hashlib
import json
import weakref
from typing import Any

from .. import errors as E
from ..board_state import file_state, read_board_text, text_sha256
from ..session import Session
from . import findings as F
from .common import require_board
from .get_selection import describe_selection
from .resolve_findings import BoardIndex, _point_note, resolve

DESCRIPTION = (
    "Point the user at kicad-tools findings in KiCad's PCB editor: resolve each finding's "
    "locators (reference designators, 'REF.PAD', net names, a point or region) against the "
    "live board and select the affected items (replacing the selection). findings is the "
    "versioned JSON a finding-emitting kct command printed with --format json (kct check, "
    "kct drc, kct detect-mistakes, kct net-status, or the measure_clearance MCP tool), its "
    "findings array, a bare findings array, or one finding. mode: select | highlight | both; "
    "focus: 'all', a finding index, 'next' or 'previous'; zoom: true/false. On KiCad 10 "
    "there is no documented zoom or net-highlight API, so highlight and zoom report "
    "unsupported_on_this_kicad while the selection still happens. Per finding the result "
    "lists the resolved items, the locators that did not resolve with a reason, and the "
    "action taken, plus totals. Findings whose pcb_sha256 no longer matches the board are "
    "still resolved and flagged possibly_stale. A finding's point is optional: one with a "
    "null or missing point is resolved from its names or its bbox region and reported "
    "with has_point false."
)

MODES = ("select", "highlight", "both")

NO_LOCATOR_MESSAGE = (
    "The finding carries no locator: no reference, pad or net, and its point and "
    "bbox are null, missing or not well formed. Nothing could be selected for it; "
    "the other findings were still resolved."
)

_CURSORS: weakref.WeakKeyDictionary[Session, dict[str, Any]] = weakref.WeakKeyDictionary()


# -- input --------------------------------------------------------------------


def _fingerprint(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, default=lambda o: repr(o))
    return hashlib.sha256(raw.encode()).hexdigest()


def split_input(findings: Any) -> tuple[list[Any], str | None]:
    """The finding list and the input board hash (``pcb_sha256``), if any.

    ``findings`` may be the whole JSON object a kct command printed (its
    ``findings`` array is taken; the command's other keys are left alone),
    a bare findings array, one finding, or that JSON as a string. An
    envelope claiming a ``schema_version`` this tool does not read is
    refused with the observed and supported versions.
    """
    if isinstance(findings, str):
        try:
            findings = json.loads(findings)
        except ValueError as e:
            raise E.invalid_argument(f"findings is not valid JSON: {e}") from None
    input_hash = None
    if isinstance(findings, dict):
        input_hash = findings.get("pcb_sha256")
        input_hash = input_hash if isinstance(input_hash, str) and input_hash else None
        version = findings.get("schema_version")
        if version is not None and version != F.SUPPORTED_SCHEMA_VERSION:
            raise E.invalid_argument(
                f"findings carries schema_version {version!r}; this tool reads schema "
                f"version {F.SUPPORTED_SCHEMA_VERSION}.",
                observed_schema_version=version,
                supported_schema_version=F.SUPPORTED_SCHEMA_VERSION,
            )
        array = findings.get("findings")
        if isinstance(array, list):
            return array, input_hash
        if F.is_finding(findings):
            return [findings], input_hash
        raise E.invalid_argument(
            "findings is a JSON object whose 'findings' key is not an array of versioned "
            "kicad-tools findings. Pass the output of a supported kct command printed with "
            "--format json, a findings array, or one finding.",
            observed_schema_version=version,
            supported_schema_version=F.SUPPORTED_SCHEMA_VERSION,
        )
    if isinstance(findings, list):
        return findings, None
    if F.is_finding(findings):
        return [findings], None
    raise E.invalid_argument(
        "findings must be a kct --format json object, a findings array, or one versioned "
        "kicad-tools finding.",
        got=type(findings).__name__,
    )


def extract_all(items: list[Any]) -> list[list[F.Locator]]:
    """Each finding's locators; an empty list for a finding that carries none.

    A versioned finding with no reference, pad or net and a null, missing or
    malformed point and bbox is not a payload error: it degrades to an empty
    locator list, and that one finding is reported ``unresolved``
    (``no_locator``) while the rest of the payload is still resolved and
    shown. Only an element that is not a versioned finding at all is refused.
    """
    out = []
    for i, finding in enumerate(items):
        try:
            locs = F.read(finding)
        except F.Unrecognised as u:
            d = F.as_dict(finding)
            raise E.invalid_argument(
                f"Finding {i} is not a versioned kicad-tools finding: {u.reason}.",
                index=i,
                observed_schema_version=d.get("schema_version") if d else None,
                supported_schema_version=F.SUPPORTED_SCHEMA_VERSION,
            ) from None
        out.append(locs)
    return out


def parse_focus(focus: Any, n: int) -> str | int:
    if isinstance(focus, bool):
        raise E.invalid_argument("focus must be 'all', 'next', 'previous' or an index.")
    if isinstance(focus, str) and focus.strip().lstrip("-").isdigit():
        focus = int(focus.strip())
    if isinstance(focus, int):
        if not 0 <= focus < n:
            raise E.invalid_argument(
                f"focus index {focus} is out of range for {n} finding(s).", index=focus, count=n
            )
        return focus
    if focus in ("all", "next", "previous"):
        return focus
    raise E.invalid_argument(
        "focus must be 'all', 'next', 'previous' or a finding index.", got=focus
    )


# -- staleness ----------------------------------------------------------------


def staleness(session: Session, ref: Any, input_hash: str | None) -> dict[str, Any]:
    if input_hash is None:
        return {
            "possibly_stale": False,
            "input_hash": None,
            "basis": "The findings carry no input hash (pcb_sha256), so staleness is not known.",
        }
    # A board that has never been saved has no file to compare against.
    disk = file_state(ref.path).get("sha256") if ref.path is not None else None
    if disk == input_hash:
        return {
            "possibly_stale": False,
            "input_hash": input_hash,
            "matches": "saved_file",
            "basis": "The findings were computed from the board file as it is now on disk. "
            "Unsaved editor changes since then cannot be ruled out on KiCad 10.",
        }
    text = read_board_text(session, ref)
    if text is not None and text_sha256(text) == input_hash:
        return {
            "possibly_stale": False,
            "input_hash": input_hash,
            "matches": "editor",
            "basis": "The findings were computed from the board as the editor holds it now.",
        }
    return {
        "possibly_stale": True,
        "input_hash": input_hash,
        "matches": None,
        "saved_file_sha256": disk,
        "basis": "The input hash matches neither the saved board file nor the editor's "
        "board; the board changed after the findings were computed. They were still "
        "resolved against the current board.",
    }


# -- the tool -----------------------------------------------------------------


def _focus_indices(
    session: Session, focus: str | int, n: int, items: list[Any]
) -> tuple[range, dict[str, Any]]:
    if focus == "all":
        return range(n), {"requested": "all"}
    fingerprint = _fingerprint(items)
    if isinstance(focus, int):
        _CURSORS[session] = {"fingerprint": fingerprint, "index": focus}
        return range(focus, focus + 1), {"requested": focus, "index": focus}
    cur = _CURSORS.get(session)
    same = cur is not None and cur["fingerprint"] == fingerprint
    wrapped = False
    if focus == "next":
        i = cur["index"] + 1 if same else 0
        if i >= n:
            i, wrapped = 0, True
    else:
        i = cur["index"] - 1 if same else n - 1
        if i < 0:
            i, wrapped = n - 1, True
    _CURSORS[session] = {"fingerprint": fingerprint, "index": i}
    return range(i, i + 1), {
        "requested": focus,
        "index": i,
        "wrapped": wrapped,
        "cursor": "continued" if same else "started (new or changed finding list)",
    }


def _unsupported(mode: str, zoom: bool) -> list[dict[str, Any]]:
    out = []
    if mode in ("highlight", "both"):
        err = E.unsupported(
            "KiCad 10's IPC API documents no net-highlight request (kicad-python 0.8 has "
            "none; the unstable run_action route is not used). The items were selected "
            "instead, and the editor draws the selection highlighted.",
            spec="SES-15",
        )
        out.append({"part": "highlight", "error": err.to_dict(), "fallback": "selected"})
    if zoom:
        err = E.unsupported(
            "KiCad 10's IPC API documents no zoom or view request (kicad-python 0.8 has "
            "none; the unstable run_action route is not used). The view was not moved.",
            spec="SES-14",
        )
        out.append({"part": "zoom", "error": err.to_dict(), "fallback": "none"})
    return out


def show_findings(
    session: Session,
    findings: Any,
    mode: str = "select",
    focus: Any = "all",
    zoom: bool = False,
) -> dict[str, Any]:
    if mode not in MODES:
        raise E.invalid_argument(f"mode must be one of {', '.join(MODES)}.", got=mode)
    items, input_hash = split_input(findings)
    if not items:
        raise E.invalid_argument("findings is empty: there is nothing to show.")
    extracted = extract_all(items)
    focus_v = parse_focus(focus, len(items))

    ref = require_board(session)
    index = BoardIndex(session.call(lambda b: b.board_index(ref)))
    stale = staleness(session, ref, input_hash)
    focused, focus_info = _focus_indices(session, focus_v, len(items), items)

    per: list[dict[str, Any]] = []
    ids: list[str] = []
    for i, locs in enumerate(extracted):
        d = F.as_dict(items[i]) or {}
        r = resolve(index, locs)
        if not locs:
            r["unresolved"] = [
                {"locator": None, "reason": "no_locator", "message": NO_LOCATOR_MESSAGE}
            ]
        in_focus = i in focused
        if in_focus:
            ids.extend(x for x in r["ids"] if x not in ids)
        has_point = any(p.get("kind") == "point" for p in r["points"])
        point_note = None if has_point else _point_note(r["points"], r["resolved"])
        per.append(
            {
                "index": i,
                "rule_id": d.get("rule_id"),
                "severity": d.get("severity"),
                "waived": bool(d.get("waived", False)),
                "status": r["status"],
                "resolved": r["resolved"],
                "net_basis": r["net_basis"],
                "unresolved": r["unresolved"],
                "points": r["points"],
                "has_point": has_point,
                **({} if has_point or point_note is None else {"point_note": point_note}),
                "possibly_stale": stale["possibly_stale"],
                "_ids": r["ids"],
                "_focus": in_focus,
            }
        )

    selection: dict[str, Any] | None = None
    if ids:
        session.call(lambda b: b.set_selection(ref, ids))
        after = session.call(lambda b: b.selection(ref, None))
        observed = {i["id"] for i in after["items"] if i.get("id")}
        described = describe_selection(after)
        selection = {
            "footprints": described["footprints"],
            "pads": described["pads"],
            "nets": described["nets"],
            "count": described["count"],
            "bbox": described["bbox"],
            "frame_offset": described["frame_offset"],
            "requested_items": len(ids),
            "missing_after_select": [x for x in ids if x not in observed],
        }
    for f in per:
        fids, in_focus = f.pop("_ids"), f.pop("_focus")
        if not in_focus:
            f["action"] = "not_focused"
        elif not fids:
            f["action"] = "nothing_to_select"
        else:
            f["action"] = "selected"

    totals = {
        "findings": len(per),
        "resolved": sum(f["status"] == "resolved" for f in per),
        "partial": sum(f["status"] == "partial" for f in per),
        "unresolved": sum(f["status"] == "unresolved" for f in per),
        "focused": len(focused),
        "selected_items": len(ids),
        "possibly_stale": len(per) if stale["possibly_stale"] else 0,
    }
    return {
        "source": "live_editor",
        "board": {"path": ref.path},
        "mode": mode,
        "zoom": bool(zoom),
        "focus": focus_info,
        "selection_changed": bool(ids),
        "selection_note": (
            "The editor selection was replaced with the focused findings' items."
            if ids
            else "Nothing resolved in the focused findings, so the selection was left as it was."
        ),
        "selection": selection,
        "unsupported": _unsupported(mode, bool(zoom)),
        "staleness": stale,
        "findings": per,
        "totals": totals,
    }
