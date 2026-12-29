"""PLC-01: scoped placement problems and a board-wide score on one SES-11 snapshot."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from typing import Any

from .. import errors as E
from ..errors import ErrorCode, OpenKonnectError
from ..kct import Runner, default_runner, find_kct
from ..session import Session
from .common import open_boards_or_fail, str_list
from .mistake_scan import parse_report
from .placement_board import is_single_rectangle, parse_board, reference_counts
from .snapshot_board import Snapshot, capture_board, temporary_snapshot

COMMAND_TIMEOUT_S = 120.0
DESCRIPTION = (
    "Report placement conflicts and bypass-capacitor distances on a temporary snapshot "
    "of the open board, including unsaved changes. scope is 'board' (default), 'selection' "
    "(selected footprints, pad owners and selected nets), or a list of footprint refs. "
    "Problems and total follow the scope. The optimizer score covers the whole board and "
    "is null if optimization fails. The verdict is 'fail' for any problem in scope or an "
    "infeasible score in board scope. If the outline is not a single rectangle, board-edge "
    "findings are listed in unverified instead, outside total and the verdict, and the score "
    "counts only for component overlap or DRC. The score is null if any footprints share a "
    "ref. Otherwise it is 'incomplete' if any checks are missing "
    "or 'pass' if all checks ran. "
    "not_run explains coverage gaps, including a missing schematic and an outline that is "
    "missing or not a single rectangle. A ref shared by several footprints is rejected."
)

_BYPASS_CATEGORY = "bypass_capacitor"
_BYPASS_RULE = "mistake.bypass_cap_distance"
_EDGE_TYPES = {"off_board", "edge_clearance", "edge_connector_placement"}


def _capture(session: Session, scope: Any) -> dict[str, Any]:
    refs: set[str] = set()
    nets: set[str] = set()
    if isinstance(scope, list):
        refs.update(str_list(scope, message="scope must list footprint refs.", strip=True) or [])
        kind = "refs"
    elif scope in ("board", "selection"):
        kind = scope
    else:
        raise E.invalid_argument("scope must be 'board', 'selection' or a list of footprint refs.")

    board = open_boards_or_fail(session)[0]
    capture = capture_board(session, board)
    parsed = parse_board(capture.text)
    counts = reference_counts(parsed)
    gaps = []
    outline_verified = is_single_rectangle(parsed)
    if not outline_verified:
        gaps.append(
            {
                "check": "board containment",
                "reason": "kicad-tools checks footprints against the outline's bounding box, "
                "which is exact only for a single rectangle of Edge.Cuts. This outline is "
                "missing, open or another shape, so off-board and edge-clearance problems "
                "may be missed, and any that are reported are listed in unverified.",
            }
        )
    if kind == "selection":
        data = session.call(lambda b: b.selection(board))
        # The selection is a second read. It must describe the board that was captured.
        if session.call(lambda b: b.board_text(board)) != capture.text:
            raise OpenKonnectError(
                ErrorCode.STALE_INPUT,
                "The board changed while the selection was being read. Run the report again.",
            )
        for item in data["items"]:
            if item["kind"] in ("footprint", "pad") and item.get("ref"):
                refs.add(item["ref"])
            if item.get("net"):
                nets.add(item["net"])
        if data.get("undescribed"):
            gaps.append(
                {"check": "scope", "reason": "Some selected items could not be identified."}
            )
    if kind != "board":
        missing = sorted(ref for ref in refs if not counts[ref])
        if missing:
            raise E.not_found(
                "Unknown footprint references: " + ", ".join(missing), not_found=missing
            )
        # kicad-tools names problems by ref only, so a shared ref cannot be attributed.
        shared = sorted(ref for ref in refs if counts[ref] > 1)
        if shared:
            raise E.ambiguous_reference(
                "More than one footprint has these references: "
                + ", ".join(shared)
                + ". Give each footprint a unique reference, or use scope 'board'.",
                ambiguous=shared,
            )
        if not refs and not nets:
            gaps.append(
                {"check": "scope", "reason": "The scope contains no footprint refs or nets."}
            )
    return {
        "capture": capture,
        "scope": {"kind": kind, "refs": sorted(refs), "nets": sorted(nets)},
        "not_run": gaps,
        "outline_verified": outline_verified,
        # Across the whole board: the optimizer scores every footprint in every scope.
        "shared_refs": sorted(ref for ref, n in counts.items() if n > 1),
    }


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a non-empty string")
    return value


def _conflicts(doc: Any, code: int) -> list[dict]:
    # kct also uses exit 1 for a load failure, which has no list of conflicts.
    if not isinstance(doc, list) or (code == 1 and not doc):
        raise ValueError("expected a list of placement conflicts")
    problems = []
    for row in doc:
        kind = _text(row["type"])
        refs = [_text(row["component1"])]
        if kind not in _EDGE_TYPES:
            refs.append(_text(row["component2"]))
        problems.append(
            {
                "check": "placement check",
                "type": kind,
                "refs": refs,
                "nets": [],
                "severity": _text(row["severity"]),
                "message": _text(row["message"]),
            }
        )
    return problems


def _score(doc: Any, code: int) -> dict:
    if code or doc["success"] is not True:
        raise ValueError(doc.get("error") or "optimizer did not score the placement")
    current = doc["scores"]["current"]
    total = current["total"]
    if (
        doc["dry_run"] is not True
        or doc["saved"] is not False
        or type(total) not in (int, float)
        or not math.isfinite(total)
        or not isinstance(current["feasible"], bool)
    ):
        raise ValueError("expected a dry-run score of the current placement")
    return {**current, "objective": _text(doc["objective"]), "scope": "board"}


def _bypass(doc: Any, code: int) -> tuple[list[dict], list[dict]]:
    """Read the report with REV-04's reader, then apply the rule and attribution checks."""
    rows, coverage, complete = parse_report(doc, code, {_BYPASS_CATEGORY: 1})
    problems = []
    for row in rows:
        if row["rule_id"] != _BYPASS_RULE:
            raise ValueError("expected a versioned bypass-capacitor finding")
        if not all(isinstance(row[k], list) for k in ("refs", "nets")):
            raise ValueError("expected lists of refs and nets")
        if not row["refs"] and not row["nets"]:
            raise ValueError("bypass-capacitor finding has no footprint refs or net names")
        problems.append(
            {
                "check": "detect-mistakes",
                "type": _BYPASS_RULE,
                "message": _text(row["message"]),
                "severity": _text(row["severity"]),
                "refs": [_text(r) for r in row["refs"]],
                "nets": [_text(n) for n in row["nets"]],
            }
        )
    (check,) = coverage
    if check["rule_id"] != _BYPASS_RULE:
        raise ValueError("missing bypass-capacitor distance coverage")
    ran = check["status"] == "ran"
    if complete is not ran:
        raise ValueError("inconsistent detect-mistakes coverage")
    gaps = [] if ran else [{"check": _text(check["check_name"]), "reason": _text(check["reason"])}]
    return problems, gaps


