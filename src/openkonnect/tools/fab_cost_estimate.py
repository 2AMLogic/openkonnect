"""MFG-04 ``fab_cost_estimate``: what the open board may cost to fabricate and assemble.

Partly built: assembly details are inferred from the PCB. Caller-supplied assembly
options are pending, because ``kct estimate cost`` (kicad-tools 0.39.0) takes
none, so an argument that is not :data:`ARGUMENTS` is refused, never dropped.

The SES-11 capture and writer put the editor's board, and copies of its project
files, into a temporary directory, and ``kct estimate cost`` runs on that
snapshot outside the session lock. Nothing here saves, reverts or selects, the
saved board file is not written, and the temporary directory is removed on every
path. The snapshot sits one level down in that directory because ``kct`` also
looks beside the board's parent (``../project.kct``).

The report has no assumptions field, so :func:`_assumptions` states them. Online
pricing is off unless asked for (``--no-lcsc``), and ``kct`` reads its LCSC cache
first, so a ``pricing_source`` of ``lcsc`` is never presented as a live price.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from collections import Counter
from collections.abc import Mapping
from importlib import resources
from typing import Any

from kicad_tools.manufacturers import get_all_manufacturer_names

from .. import errors as E
from ..errors import ErrorCode, OpenKonnectError
from ..kct import CommandResult, Runner, default_runner, find_kct
from ..session import Session
from .snapshot_board import (
    BoardCapture,
    Snapshot,
    capture_board,
    write_temporary_snapshot,
)

#: Bound on ``kct estimate cost``, in seconds. Reported in ``meta``.
ESTIMATE_TIMEOUT_S = 120.0

#: The arguments the tool takes. Any other is ``invalid_argument``.
ARGUMENTS = ("quantity", "mfr", "online_pricing")

#: ``kct``'s own default quantity.
DEFAULT_QUANTITY = 10
DEFAULT_MFR = "jlcpcb"

#: The manufacturer names the locked estimator's ``--mfr`` accepts.
MANUFACTURERS = tuple(get_all_manufacturer_names())

DESCRIPTION = (
    "Estimate the fabrication and assembly cost (kct estimate cost) of the board open in "
    "KiCad, unsaved changes included. An estimate, not a quote. Returns the itemised "
    "estimate (totals, breakdowns, per-part items) and the assumptions behind it. Partly "
    "built: assembly details are inferred from the PCB, and caller-supplied assembly "
    "options are pending (kicad-tools 0.39.0 offers none), so supplying one is refused. "
    "The schematic is not read, and DNP or exclude-from-BOM parts are still counted. "
    f"Optional quantity is a positive integer number of boards (default {DEFAULT_QUANTITY}). "
    f"Optional mfr names a manufacturer (default {DEFAULT_MFR}); only some have their own "
    "pricing table, and manufacturer.own_pricing_table says so. Optional online_pricing "
    "(default false) lets kct look up parts with an LCSC number; pricing reports each "
    "item's actual source, and lcsc may come from kct's cache, so it is not necessarily a "
    "live price. Nothing is saved and no files are left in the project."
)

_ESTIMATE_NOTE = (
    "An estimate from kicad-tools' built-in rates, not a quote. It covers PCB fabrication, "
    "components and assembly only."
)
_SCOPE_NOTE = (
    "kct estimated a temporary snapshot with copies of the project's .kicad_pro and "
    ".kicad_dru as saved on disk. The project's schematic, project.kct, fab_profile.json "
    "and other sidecar files were not read."
)
_OFFLINE_NOTE = "LCSC lookup was off, so every price is kct's category-based estimate."
_ONLINE_NOTE = (
    "LCSC lookup was allowed. Only parts with an LCSC number can be looked up. A source of "
    "lcsc may come from kct's cache, so it is not necessarily a live price; estimated means "
    "no price was obtained, and lookup_unavailable lists parts whose lookup could not be made."
)

_COSTS = (
    "pcb_cost_per_unit",
    "component_cost_per_unit",
    "assembly_cost_per_unit",
    "total_per_unit",
    "total_for_quantity",
)
_OUTPUT_TAIL = 2000


def _own_pricing_table(mfr: str) -> bool:
    """True if the estimator loads a table for ``mfr``; otherwise it uses its defaults."""
    return resources.files("kicad_tools.cost").joinpath("pricing", f"{mfr}.yaml").is_file()


def parse_arguments(arguments: Mapping[str, Any]) -> tuple[int, str, bool]:
    """``(quantity, mfr, online_pricing)`` from the arguments exactly as sent.

    Nothing is coerced: ``true``, ``1.5`` and ``"7"`` are not quantities. None
    means the default, as does an empty ``mfr``.
    """
    unknown = sorted(set(arguments) - set(ARGUMENTS))
    if unknown:
        raise E.invalid_argument(
            f"fab_cost_estimate does not take {', '.join(map(repr, unknown))}, so nothing was "
            "estimated. Caller-supplied assembly options are pending: kicad-tools 0.39.0 "
            "offers none, and assembly details are inferred from the PCB.",
            unknown=unknown,
            allowed=list(ARGUMENTS),
        )

    quantity = arguments.get("quantity")
    if quantity is None:
        quantity = DEFAULT_QUANTITY
    if type(quantity) is not int or quantity < 1:
        raise E.invalid_argument(
            "quantity must be a positive integer number of boards.", quantity=quantity
        )

    mfr = arguments.get("mfr")
    if mfr is None or mfr == "":
        mfr = DEFAULT_MFR
    # Stripped and lower-cased as kct itself reads --mfr.
    name = mfr.strip().lower() if isinstance(mfr, str) else None
    if name not in MANUFACTURERS:
        raise E.invalid_argument(
            "kct estimate has no such manufacturer. Use a name in details.allowed, or leave "
            "mfr out.",
            mfr=mfr,
            allowed=list(MANUFACTURERS),
        )

    online = arguments.get("online_pricing")
    if online is None:
        online = False
    if type(online) is not bool:
        raise E.invalid_argument("online_pricing must be true or false.", online_pricing=online)
    return quantity, name, online


def _failed(message: str, **details: Any) -> OpenKonnectError:
    return OpenKonnectError(ErrorCode.KICAD_TOOLS_FAILED, message, details=details)


def _require(ok: bool, what: str) -> None:
    if not ok:
        raise ValueError(what)


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _check_section(section: Any, name: str, numbers: tuple[str, ...]) -> None:
    for key in numbers:
        _require(_is_number(section[key]), f"{name}.{key} is not a number")


def _check_item(item: Any) -> None:
    _require(isinstance(item["reference"], str), "an item has no reference")
    _check_section(item, "items", ("quantity", "unit_cost", "extended_cost"))
    _require(isinstance(item["pricing_source"], str), "an item has no pricing_source")
    _require(type(item["lookup_unavailable"]) is bool, "an item has no lookup_unavailable")


def _read_report(res: CommandResult, quantity: int, mfr: str) -> dict[str, Any]:
    """``kct estimate cost``'s JSON, checked to be a complete estimate of what was asked."""
    tails = {
        "exit_code": res.returncode,
        "stdout_tail": res.stdout[-_OUTPUT_TAIL:],
        "stderr_tail": res.stderr[-_OUTPUT_TAIL:],
    }
    if res.returncode != 0:
        raise _failed("kct estimate cost failed, so there is no estimate. See details.", **tails)
    try:
        document = json.loads(res.stdout)
        _require(document["quantity"] == quantity, "the report is for another quantity")
        _require(document["manufacturer"] == mfr, "the report is for another manufacturer")
        _require(isinstance(document["currency"], str), "no currency")
        _check_section(document["summary"], "summary", _COSTS)
        for name in ("pcb", "assembly"):
            section = document[name]
            _check_section(section, name, ("cost_per_unit", "total_cost"))
            _require(isinstance(section["breakdown"], dict), f"no {name} breakdown")
            _require(isinstance(section["specs"], dict), f"no {name} specs")
        components = document["components"]
        _check_section(components, "components", ("cost_per_unit", "total_parts", "unique_parts"))
        _require(isinstance(components["breakdown"], dict), "no components breakdown")
        _require(isinstance(components["items"], list), "no component items")
        _require(len(components["items"]) == components["unique_parts"], "items are missing")
        for item in components["items"]:
            _check_item(item)
        for name in ("cost_drivers", "optimization_suggestions"):
            _require(isinstance(document[name], list), f"no {name}")
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        raise _failed(
            "The output of kct estimate cost could not be read in full, so there is no estimate.",
            reason=f"{type(e).__name__}: {e}",
            **tails,
        ) from None
    return document


