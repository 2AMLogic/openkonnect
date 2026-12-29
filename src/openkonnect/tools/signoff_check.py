"""REV-02 ``signoff_check``: the two-engine verdict on the saved board.

SES-04 first makes the saved board match the editor, or refuses. ``kct check``
and ``kicad-cli pcb drc --refill-zones`` then both read that file, outside the
session lock. Neither ``--save-board`` nor ``kct check --refill-zones`` is ever
passed, and the board's hash is checked again afterwards.

The engines run on the file where it is, not on a copy, so that ``kct`` sees the
schematic, the manufacturing bundle and every sidecar. Observed with KiCad
10.0.9 (2026-12-29): ``kicad-cli pcb drc``, and the ``kicad-cli sch erc`` that
``kct check`` runs, create or rewrite ``<stem>.kicad_prl``, the project's local
editor settings. Those files are put back as they were.

``pass`` needs both engines to run and find no errors, ``fail`` needs errors
from either, and everything else is ``incomplete`` (C-5). An engine that ran
and failed also makes the call ``ok: false``, with the verdict and the other
engine's result beside the error. A ``kicad-cli`` that is absent or cannot be
started does not: it is ``incomplete``.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from typing import Any

from .. import errors as E
from ..board_state import file_state, read_bytes
from ..errors import ErrorCode, OpenKonnectError
from ..kct import CommandResult, Runner, default_runner, find_kct
from ..session import Session
from . import findings as F
from .common import check_str
from .quick_check import bounded, read_report
from .save_before_external_write import save_before_external_write

#: Bounds on the two engines, in seconds. Reported in ``meta``.
KCT_TIMEOUT_S = 600.0
KICAD_CLI_TIMEOUT_S = 300.0

DESCRIPTION = (
    "Sign-off check of the saved board with two engines: kicad-tools (kct check) and KiCad's "
    "own kicad-cli pcb drc with zones refilled. First saves the editor as "
    "save_before_external_write does: allow_save=true is needed when dirty state is unknown, "
    "as on KiCad 10. verdict is pass only if both engines ran with 0 errors, fail if either "
    "found errors, otherwise incomplete: a missing kicad-cli, a failed engine or a check that "
    "did not run is never a pass, and reasons says why. Errors include unconnected items. A "
    "board without a schematic or a kct export bundle is incomplete. Optional mfr names a "
    "manufacturer profile (kct check --mfr). The board file is not changed by the check. "
    "KiCad 10 cannot show whether the open schematic is saved: save it first. engines.kct "
    "can be passed to show_findings."
)

_SCOPE_NOTE = (
    "Both engines read the files saved on disk. kicad-cli refilled the zones in memory "
    "without saving; kct read the zone fills as saved. Violations excluded in KiCad are not "
    "counted by kicad-cli, and the checks in its ignored_checks are turned off in the project."
)
_SCHEMATIC_NOTE = (
    "Not verified: KiCad 10's IPC API cannot show whether the open schematic is saved. ERC "
    "and LVS read the schematic file on disk, so save the schematic in KiCad before relying "
    "on this result."
)
_DEFAULT_MFR = (
    "kct's default: the project's fab_profile.json, then project.kct, then jlcpcb. Pass mfr "
    "to choose a profile."
)
_SEVERITIES = ("error", "warning", "info", "exclusion")
_OUTPUT_TAIL = 2000

#: One check at a time, so that no run takes another's ``.kicad_prl`` as the original.
_RUN_LOCK = threading.Lock()


def find_kicad_cli() -> str | None:
    """``kicad-cli`` on ``PATH``, or where KiCad's installers put it."""
    found = shutil.which("kicad-cli")
    if found:
        return found
    if sys.platform == "darwin":
        path = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
    elif os.name == "nt":
        path = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
    else:
        return None
    return path if os.path.isfile(path) else None


# -- the .kicad_prl files the engines write ------------------------------------


def _prl_files(directories: list[str]) -> list[str]:
    found: list[str] = []
    for directory in directories:
        with contextlib.suppress(OSError), os.scandir(directory) as entries:
            found += [e.path for e in entries if e.name.endswith(".kicad_prl") and e.is_file()]
    return sorted(found)


def _belongs_to_a_project(prl: str) -> bool:
    stem = prl.removesuffix(".kicad_prl")
    return any(os.path.isfile(stem + ext) for ext in (".kicad_pro", ".kicad_pcb", ".kicad_sch"))