def _analyze(
    snapshot: Snapshot,
    scope: dict,
    scope_gaps: list,
    outline_verified: bool,
    shared_refs: list[str],
    runner: Runner,
    kct: str | None,
) -> dict:
    failures = []

    def read(command: str, flags: list[str], parse: Callable[[Any, int], Any]) -> Any:
        argv = [*command.split(), snapshot.path, "--format", "json", *flags]
        try:
            if kct is None:
                raise FileNotFoundError("kct executable not found")
            res = runner([kct, *argv], COMMAND_TIMEOUT_S, snapshot.directory)
            if res.timed_out:
                raise TimeoutError(f"Timed out after {COMMAND_TIMEOUT_S:g} seconds")
            if res.returncode not in (0, 1) or not res.stdout.strip():
                detail = res.stderr[-1000:].strip() or "no usable JSON output"
                raise ValueError(f"exit {res.returncode}: {detail}")
        except Exception as exc:  # retain valid results from the other commands
            failures.append({"check": command, "reason": str(exc) or type(exc).__name__})
            return None
        try:
            return parse(json.loads(res.stdout), res.returncode)
        except Exception as exc:
            failures.append({"check": command, "reason": f"Could not read kct output: {exc}"})
            return None

    problems = read("placement check", [], _conflicts) or []
    score, score_gaps = None, []
    if shared_refs:
        # The optimizer looks positions up by ref, so it would score footprints on top of
        # each other.
        names = ", ".join(ref or "(empty)" for ref in shared_refs)
        score_gaps.append(
            {
                "check": "optimize-placement",
                "reason": "No score: kicad-tools' optimizer identifies footprints by ref, and "
                f"more than one footprint has these references: {names}.",
            }
        )
    else:
        score = read("optimize-placement", ["--dry-run", "--require-outline"], _score)
    bypass = read("detect-mistakes", ["--category", _BYPASS_CATEGORY], _bypass)
    gaps = scope_gaps + score_gaps + failures
    if bypass is not None:
        extra, missing = bypass
        problems.extend(extra)
        gaps.extend(missing)

    whole_board = scope["kind"] == "board"
    if not whole_board:
        refs, nets = set(scope["refs"]), set(scope["nets"])
        problems = [
            p for p in problems if refs.intersection(p["refs"]) or nets.intersection(p["nets"])
        ]
    # Without a verified outline, kct may have tested against the wrong boundary (a cutout,
    # for example), so what depends on the board edge is not a confirmed failure.
    unverified = []
    if not outline_verified:
        unverified = [p for p in problems if p["type"] in _EDGE_TYPES]
        problems = [p for p in problems if p["type"] not in _EDGE_TYPES]
    infeasible = score is not None and score["feasible"] is False
    if infeasible and not outline_verified:
        breakdown = score.get("breakdown", {})
        infeasible = any(breakdown.get(term, 0) > 0 for term in ("overlap", "drc"))
    if problems or (whole_board and infeasible):
        verdict = "fail"
    elif gaps:
        verdict = "incomplete"
    else:
        verdict = "pass"
    report = {
        "ok": not failures,
        "problems": problems,
        "total": len(problems),
        "unverified": unverified,
        "score": score,
        "verdict": verdict,
        "not_run": gaps,
    }
    if failures:
        report["error"] = OpenKonnectError(
            ErrorCode.KICAD_TOOLS_FAILED,
            "Placement analysis is incomplete. See the command details.",
            details={"commands": failures},
        ).to_dict()
    return report


