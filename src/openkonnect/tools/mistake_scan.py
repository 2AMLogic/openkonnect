"""REV-04 ``mistake_scan``: common design mistakes on the open board, unsaved edits included.

The SES-11 capture and writer put the editor's board, and copies of its project
files, into a temporary directory, and ``kct detect-mistakes`` runs on that
snapshot outside the session lock. Nothing here saves, reverts or selects, the
saved board file is not written, and the temporary directory is removed on every
path. The snapshot sits one level down in that directory because ``kct`` also
looks beside the board's parent (``../project.kct``, ``../output/``).

``kct detect-mistakes`` takes one ``--category`` (a repeated flag keeps only the
last, observed in kicad-tools 0.39.0), so each requested category is a run of its
own. The accepted names, and how many checks each has, come from
``--list-categories``.

A result is feedback, never sign-off (``signoff: false``). Its top-level
``schema_version``, ``pcb_sha256`` and ``findings`` are what ``show_findings``
reads, so the whole result passes to it unchanged. A check that did not run
produces no findings, so coverage is reported beside them,
``categories_not_checked`` names every category in scope in which nothing ran,
and output that cannot be read in full is an error rather than an empty list.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from .. import errors as E
from ..errors import ErrorCode, OpenKonnectError
from ..kct import CommandResult, Runner, default_runner, find_kct
from ..session import Session
from . import findings as F
from .common import str_list
from .snapshot_board import (
    BoardCapture,
    Snapshot,
    capture_board,
    write_temporary_snapshot,
)

#: Bound on all the ``kct`` runs of one call together, in seconds. Reported in ``meta``.
SCAN_TIMEOUT_S = 120.0

#: The most findings one result lists. ``counts`` always covers all of them.
MAX_FINDINGS = 100

DESCRIPTION = (
    "Look for common PCB design mistakes (kct detect-mistakes), for example a thin power "
    "trace, on the board open in KiCad, unsaved changes included. Each finding explains "
    "itself. Feedback, never sign-off: every result has signoff false. Nothing is saved and "
    "no files are left behind. Optional categories restricts the scan to those categories "
    "(for example ['power_trace', 'connectivity']); without it every category is scanned, "
    "and an unknown name is refused with the accepted ones. The whole result can be passed "
    "to show_findings as findings, when it has any, to select the affected items. At most "
    f"{MAX_FINDINGS} findings are listed, errors first; truncated says so and counts covers "
    "all of them. An empty findings list is not a pass: check coverage_complete, coverage "
    "(each check, whether it ran and why not) and categories_not_checked (categories in "
    "which nothing ran)."
)

_SCOPE_NOTE = (
    "kct scanned a temporary snapshot with copies of the project's .kicad_pro and "
    ".kicad_dru as saved on disk. The project's schematic, project.kct, waivers and other "
    "sidecar files were not read, so checks that need the schematic are incomplete."
)
_COMPLETE_NOTE = (
    "Every check in scope ran. They look for common mistakes only, so this is not sign-off."
)
_INCOMPLETE_NOTE = (
    "Coverage is incomplete: not everything in scope was checked (see coverage and "
    "categories_not_checked), so a lack of findings does not mean the board is free of "
    "mistakes."
)
_NO_CHECK = "kicad-tools has no check in this category."
_NONE_RAN = "No check in this category ran to completion; see coverage."

_LISTED = re.compile(r"^([a-z0-9_]+)\n  .*\n  Checks: (\d+)$", re.M)
_TOTAL = re.compile(r"^Total categories: (\d+)$", re.M)
_STATUSES = ("ran", "incomplete")
_OUTPUT_TAIL = 2000

#: Runs ``kct detect-mistakes`` with these arguments, within the call's time budget.
Scan = Callable[[list[str]], CommandResult]


def parse_categories(categories: Any) -> list[str] | None:
    """The ``categories`` argument as names, or None for "every category"."""
    if categories is None or categories == "" or categories == []:
        return None
    names = str_list(
        categories,
        message="categories must be a list of category names, for example ['power_trace'].",
        strip=True,
        categories=categories,
    )
    return list(dict.fromkeys(n.lower() for n in names))


def _failed(message: str, **details: Any) -> OpenKonnectError:
    return OpenKonnectError(ErrorCode.KICAD_TOOLS_FAILED, message, details=details)


def _tails(res: CommandResult) -> dict[str, Any]:
    return {
        "exit_code": res.returncode,
        "stdout_tail": res.stdout[-_OUTPUT_TAIL:],
        "stderr_tail": res.stderr[-_OUTPUT_TAIL:],
    }


def _scanner(runner: Runner, kct: str | None, cwd: str) -> Scan:
    """A :data:`Scan` whose runs share :data:`SCAN_TIMEOUT_S`."""
    kct_path = kct or find_kct()
    if kct_path is None:
        raise _failed(
            "The kct executable (kicad-tools) was not found. Install openkonnect with its "
            "dependencies."
        )
    spent = 0.0

    def run(args: list[str]) -> CommandResult:
        nonlocal spent
        timed_out = OpenKonnectError(
            ErrorCode.TIMEOUT,
            f"kct detect-mistakes did not finish within {SCAN_TIMEOUT_S:g} s, so there is no "
            "result. Scan fewer categories.",
            details={"timeout_s": SCAN_TIMEOUT_S, "step": "detect-mistakes"},
        )
        remaining = SCAN_TIMEOUT_S - spent
        if remaining <= 0:
            raise timed_out
        started = time.monotonic()
        try:
            res = runner([kct_path, "detect-mistakes", *args], remaining, cwd)
        except Exception as e:  # noqa: BLE001 - reported as a kct failure
            raise _failed("kct could not be run.", exception=f"{type(e).__name__}: {e}") from None
        spent += time.monotonic() - started
        if res.timed_out:
            raise timed_out
        return res

    return run


def _list_categories(scan: Scan) -> dict[str, int]:
    """``{category: number of checks}`` from ``--list-categories``, in ``kct``'s order."""
    res = scan(["--list-categories"])
    listed = {name: int(checks) for name, checks in _LISTED.findall(res.stdout)}
    total = _TOTAL.search(res.stdout)
    if res.returncode != 0 or not listed or total is None or int(total[1]) != len(listed):
        raise _failed(
            "The category list of kct detect-mistakes could not be read, so the board was "
            "not scanned.",
            **_tails(res),
        )
    return listed


