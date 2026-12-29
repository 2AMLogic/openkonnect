"""REV-01 ``quick_check``: design-rule findings for the open board, unsaved edits included.

The SES-11 capture and writer put the editor's board, and copies of its project
files, into a temporary directory, and ``kct check`` runs on that snapshot
outside the session lock. Nothing here saves, reverts or selects, the saved
board file is not written, and the temporary directory is removed on every path.

The snapshot sits one level down in that directory: ``kct`` also looks beside
the board's parent (``../project.kct``, ``../output/``, ``../manufacturing/``),
and those places must not be shared ones such as ``/tmp``. So ``kct`` sees only
what SES-11 copies: a project's ``fab_profile.json``, ``project.kct``, waivers,
other sidecars and schematic are not read.

A result is feedback, never sign-off (``signoff: false``). Its top-level
``schema_version``, ``pcb_sha256`` and ``findings`` are what ``show_findings``
reads, so the whole result passes to it unchanged. Because a check that did not
run produces no findings, every one is listed in ``not_run`` (C-5), and output
that cannot be read in full is an error rather than an empty list.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections import Counter
from typing import Any

from .. import errors as E
from ..errors import ErrorCode, OpenKonnectError
from ..kct import CommandResult, Runner, default_runner, find_kct
from ..session import Session
from . import findings as F
from .common import check_str, str_list
from .snapshot_board import BoardCapture, Snapshot, capture_board, write_snapshot

#: Bound on ``kct check``, in seconds. Reported in ``meta``.
CHECK_TIMEOUT_S = 120.0

#: The most findings one result lists. ``counts`` always covers all of them.
MAX_FINDINGS = 100

DESCRIPTION = (
    "Run kicad-tools' design-rule check (kct check) on the board open in KiCad, unsaved "
    "changes included. Quick feedback, never sign-off: every result has signoff false. "
    "Nothing is saved and no files are left behind. Optional mfr names a manufacturer "
    "profile (kct check --mfr; without it kct's default is used, and manufacturer says "
    "which). Optional only runs a subset of checks (kct check --only, for example "
    "['clearance', 'connectivity']). The whole result can be passed to show_findings as "
    f"findings, when it has any. At most {MAX_FINDINGS} findings are listed, errors first; "
    "truncated says so and counts covers all of them. An empty findings list is not a pass: "
    "not_run lists every check that did not run, with its reason. Zones are checked as the "
    "editor has them filled, so refill them in KiCad after moving copper."
)

_SCOPE_NOTE = (
    "kct checked a temporary snapshot with copies of the project's .kicad_pro and "
    ".kicad_dru as saved on disk. The project's schematic, fab_profile.json, project.kct, "
    "waivers and other sidecar files were not read."
)
_DEFAULT_MFR = (
    "kct's default: the project's fab_profile.json and project.kct were not read. Pass mfr "
    "to choose a profile."
)

_CHECK_NAME = re.compile(r"[A-Za-z0-9_]+")
#: kct's own words for a name it does not know.
_UNKNOWN_CHECK = re.compile(r"Unknown check category: '([^']*)'")
_AVAILABLE = re.compile(r"^Available: (.+)$", re.M)
_UNKNOWN_MFR = re.compile(r"argument --mfr/-m: invalid choice: .*?\(choose from (.+)\)")
_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
_OUTPUT_TAIL = 2000
#: The ``meta_checks`` entries that are sub-checks, and the statuses they report.
#: Coverage is complete or there is no result: a report that lacks one of these,
#: or gives it another status, is an error. So a ``kct`` that drops or renames one
#: fails every call until this list is updated with the pin.
_META_CHECKS = ("drc", "erc", "lvs", "manifest")
_META_STATUSES = ("PASSED", "FAILED", "NOT RUN")


def parse_only(only: Any) -> list[str] | None:
    """The ``only`` argument as check names, or None for "every default check"."""
    message = "only must be a list of kct check names, for example ['clearance', 'edge']."
    if only is None or only == "" or only == []:
        return None
    names = str_list(only, message=message, strip=True, only=only)
    if not all(_CHECK_NAME.fullmatch(n) for n in names):
        raise E.invalid_argument(message, only=only)
    names = list(dict.fromkeys(n.lower() for n in names))
    if "physical_copper_gap" in names:
        raise E.invalid_argument(
            "physical_copper_gap needs a gap distance that quick_check does not take. "
            "Leave it out of only.",
            only=names,
        )
    return names


def _failed(message: str, **details: Any) -> OpenKonnectError:
    return OpenKonnectError(ErrorCode.KICAD_TOOLS_FAILED, message, details=details)


def _run_error(res: CommandResult) -> OpenKonnectError:
    """The error for a ``kct check`` that did not report a completed check."""
    unknown = _UNKNOWN_CHECK.search(res.stderr)
    if res.returncode == 1 and unknown:
        available = _AVAILABLE.search(res.stderr)
        return E.invalid_argument(
            f"kct check has no check named {unknown[1]!r}. Use a name in details.allowed.",
            unknown=unknown[1],
            allowed=available[1].split(", ") if available else [],
        )
    profiles = _UNKNOWN_MFR.search(res.stderr)
    if res.returncode == 2 and profiles:
        return E.invalid_argument(
            "kct check has no such manufacturer profile. Use a name in details.allowed, or "
            "leave mfr out.",
            allowed=[p.strip(" '") for p in profiles[1].split(",")],
        )
    return _failed(
        "kct check failed, so the board was not checked. See details.",
        exit_code=res.returncode,
        stdout_tail=res.stdout[-_OUTPUT_TAIL:],
        stderr_tail=res.stderr[-_OUTPUT_TAIL:],
    )


def _not_run(document: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """``(checks that ran, checks that did not)`` from ``coverage`` and ``meta_checks``."""
    ran: list[str] = []
    not_run: list[dict[str, Any]] = []
    for name, entry in document["coverage"].items():
        if entry["state"] == "checked":
            ran.append(name)
        else:
            not_run.append({"check": name, "state": entry["state"], "reason": entry.get("reason")})
    meta = document["meta_checks"]
    # A known sub-check with an unreadable status would drop out of not_run.
    for name in _META_CHECKS:
        if meta[name]["status"] not in _META_STATUSES:
            raise ValueError(f"meta_checks.{name} status {meta[name]['status']!r}")
    # Ignore informational entries such as "schematic", which have no check status.
    for name, entry in meta.items():
        if isinstance(entry, dict) and entry.get("status") == "NOT RUN":
            not_run.append({"check": name, "state": "not_run", "reason": entry.get("detail")})
    return ran, not_run


def read_report(res: CommandResult, sha256: str) -> dict[str, Any]:
    """The parts of ``kct check``'s JSON a result is built from, all validated.

    ``sha256`` is the hash of the board ``kct`` was given. REV-02
    ``signoff_check`` reads its reports here too, and takes the rest of what it
    needs from ``document``.
    """
    # 0: passed. 2: errors found, or a sub-check did not run; also an argparse
    # usage error, which prints no JSON. 1: kct could not check the board.
    if res.returncode not in (0, 2):
        raise _run_error(res)
    try:
        document = json.loads(res.stdout)
    except ValueError:
        if _UNKNOWN_MFR.search(res.stderr):
            raise _run_error(res) from None
        document = None
    try:
        if document["schema_version"] != F.SUPPORTED_SCHEMA_VERSION:
            raise ValueError(f"findings schema_version {document['schema_version']!r}")
        if document["pcb_sha256"] != sha256:
            raise ValueError("pcb_sha256 is not that of the board given to kct")
        found = document["findings"]
        if not isinstance(found, list) or not all(
            F.is_finding(f) and isinstance(f.get("severity"), str) for f in found
        ):
            raise ValueError("findings is not a list of findings")
        if not found and (document["summary"]["errors"] or document["summary"]["warnings"]):
            raise ValueError("the summary counts findings but none are listed")
        if document["verdict"] not in ("pass", "fail", "incomplete"):
            raise ValueError(f"verdict {document['verdict']!r}")
        if not isinstance(document["manufacturer"], str):
            raise ValueError("no manufacturer")
        if not document["coverage"]:
            raise ValueError("empty coverage")
        ran, not_run = _not_run(document)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        raise _failed(
            "The output of kct check could not be read, so there is no result.",
            reason=f"{type(e).__name__}: {e}",
            exit_code=res.returncode,
            stdout_tail=res.stdout[-_OUTPUT_TAIL:],
            stderr_tail=res.stderr[-_OUTPUT_TAIL:],
        ) from None
    return {
        "manufacturer": document["manufacturer"],
        "verdict": document["verdict"],
        "checks_run": ran,
        "not_run": not_run,
        "findings": found,
        "document": document,
    }


def bounded(found: list[dict[str, Any]]) -> dict[str, Any]:
    """The first ``MAX_FINDINGS``, worst first, with counts of the full set."""
    live = [f for f in found if not f.get("waived")]
    severities = Counter(f["severity"] for f in live)
    ordered = sorted(
        found,
        key=lambda f: (
            bool(f.get("waived")),
            _SEVERITY_ORDER.get(f["severity"], len(_SEVERITY_ORDER)),
        ),
    )
    listed = ordered[:MAX_FINDINGS]
    return {
        "counts": {
            "total": len(found),
            "returned": len(listed),
            "errors": severities["error"],
            "warnings": severities["warning"],
            "infos": severities["info"],
            "waived": len(found) - len(live),
            "by_rule": dict(Counter(str(f.get("rule_id")) for f in found).most_common()),
        },
        "truncated": len(listed) < len(found),
        "findings": listed,
    }


def _check(
    snapshot: Snapshot, mfr: str | None, only: list[str] | None, runner: Runner, kct: str | None
) -> dict[str, Any]:
    kct_path = kct or find_kct()
    if kct_path is None:
        raise _failed(
            "The kct executable (kicad-tools) was not found. Install openkonnect with its "
            "dependencies."
        )
    argv = [kct_path, "check", snapshot.path, "--format", "json"]
    if mfr is not None:
        argv.append(f"--mfr={mfr}")
    if only is not None:
        argv.append(f"--only={','.join(only)}")
    try:
        res = runner(argv, CHECK_TIMEOUT_S, snapshot.directory)
    except Exception as e:  # noqa: BLE001 - reported as a kct failure
        raise _failed("kct could not be run.", exception=f"{type(e).__name__}: {e}") from None
    if res.timed_out:
        raise OpenKonnectError(
            ErrorCode.TIMEOUT,
            f"kct check did not finish within {CHECK_TIMEOUT_S:g} s, so there is no result. "
            "Run fewer checks with only.",
            details={"timeout_s": CHECK_TIMEOUT_S, "step": "check"},
        )
    return read_report(res, snapshot.sha256)


def _write(capture: BoardCapture, directory: str) -> Snapshot:
    try:
        return write_snapshot(capture, directory)
    except OpenKonnectError as err:
        if err.code is not ErrorCode.INVALID_ARGUMENT:
            raise
        # write_snapshot blames output_dir, which is not an argument here.
        raise OpenKonnectError(
            ErrorCode.INTERNAL,
            "The snapshot could not be written to a temporary directory. See details.",
            details={"exception": err.details.get("exception")},
        ) from None


def quick_check(
    session: Session,
    mfr: Any = None,
    only: Any = None,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
) -> dict[str, Any]:
    """Run REV-01. Returns a complete result envelope."""
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()
    record: dict[str, Any] = {"signoff": False}

    def done(error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "check_timeout_s": CHECK_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **record, "meta": meta}

    try:
        # Refuse a bad argument before touching KiCad.
        profile = check_str("mfr", mfr)
        checks = parse_only(only)
        r = session.run_tool(lambda s: {"capture": capture_board(s)})
        ipc_meta = r["meta"]
        if not r["ok"]:
            return done(r["error"])
        capture: BoardCapture = r["capture"]
        with tempfile.TemporaryDirectory(prefix="openkonnect-check-") as root:
            snapshot = _write(capture, os.path.join(root, "board"))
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
            report = _check(snapshot, profile, checks, runner or default_runner, kct)
        verdict = report["verdict"]
        if verdict == "pass" and report["not_run"]:
            verdict = "incomplete"  # C-5
        record.update(
            manufacturer={
                "used": report["manufacturer"],
                "requested": profile,
                "basis": "the mfr argument" if profile is not None else _DEFAULT_MFR,
            },
            only=checks,
            verdict=verdict,
            checks_run=report["checks_run"],
            not_run=report["not_run"],
            scope_note=_SCOPE_NOTE,
            schema_version=F.SUPPORTED_SCHEMA_VERSION,
            pcb_sha256=snapshot.sha256,
            **bounded(report["findings"]),
        )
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