@contextlib.contextmanager
def _local_settings_kept(board_path: str) -> Iterator[dict[str, list[str]]]:
    """Put back the ``.kicad_prl`` files beside the board, and one level up.

    Yields a record of what was put back, filled in on exit.
    """
    board_dir = os.path.dirname(board_path)
    directories = [board_dir, os.path.dirname(board_dir)]
    before: dict[str, tuple[bytes, os.stat_result]] = {}
    present = _prl_files(directories)
    for path in present:
        with contextlib.suppress(OSError):
            data = read_bytes(path)
            if data is not None:
                before[path] = (data, os.stat(path))
    record: dict[str, list[str]] = {"restored": [], "removed": [], "not_restored": []}
    try:
        yield record
    finally:
        for path, (data, stat) in before.items():
            try:
                if read_bytes(path) == data:
                    continue
                with open(path, "wb") as f:
                    f.write(data)
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                record["restored"].append(path)
            except OSError:
                record["not_restored"].append(path)
        for path in _prl_files(directories):
            if path in present or not _belongs_to_a_project(path):
                continue
            try:
                os.remove(path)
                record["removed"].append(path)
            except OSError:
                record["not_restored"].append(path)


# -- the engines ---------------------------------------------------------------


def _run(
    runner: Runner,
    argv: list[str],
    timeout_s: float,
    cwd: str,
    engine: str,
    failed: ErrorCode,
    not_started: ErrorCode,
) -> CommandResult:
    try:
        res = runner(argv, timeout_s, cwd)
    except Exception as e:  # noqa: BLE001 - reported as a failure of this engine
        raise OpenKonnectError(
            not_started if isinstance(e, OSError) else failed,
            f"{engine} could not be run.",
            details={"exception": f"{type(e).__name__}: {e}"},
        ) from None
    if res.timed_out:
        raise OpenKonnectError(
            ErrorCode.TIMEOUT,
            f"{engine} did not finish within {timeout_s:g} s, so it has no result.",
            details={"timeout_s": timeout_s, "step": engine},
        )
    return res


def _run_kct(
    board_path: str, sha256: str, mfr: str | None, runner: Runner, kct: str | None
) -> dict[str, Any]:
    """The ``kct`` engine block of a completed run."""
    kct_path = kct or find_kct()
    if kct_path is None:
        raise OpenKonnectError(
            ErrorCode.KICAD_TOOLS_FAILED,
            "The kct executable (kicad-tools) was not found. Install openkonnect with its "
            "dependencies.",
        )
    argv = [kct_path, "check", board_path, "--format", "json"]
    if mfr is not None:
        argv.append(f"--mfr={mfr}")
    res = _run(
        runner,
        argv,
        KCT_TIMEOUT_S,
        os.path.dirname(board_path),
        "kct check",
        failed=ErrorCode.KICAD_TOOLS_FAILED,
        not_started=ErrorCode.KICAD_TOOLS_FAILED,
    )
    report = read_report(res, sha256)
    document = report["document"]
    try:
        meta = document["meta_checks"]
        sub_checks = {
            name: {"status": meta[name]["status"], "detail": meta[name].get("detail")}
            for name in ("drc", "erc", "lvs", "manifest")
        }
        blocking = document["summary"]["coverage_blocking_unknown"]
        if not isinstance(blocking, list) or not all(isinstance(n, str) for n in blocking):
            raise ValueError("coverage_blocking_unknown is not a list of names")
        summary_errors = document["summary"]["errors"]
        if not isinstance(summary_errors, int):
            raise ValueError("summary.errors is not a number")
        schematic = meta.get("schematic")
        incomplete_categories = list(meta.get("incomplete_categories") or [])
        project_rules = list(document.get("project_rules") or [])
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        raise OpenKonnectError(
            ErrorCode.KICAD_TOOLS_FAILED,
            "The output of kct check could not be read, so there is no result.",
            details={"reason": f"{type(e).__name__}: {e}", "exit_code": res.returncode},
        ) from None
    listed = bounded(report["findings"])
    listed["counts"]["errors"] = max(listed["counts"]["errors"], summary_errors)
    return {
        "ran": True,
        "verdict": report["verdict"],
        "exit_code": res.returncode,
        "manufacturer": report["manufacturer"],
        "sub_checks": sub_checks,
        "coverage_blocking_unknown": blocking,
        "incomplete_categories": incomplete_categories,
        "checks_run": report["checks_run"],
        "not_run": report["not_run"],
        "project_rules": project_rules,
        "schematic": schematic,
        "schema_version": F.SUPPORTED_SCHEMA_VERSION,
        "pcb_sha256": sha256,
        **listed,
    }