def _estimate(
    snapshot: Snapshot, quantity: int, mfr: str, online: bool, runner: Runner, kct: str | None
) -> dict[str, Any]:
    kct_path = kct or find_kct()
    if kct_path is None:
        raise _failed(
            "The kct executable (kicad-tools) was not found. Install openkonnect with its "
            "dependencies."
        )
    argv = [kct_path, "estimate", "cost", snapshot.path, "--format", "json"]
    # Both are always passed: without --mfr, kct would take one from project files.
    argv += [f"--quantity={quantity}", f"--mfr={mfr}"]
    if not online:
        argv.append("--no-lcsc")
    try:
        res = runner(argv, ESTIMATE_TIMEOUT_S, snapshot.directory)
    except Exception as e:  # noqa: BLE001 - reported as a kct failure
        raise _failed("kct could not be run.", exception=f"{type(e).__name__}: {e}") from None
    if res.timed_out:
        hint = " Retry with online_pricing false." if online else ""
        raise OpenKonnectError(
            ErrorCode.TIMEOUT,
            f"kct estimate cost did not finish within {ESTIMATE_TIMEOUT_S:g} s, so there is no "
            f"estimate.{hint}",
            details={"timeout_s": ESTIMATE_TIMEOUT_S, "step": "estimate"},
        )
    return _read_report(res, quantity, mfr)