def _is_scan_finding(finding: Any) -> bool:
    return F.is_finding(finding) and all(
        isinstance(finding.get(k), str) for k in ("rule_id", "severity", "message")
    )


def _is_coverage(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and isinstance(entry["check_name"], str)
        and isinstance(entry["category"], str)
        and entry["status"] in _STATUSES
        and isinstance(entry["reason"], str | None)
    )


def parse_report(
    document: Any, returncode: int, expected: dict[str, int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """``(findings, coverage, coverage_complete)`` of one decoded ``detect-mistakes`` report.

    Shared with PLC-01. ``expected`` is the number of checks of each category the
    run covered. Raises ``KeyError``, ``TypeError``, ``AttributeError`` or
    ``ValueError`` when the report cannot be read or contradicts itself.
    """
    if document["schema_version"] != F.SUPPORTED_SCHEMA_VERSION:
        raise ValueError(f"findings schema_version {document['schema_version']!r}")
    found = document["findings"]
    if not isinstance(found, list) or not all(map(_is_scan_finding, found)):
        raise ValueError("findings is not a list of findings")
    summary = document["summary"]
    counted = sum(summary[k] for k in ("errors", "warnings", "info", "waived"))
    if counted != len(found):
        raise ValueError(f"the summary counts {counted} findings and {len(found)} are listed")
    if returncode == 1 and not summary["errors"]:
        raise ValueError("exit code 1 with no errors")
    coverage = document["coverage"]
    if not isinstance(coverage, list) or not all(map(_is_coverage, coverage)):
        raise ValueError("coverage is not a list of check outcomes")
    ran = Counter(entry["category"] for entry in coverage)
    if ran != Counter(expected):
        raise ValueError(f"coverage has {dict(ran)} checks, expected {expected}")
    complete = document["coverage_complete"]
    if not isinstance(complete, bool):
        raise ValueError("coverage_complete is not true or false")
    return found, coverage, complete


def _read_report(
    res: CommandResult, expected: dict[str, int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """:func:`parse_report` of one run, with its failures as tool errors."""
    # 0: no errors found. 1: errors found, or kct could not scan the board.
    if res.returncode not in (0, 1):
        raise _failed("kct detect-mistakes failed, so there is no result.", **_tails(res))
    try:
        return parse_report(json.loads(res.stdout), res.returncode, expected)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        raise _failed(
            "The output of kct detect-mistakes could not be read, so there is no result.",
            reason=f"{type(e).__name__}: {e}",
            **_tails(res),
        ) from None


def _scan_snapshot(
    scan: Scan, snapshot: Snapshot, requested: list[str] | None, listed: dict[str, int]
) -> dict[str, Any]:
    """The coverage and findings parts of the result."""
    # kct's order, so the order of the request does not change the result.
    scope = [c for c in listed if requested is None or c in requested]
    base = [snapshot.path, "--format", "json"]
    # (extra arguments, the categories that run covers)
    runs = [([], scope)] if requested is None else [([f"--category={c}"], [c]) for c in scope]
    found: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    complete = True
    for extra, categories in runs:
        expected = {c: listed[c] for c in categories if listed[c]}
        part, covered, part_complete = _read_report(scan(base + extra), expected)
        found += part
        coverage += covered
        complete = complete and part_complete
    ran = {entry["category"] for entry in coverage if entry["status"] == "ran"}
    not_checked = [
        {"category": c, "reason": _NONE_RAN if listed[c] else _NO_CHECK}
        for c in scope
        if c not in ran
    ]
    complete = complete and not not_checked and all(entry["status"] == "ran" for entry in coverage)
    return {
        "scope": {"requested": requested, "categories": scope},
        "coverage": coverage,
        "categories_not_checked": not_checked,
        "coverage_complete": complete,
        "coverage_note": _COMPLETE_NOTE if complete else _INCOMPLETE_NOTE,
        "scope_note": _SCOPE_NOTE,
        "schema_version": F.SUPPORTED_SCHEMA_VERSION,
        "pcb_sha256": snapshot.sha256,
        **F.bounded(found, MAX_FINDINGS),
    }


def mistake_scan(
    session: Session,
    categories: Any = None,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
) -> dict[str, Any]:
    """Run REV-04. Returns a complete result envelope."""
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()
    record: dict[str, Any] = {"signoff": False}

    def done(error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "scan_timeout_s": SCAN_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **record, "meta": meta}

    try:
        requested = parse_categories(categories)
        with tempfile.TemporaryDirectory(prefix="openkonnect-mistakes-") as root:
            scan = _scanner(runner or default_runner, kct, root)
            listed = _list_categories(scan)
            unknown = [c for c in requested or [] if c not in listed]
            if unknown:
                raise E.invalid_argument(
                    f"kct detect-mistakes has no category named {', '.join(map(repr, unknown))}. "
                    "Use names in details.allowed.",
                    unknown=unknown,
                    allowed=list(listed),
                )
            r = session.run_tool(lambda s: {"capture": capture_board(s)})
            ipc_meta = r["meta"]
            if not r["ok"]:
                return done(r["error"])
            capture: BoardCapture = r["capture"]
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
            )
            report = _scan_snapshot(scan, snapshot, requested, listed)
        record.update(report)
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