def _cli_findings(document: Any, board_name: str) -> list[dict[str, Any]]:
    """Every violation and unconnected item of a ``kicad-cli`` DRC report."""
    if document["source"] != board_name:
        raise ValueError(f"the report is for {document['source']!r}")
    sections = ["violations", "unconnected_items"]
    if "schematic_parity" in document:
        sections.append("schematic_parity")
    found: list[dict[str, Any]] = []
    for section in sections:
        if not isinstance(document[section], list):
            raise ValueError(f"{section} is not a list")
        for item in document[section]:
            if item["severity"] not in _SEVERITIES:
                raise ValueError(f"severity {item['severity']!r}")
            if not isinstance(item["type"], str) or not isinstance(item["items"], list):
                raise ValueError(f"an entry of {section} has no type or items")
            found.append(
                {
                    "rule_id": item["type"],
                    "severity": item["severity"],
                    "message": item["description"],
                    "section": section,
                    "items": item["items"],
                }
            )
    return found


def _run_kicad_cli(board_path: str, runner: Runner, cli: str | None) -> dict[str, Any]:
    """The ``kicad_cli`` engine block of a completed run."""
    cli_path = cli or find_kicad_cli()
    if cli_path is None:
        raise OpenKonnectError(
            ErrorCode.KICAD_CLI_MISSING,
            "kicad-cli was not found, so KiCad's own rule check did not run. Install KiCad 10 "
            "or put kicad-cli on PATH.",
        )
    with tempfile.TemporaryDirectory(prefix="openkonnect-drc-") as tmp:
        report_path = os.path.join(tmp, "drc.json")
        argv = [
            cli_path,
            "pcb",
            "drc",
            "--refill-zones",
            "--format",
            "json",
            "--units",
            "mm",
            "--severity-error",
            "--severity-warning",
            "-o",
            report_path,
            board_path,
        ]
        res = _run(
            runner,
            argv,
            KICAD_CLI_TIMEOUT_S,
            os.path.dirname(board_path),
            "kicad-cli pcb drc",
            failed=ErrorCode.KICAD_CLI_FAILED,
            not_started=ErrorCode.KICAD_CLI_MISSING,  # C-3: absent or does not run
        )
        output = {
            "exit_code": res.returncode,
            "stdout_tail": res.stdout[-_OUTPUT_TAIL:],
            "stderr_tail": res.stderr[-_OUTPUT_TAIL:],
        }
        # Without --exit-code-violations, a completed check exits 0.
        if res.returncode != 0:
            raise OpenKonnectError(
                ErrorCode.KICAD_CLI_FAILED,
                "kicad-cli pcb drc failed, so KiCad did not check the board. See details.",
                details=output,
            )
        try:
            with open(report_path, encoding="utf-8") as f:
                document = json.load(f)
            found = _cli_findings(document, os.path.basename(board_path))
            version = document.get("kicad_version")
            ignored = [c["key"] for c in document.get("ignored_checks") or []]
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as e:
            raise OpenKonnectError(
                ErrorCode.KICAD_CLI_FAILED,
                "The report of kicad-cli pcb drc could not be read, so there is no result.",
                details={"reason": f"{type(e).__name__}: {e}", **output},
            ) from None
    listed = bounded(found)
    del listed["counts"]["waived"]
    unconnected = sum(1 for f in found if f["section"] == "unconnected_items")
    listed["counts"]["unconnected_items"] = unconnected
    return {"ran": True, "version": version, "ignored_checks": ignored, **listed}


def _did_not_run(err: OpenKonnectError) -> dict[str, Any]:
    return {"ran": False, "error": err.to_dict(), "counts": None}


# -- the verdict ---------------------------------------------------------------


def _judge(kct: dict[str, Any], cli: dict[str, Any]) -> tuple[str, list[str]]:
    """``(verdict, why it is not pass)``. ``fail`` wins over ``incomplete``."""
    failed: list[str] = []
    unfinished: list[str] = []
    for name, engine in (("kct", kct), ("kicad_cli", cli)):
        if not engine["ran"]:
            unfinished.append(f"{name} did not run ({engine['error']['code']}).")
        elif engine["counts"]["errors"]:
            failed.append(f"{name} found {engine['counts']['errors']} error(s).")
    if kct["ran"]:
        for name, sub in kct["sub_checks"].items():
            if sub["status"] == "FAILED":
                failed.append(f"kct's {name} check failed: {sub['detail']}")
            elif sub["status"] == "NOT RUN":
                unfinished.append(f"kct's {name} check did not run: {sub['detail']}")
        blocking = kct["coverage_blocking_unknown"]
        if blocking:
            unfinished.append(f"kct could not complete: {', '.join(blocking)}.")
        if kct["verdict"] == "fail" and not failed:
            failed.append("kct's verdict is fail.")
        elif kct["verdict"] == "incomplete" and not unfinished:
            unfinished.append("kct's verdict is incomplete.")
    if failed:
        return "fail", failed + unfinished
    return ("incomplete", unfinished) if unfinished else ("pass", [])