def _assumptions(mfr: str, own_table: bool) -> list[str]:
    """What the estimate takes for granted: ``kct``'s report does not say."""
    rates = (
        f"Rates come from kicad-tools' own pricing table for {mfr}."
        if own_table
        else f"kicad-tools has no pricing table for {mfr}, so its default (JLCPCB-like) rates "
        "are used."
    )
    return [
        "Assembly details are inferred from the PCB footprints (through-hole and BGA from "
        "footprint names, double-sided from parts on the back). No assembly options were "
        "supplied: none are accepted yet.",
        "The schematic was not read: the bill of materials is built from the board's "
        "footprints, and an LCSC number is picked up only from a footprint user text of the "
        "form C<digits>.",
        "DNP and exclude-from-BOM footprint attributes are not honoured: those parts are "
        "priced and assembled like any other.",
        rates,
        "Green solder mask and 1.6 mm thickness are assumed (the board's thickness is not "
        "read), and HASL finish unless the board's stackup names one.",
        "Board size is the bounding box of the outline; without an outline kct guesses it "
        "from the footprint positions.",
        "in_stock and is_basic are kct's defaults, not observations, for a part that was not "
        "looked up.",
    ]


def _result(report: dict[str, Any], mfr: str, online: bool) -> dict[str, Any]:
    items = report["components"]["items"]
    own_table = _own_pricing_table(mfr)
    return {
        "quantity": report["quantity"],
        "manufacturer": {"used": mfr, "own_pricing_table": own_table},
        "currency": report["currency"],
        "totals": report["summary"],
        "pcb": report["pcb"],
        "components": report["components"],
        "assembly": report["assembly"],
        "cost_drivers": report["cost_drivers"],
        "optimization_suggestions": report["optimization_suggestions"],
        "pricing": {
            "online_pricing": online,
            "sources": dict(Counter(item["pricing_source"] for item in items)),
            "lookup_unavailable": [i["reference"] for i in items if i["lookup_unavailable"]],
            "note": _ONLINE_NOTE if online else _OFFLINE_NOTE,
        },
        "assumptions": _assumptions(mfr, own_table),
    }


def fab_cost_estimate(
    session: Session,
    arguments: Mapping[str, Any] | None = None,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
) -> dict[str, Any]:
    """Run MFG-04 on ``arguments`` as the client sent them. Returns a result envelope."""
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()
    record: dict[str, Any] = {"quote": False, "estimate_note": _ESTIMATE_NOTE}

    def done(error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "estimate_timeout_s": ESTIMATE_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **record, "meta": meta}

    try:
        # Refuse a bad argument before touching KiCad.
        quantity, mfr, online = parse_arguments(arguments or {})
        r = session.run_tool(lambda s: {"capture": capture_board(s)})
        ipc_meta = r["meta"]
        if not r["ok"]:
            return done(r["error"])
        capture: BoardCapture = r["capture"]
        with tempfile.TemporaryDirectory(prefix="openkonnect-estimate-") as root:
            snapshot = write_temporary_snapshot(capture, os.path.join(root, "board"))
            record.update(
                source="snapshot",
                board={"path": capture.board_path, "project_dir": capture.project_dir},
                snapshot={
                    "id": snapshot.id,
                    "time": capture.time.isoformat(timespec="milliseconds"),
                    "sha256": snapshot.sha256,
                },
                project_files={
                    "copied": [c["source"] for c in snapshot.copied],
                    "missing": snapshot.missing,
                },
                scope_note=_SCOPE_NOTE,
            )
            report = _estimate(snapshot, quantity, mfr, online, runner or default_runner, kct)
        record.update(_result(report, mfr, online))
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