def placement_report(
    session: Session,
    scope: Any = "board",
    *,
    runner: Runner = default_runner,
    kct: str | None = None,
) -> dict[str, Any]:
    """Capture and resolve scope under the IPC lock, then analyze the private snapshot."""
    started = time.monotonic()
    result = session.run_tool(lambda s: _capture(s, scope))
    if not result["ok"]:
        return result
    capture = result.pop("capture")
    outline_verified = result.pop("outline_verified")
    shared_refs = result.pop("shared_refs")
    try:
        with temporary_snapshot(capture, prefix="openkonnect-placement-") as snap:
            result.update(
                source="snapshot",
                board={"path": capture.board_path},
                snapshot={
                    "id": snap.id,
                    "time": capture.time.isoformat(timespec="milliseconds"),
                    "sha256": snap.sha256,
                },
                project_files={
                    "copied": [f["source"] for f in snap.copied],
                    "missing": snap.missing,
                },
            )
            result.update(
                _analyze(
                    snap,
                    result["scope"],
                    result["not_run"],
                    outline_verified,
                    shared_refs,
                    runner,
                    kct or find_kct(),
                )
            )
    except (OpenKonnectError, OSError) as exc:
        err = (
            exc
            if isinstance(exc, OpenKonnectError)
            else OpenKonnectError(ErrorCode.INTERNAL, str(exc))
        )
        result.update(ok=False, error=err.to_dict(), verdict="incomplete")
    result["meta"].update(
        command_timeout_s=COMMAND_TIMEOUT_S,
        elapsed_ms=round((time.monotonic() - started) * 1000, 1),
    )
    return result