# -- the tool ------------------------------------------------------------------


def _editor_record(saved: dict[str, Any]) -> dict[str, Any]:
    matches = saved.get("editor_matches_file")
    record = {
        "state_before": saved["state_before"],
        "action": saved["action"],
        "editor_matches_file": matches,
        "match_basis": saved.get("match_basis"),
    }
    if matches is not True:
        record["note"] = (
            "openkonnect could not confirm that the saved file matches what the editor shows. "
            "The file with pcb_sha256 is what was checked."
        )
    return record


def _require_unchanged(board_path: str, sha256: str) -> None:
    now = file_state(board_path)["sha256"]
    if now != sha256:
        raise OpenKonnectError(
            ErrorCode.STALE_INPUT,
            "The board file changed during the check, so there is no verdict. Run "
            "signoff_check again when nothing else is writing the board.",
            details={"path": board_path, "sha256_before": sha256, "sha256_after": now},
        )


def signoff_check(
    session: Session,
    mfr: Any = None,
    allow_save: bool = False,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
    kicad_cli: str | None = None,
) -> dict[str, Any]:
    """Run REV-02. Returns a complete result envelope."""
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()

    def done(body: dict[str, Any], error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "kct_timeout_s": KCT_TIMEOUT_S,
            "kicad_cli_timeout_s": KICAD_CLI_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **body, "meta": meta}

    try:
        # Refuse a bad argument before touching KiCad.
        profile = check_str("mfr", mfr)
        if not isinstance(allow_save, bool):
            raise E.invalid_argument("allow_save must be true or false.", allow_save=allow_save)
        r = session.run_tool(
            lambda s: save_before_external_write(s, "board", allow_save=allow_save)
        )
        ipc_meta = r["meta"]
        if not r["ok"]:
            return done({}, r["error"])
        saved = r["documents"][0]
        board_path, sha256 = saved["path"], saved["sha256"]

        run = runner or default_runner
        failure: dict[str, Any] | None = None
        with _RUN_LOCK:
            _require_unchanged(board_path, sha256)
            with _local_settings_kept(board_path) as local_settings:
                try:
                    kct_block = _run_kct(board_path, sha256, profile, run, kct)
                except OpenKonnectError as err:
                    if err.code is ErrorCode.INVALID_ARGUMENT:
                        raise  # no such profile: nothing to give a verdict on
                    kct_block, failure = _did_not_run(err), err.to_dict()
                try:
                    cli_block = _run_kicad_cli(board_path, run, kicad_cli)
                except OpenKonnectError as err:
                    cli_block = _did_not_run(err)
                    if err.code is not ErrorCode.KICAD_CLI_MISSING:
                        failure = failure or err.to_dict()
            _require_unchanged(board_path, sha256)

        verdict, reasons = _judge(kct_block, cli_block)
        schematic = kct_block.pop("schematic", None)
        body = {
            "verdict": verdict,
            "reasons": reasons,
            "board": {"path": board_path},
            "pcb_sha256": sha256,
            "editor": _editor_record(saved),
            "manufacturer": {
                "used": kct_block.get("manufacturer"),
                "requested": profile,
                "basis": "the mfr argument" if profile is not None else _DEFAULT_MFR,
            },
            "engines": {"kct": kct_block, "kicad_cli": cli_block},
            "schematic": {"saved_state": "unverified", "note": _SCHEMATIC_NOTE, "read": schematic},
            "local_settings": local_settings,
            "scope_note": _SCOPE_NOTE,
        }
    except OpenKonnectError as err:
        return done({}, err.to_dict())
    except Exception as exc:  # never leak a raw exception to the client
        return done(
            {},
            OpenKonnectError(
                ErrorCode.INTERNAL,
                "openkonnect hit an unexpected error. Retry; if it persists, report it with "
                "these details.",
                details={"exception": type(exc).__name__, "exception_message": str(exc)},
            ).to_dict(),
        )
    return done(body, failure)
