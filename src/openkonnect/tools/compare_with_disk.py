"""SES-12 ``compare_with_disk``: how the open board differs from its saved file.

Two comparisons, strongest first:

1. The SES-11 capture already compares the editor's text with the saved file
   (:func:`~openkonnect.board_state.editor_match`). Equal text means the same
   board: ``differs`` is ``False`` and nothing more runs.
2. Otherwise :func:`~openkonnect.tools.snapshot_board.write_snapshot` writes the
   editor text into a temporary directory, and ``kct pcb diff`` compares it item
   by item with a copy of the saved file, outside the session lock. ``kct``
   compares only part of a board, so it can show a difference (``True``) but not
   the absence of one: no items is ``"unknown"`` (C-5).

The copy holds the bytes whose hash the capture took, so a save in KiCad while
the call runs cannot make the diff and the reported hash disagree. The temporary
directory is removed on every path. Nothing here saves, reverts or selects.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any

from .. import errors as E
from ..board_state import read_bytes, sha256_bytes
from ..errors import ErrorCode, OpenKonnectError
from ..kct import Runner, default_runner, find_kct
from ..kicad_text import MATCH_BYTES, MATCH_CANONICAL
from ..session import Session
from .common import str_list
from .snapshot_board import BoardCapture, capture_board, write_snapshot

#: The ``kinds`` vocabulary, and the ``kct pcb diff`` item kinds each one covers.
KIND_GROUPS: dict[str, tuple[str, ...]] = {
    "footprints": ("footprint", "pad"),
    "copper": ("segment", "arc", "via"),
    "zones": ("zone", "zone_fill"),
    "graphics": ("graphic",),
}
KINDS = tuple(KIND_GROUPS)
_GROUP_OF = {kct_kind: group for group, members in KIND_GROUPS.items() for kct_kind in members}

#: Bound on ``kct pcb diff``, in seconds. Reported in ``meta``.
DIFF_TIMEOUT_S = 60.0

BASIS_KCT = "kct_pcb_diff"
#: ``basis`` when no comparison could be made.
BASIS_NONE = "none"

DESCRIPTION = (
    "Say whether, and how, the board open in KiCad (unsaved changes included) differs from "
    "its saved .kicad_pcb. Nothing is saved or changed, and no files are left behind. "
    f"Optional kinds limits the comparison: {', '.join(KINDS)}. differs is true, false or "
    "'unknown'; basis and basis_note say how it was decided. false only when the editor's "
    "text equals the file (basis 'bytes' or 'canonical'). Otherwise kct pcb diff compares "
    "them item by item (bounded by meta.diff_timeout_s): it covers only part of a board, so "
    "finding nothing is 'unknown', not a match. summary lists what was added (editor only), "
    "removed (saved file only), moved or changed: footprints by refdes, pads as REF.PAD, "
    "copper, zones and graphics by id."
)

_TEXT_NOTES = {
    MATCH_BYTES: "The editor's board text is byte-identical to the saved file.",
    MATCH_CANONICAL: (
        "The editor's board text equals the saved file token for token apart from the "
        "differences this KiCad version's save makes (whitespace, per-footprint version and "
        "generator lines)."
    ),
}
_DIRECTION = "'added' is in the editor only, 'removed' in the saved file only."
_COVERAGE = (
    "kct pcb diff does not compare the whole board: for example board text, board setup and "
    "thickness, footprint field placement and most zone settings are not compared."
)


class _NotCompared(Exception):
    """The boards could not be compared; the message is the ``basis_note``."""


def parse_kinds(kinds: Any) -> list[str]:
    """The ``kinds`` argument as a deduped list; ``None`` or ``[]`` means every kind."""
    if kinds is None or kinds == []:
        return list(KINDS)
    message = f"kinds must be a list of item kinds: {', '.join(KINDS)}."
    items = str_list(kinds, message=message, allowed=list(KINDS))
    bad = [k for k in items if k not in KIND_GROUPS]
    if bad:
        raise E.invalid_argument(
            f"Unknown item kind(s): {', '.join(bad)}.", unknown=bad, allowed=list(KINDS)
        )
    return list(dict.fromkeys(items))


def _empty_summary(kinds: list[str]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for group in kinds:
        entry: dict[str, Any] = {"added": [], "removed": [], "changed": []}
        if group == "footprints":
            entry["moved"] = []
            entry["pads"] = {"added": [], "removed": [], "changed": []}
        summary[group] = entry
    return summary


def _add_item(summary: dict[str, Any], item: dict[str, Any]) -> None:
    """File one ``kct pcb diff`` item under its group, if that group was asked for."""
    kind, status, key = item["kind"], item["status"], item["key"]
    group = summary.get(_GROUP_OF[kind])
    if group is None:
        return
    if kind == "pad":
        # kct keys a pad REF/PAD; C-2 writes it REF.PAD.
        group["pads"][status].append(key.replace("/", ".", 1))
    elif kind == "footprint":
        if status != "changed":
            group[status].append(key)
            return
        before, after = item["before"], item["after"]
        if any(before[f] != after[f] for f in ("position", "rotation", "layer")):
            group["moved"].append(key)
        if any(before[f] != after[f] for f in ("lib", "value")):
            group["changed"].append(key)
    else:
        ref = {"id": key.removesuffix("/fill"), "kind": kind, "layer": item["layer"]}
        if kind != "graphic":
            ref["net"] = item["net"]
        group[status].append(ref)


def _read_diff(
    saved: str, snapshot: str, cwd: str, runner: Runner, kct: str | None
) -> list[dict[str, Any]]:
    """The items ``kct pcb diff`` reports from ``saved`` to ``snapshot``."""
    kct_path = kct or find_kct()
    if kct_path is None:
        raise _NotCompared("The kct executable (kicad-tools) was not found on PATH.")
    argv = [kct_path, "pcb", "diff", "--format", "json", saved, snapshot]
    try:
        res = runner(argv, DIFF_TIMEOUT_S, cwd)
    except Exception as e:  # noqa: BLE001 - a diff that cannot run is "unknown"
        raise _NotCompared(f"kct could not be run ({type(e).__name__}: {e}).") from None
    if res.timed_out:
        raise _NotCompared(f"kct pcb diff did not finish within {DIFF_TIMEOUT_S:g} s.")
    # 0: no differences. 2: differences. 1: a side could not be loaded.
    if res.returncode not in (0, 2):
        raise _NotCompared(
            f"kct pcb diff failed with exit code {res.returncode} (1 means it could not load "
            f"one of the boards): {res.stderr.strip()[-1000:]}"
        )
    try:
        items = json.loads(res.stdout)["items"]
        if bool(items) != (res.returncode == 2):
            raise ValueError("the items and the exit code disagree")
    except (ValueError, KeyError, TypeError) as e:
        raise _NotCompared(f"The output of kct pcb diff could not be read ({e}).") from None
    return items


def _not_compared(why: str) -> dict[str, Any]:
    return {"differs": "unknown", "basis": BASIS_NONE, "basis_note": why}


def _diff_result(items: list[dict[str, Any]], kinds: list[str]) -> dict[str, Any]:
    """``differs``, its basis and the summary, from the items ``kct`` reported."""
    summary = _empty_summary(kinds)
    try:
        for item in items:
            _add_item(summary, item)
        groups = {_GROUP_OF[item["kind"]] for item in items}
    except (KeyError, TypeError, AttributeError) as e:
        raise _NotCompared(f"The output of kct pcb diff could not be read ({e!r}).") from None
    others = [g for g in KINDS if g in groups and g not in kinds]
    if groups.intersection(kinds):
        differs: bool | str = True
        note = f"kct pcb diff found differences. {_DIRECTION} {_COVERAGE}"
    else:
        differs = "unknown"
        where = "in the kinds asked for" if others else "between the two boards"
        note = (
            f"kct pcb diff found no differences {where}, but the editor's text is not shown "
            f"equal to the saved file, so this is not a match. {_COVERAGE}"
        )
    if others:
        note += f" It found differences in kinds not asked for: {', '.join(others)}."
    return {
        "differs": differs,
        "basis": BASIS_KCT,
        "basis_note": note,
        "summary": summary,
        "other_kinds_differ": others,
    }


def _compare(
    capture: BoardCapture, kinds: list[str], runner: Runner, kct: str | None
) -> dict[str, Any]:
    if capture.saved_sha256 is None:
        return _not_compared(
            "The board's file is no longer on disk, so there is nothing to compare with."
        )
    if capture.match is not None:
        return {
            "differs": False,
            "basis": capture.match,
            "basis_note": _TEXT_NOTES[capture.match],
            "summary": _empty_summary(kinds),
        }
    try:
        with tempfile.TemporaryDirectory(prefix="openkonnect-compare-") as directory:
            data = read_bytes(capture.board_path)
            if data is None or sha256_bytes(data) != capture.saved_sha256:
                raise _NotCompared(
                    "The saved file changed while openkonnect was comparing it. Call again."
                )
            saved = os.path.join(directory, "saved.kicad_pcb")
            with open(saved, "xb") as f:
                f.write(data)
            snapshot = write_snapshot(capture, directory)
            return _diff_result(
                _read_diff(saved, snapshot.path, directory, runner, kct), list(kinds)
            )
    except _NotCompared as e:
        return _not_compared(str(e))
    except OpenKonnectError as e:  # from write_snapshot
        return _not_compared(
            f"The snapshot could not be written ({e.details.get('path', 'temporary directory')}: "
            f"{e.details.get('exception')})."
        )
    except OSError as e:
        return _not_compared(f"A file needed for the comparison could not be used ({e}).")


def _capture(session: Session) -> dict[str, Any]:
    """The SES-11 capture; a board that cannot be captured is a reason, not an error."""
    try:
        return {"capture": capture_board(session)}
    except OpenKonnectError as err:
        if err.code is not ErrorCode.UNSUPPORTED_ON_THIS_KICAD:
            raise
        return {"capture": None, "why": err.message}
    except OSError as e:
        return {"capture": None, "why": f"The saved file could not be read ({e})."}


def compare_with_disk(
    session: Session,
    kinds: Any = None,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
) -> dict[str, Any]:
    """Run SES-12. Returns a complete result envelope."""
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()
    record: dict[str, Any] = {}

    def done(error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "diff_timeout_s": DIFF_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **record, "meta": meta}

    try:
        # Refuse a bad argument before touching KiCad.
        wanted = parse_kinds(kinds)
        r = session.run_tool(_capture)
        ipc_meta = r["meta"]
        if not r["ok"]:
            return done(r["error"])
        record["kinds"] = wanted
        capture: BoardCapture | None = r["capture"]
        if capture is None:
            record.update(_not_compared(r["why"]))
            return done()
        record.update(
            source="live_editor",
            board={"path": capture.board_path, "project_dir": capture.project_dir},
            time=capture.time.isoformat(timespec="milliseconds"),
            saved_file={
                "path": capture.board_path,
                "exists": capture.saved_sha256 is not None,
                "sha256": capture.saved_sha256,
            },
        )
        record.update(_compare(capture, wanted, runner or default_runner, kct))
    except OpenKonnectError as err:
        return done(err.to_dict())
    except Exception as exc:  # never leak a raw exception to the client
        return done(
            OpenKonnectError(
                ErrorCode.INTERNAL,
                "openkonnect hit an unexpected error. Retry; if it persists, report it with "
                "these details.",
                details={"exception": type(exc).__name__, "exception_message": str(exc)},
            ).to_dict()
        )
    return done()
