"""SES-11 ``snapshot_board``: capture the open board to a file without saving it.

Three parts, so that SES-12, LAY-18, REV-01, REV-04 and MFG-04 can reuse the first two:

* :func:`capture_board` reads the editor's native-format text (unsaved changes
  included) and compares it with the saved file. It runs inside
  :meth:`~openkonnect.session.Session.run_tool`, under the per-call bound
  (C-4), and writes nothing. So a ``timeout`` there, which abandons the worker
  thread, can never leave a file half written.
* :func:`write_snapshot` writes the captured text, and copies of the project
  files, into a directory. It only creates files, never overwrites one, and on
  a failure removes what it created.
* :func:`snapshot_board` runs both and then loads the snapshot with ``kct``,
  outside the session lock and under its own bound.

Nothing here saves, reverts or selects in the editor.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .. import errors as E
from ..backend import BoardRef
from ..board_state import (
    editor_match,
    file_state,
    read_board_text,
    read_bytes,
    sha256_bytes,
)
from ..errors import ErrorCode, OpenKonnectError
from ..kct import Runner, default_runner, find_kct
from ..kicad_text import MATCH_BYTES, MATCH_CANONICAL
from ..session import Session
from .common import open_boards_or_fail

DESCRIPTION = (
    "Capture the board open in KiCad, unsaved changes included, to a new .kicad_pcb that "
    "kicad-tools (kct) can analyse. The board is not saved and the saved file is not "
    "touched. output_dir is an optional absolute directory; without it a new temporary "
    "directory outside the project is used. Existing files are never overwritten. The "
    "project's .kicad_pro and .kicad_dru are copied beside the snapshot as saved on disk, "
    "so unsaved net class or rule edits are not in them. Returns the snapshot's path, ID, "
    "time and hash, the saved file's hash and whether the two differ, then checks that kct "
    "loads it (bounded by meta.load_timeout_s). Old snapshots are not cleaned up."
)

#: Bound on the ``kct`` load check, in seconds. Reported in ``meta``.
LOAD_TIMEOUT_S = 60.0

#: The project files that carry net classes and design rules.
PROJECT_EXTENSIONS = (".kicad_pro", ".kicad_dru")

_OUTPUT_TAIL = 4000

_PROJECT_NOTE = (
    "Project files are copied as saved on disk. Net class or design rule edits that "
    "KiCad has not saved are not in them."
)


@dataclass
class BoardCapture:
    """The editor's board at one moment, and how it compares with the saved file."""

    board_path: str
    project_dir: str | None
    text: str
    time: datetime
    saved_sha256: str | None
    #: ``"bytes"``, ``"canonical"`` or None (not shown equal), from ``editor_match``.
    match: str | None
    #: The comparison that decided :attr:`differs`.
    comparison: str

    @property
    def differs(self) -> bool | str:
        if self.saved_sha256 is None:
            return "unknown"
        return self.match is None

    @property
    def differs_note(self) -> str:
        if self.saved_sha256 is None:
            return "The board's file is no longer on disk, so there is nothing to compare with."
        if self.match == MATCH_BYTES:
            return "The snapshot is byte-identical to the saved file."
        if self.match == MATCH_CANONICAL:
            return (
                "The snapshot is not byte-identical to the saved file, but equals it token "
                "for token apart from the differences this KiCad version's save makes "
                "(whitespace, per-footprint version and generator lines)."
            )
        return (
            "The snapshot is not shown equal to the saved file by this comparison. That is "
            "not proof of an unsaved edit: KiCad's editor text and a saved file can differ "
            "in form alone."
        )


@dataclass
class Snapshot:
    """The files :func:`write_snapshot` created."""

    id: str
    path: str
    directory: str
    sha256: str
    size: int
    #: ``{"source": ..., "path": ...}`` per project file copied.
    copied: list[dict[str, str]]
    #: Project files that do not exist beside the board.
    missing: list[str]

    def project_files_report(self) -> dict[str, list[str]]:
        """``project_files`` for a temporary snapshot: sources only, never destinations."""
        return {"copied": [c["source"] for c in self.copied], "missing": self.missing}


def capture_board(session: Session, ref: BoardRef | None = None) -> BoardCapture:
    """Read the open board and compare it with its file. Writes nothing.

    Call it inside :meth:`Session.run_tool`. ``ref`` is the open board, when the
    caller reads more of it in the same call.
    """
    if ref is None:
        ref = open_boards_or_fail(session)[0]
    text = read_board_text(session, ref)
    if text is None:
        raise E.unsupported(
            "KiCad did not serve the board as text, so there is nothing to snapshot. "
            "Nothing was written."
        )
    now = datetime.now(timezone.utc)
    on_disk = read_bytes(ref.path)
    match, comparison = editor_match(session, text, on_disk)
    return BoardCapture(
        board_path=ref.path,
        project_dir=ref.project_dir,
        text=text,
        time=now,
        saved_sha256=None if on_disk is None else sha256_bytes(on_disk),
        match=match,
        comparison=comparison,
    )


def check_output_dir(output_dir: Any) -> str | None:
    """The ``output_dir`` argument, or None for "use a new temporary directory"."""
    if output_dir is None or output_dir == "":
        return None
    if not isinstance(output_dir, str) or "\x00" in output_dir or not os.path.isabs(output_dir):
        raise E.invalid_argument(
            "output_dir must be an absolute path to a directory.", output_dir=output_dir
        )
    if os.path.lexists(output_dir) and not os.path.isdir(output_dir):
        raise E.invalid_argument(
            "output_dir exists and is not a directory, so nothing was written.",
            output_dir=output_dir,
        )
    return output_dir


def _new_id(when: datetime) -> str:
    return f"{when:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"


def _read_project_files(board_path: str) -> tuple[dict[str, bytes], list[str]]:
    """``({source path: bytes}, [missing source paths])`` for the board's project files."""
    stem = os.path.splitext(board_path)[0]
    found: dict[str, bytes] = {}
    missing: list[str] = []
    for ext in PROJECT_EXTENSIONS:
        source = stem + ext
        try:
            data = read_bytes(source)
        except OSError as e:
            raise OpenKonnectError(
                ErrorCode.INTERNAL,
                "A project file beside the board could not be read, so no snapshot was "
                "written: without it kicad-tools would not see the same rules.",
                details={"path": source, "exception": str(e)},
            ) from None
        if data is None:
            missing.append(source)
        else:
            found[source] = data
    return found, missing


def write_snapshot(capture: BoardCapture, output_dir: str | None = None) -> Snapshot:
    """Write ``capture`` and the project files into ``output_dir``.

    The snapshot is named ``<board stem>-snapshot-<id>``, so it never has the
    board's own name, even in the project directory. Without ``output_dir`` a
    new temporary directory is made.
    """
    output_dir = check_output_dir(output_dir)
    project, missing = _read_project_files(capture.board_path)
    snapshot_id = _new_id(capture.time)
    board_stem = os.path.splitext(os.path.basename(capture.board_path))[0]
    created: list[str] = []
    temporary: str | None = None
    try:
        if output_dir is None:
            directory = temporary = tempfile.mkdtemp(prefix="openkonnect-snapshot-")
        else:
            directory = output_dir
            os.makedirs(directory, exist_ok=True)
        stem = os.path.join(directory, f"{board_stem}-snapshot-{snapshot_id}")
        path = stem + ".kicad_pcb"
        copied = [{"source": s, "path": stem + os.path.splitext(s)[1]} for s in project]
        files = [(path, capture.text.encode("utf-8"))]
        files += [(c["path"], project[c["source"]]) for c in copied]
        # Every name is checked before the first write. A file that appears in
        # between is still safe: mode "x" refuses to open it.
        for target, _ in files:
            if os.path.lexists(target):
                raise FileExistsError(f"{target} already exists")
        for target, data in files:
            with open(target, "xb") as f:
                created.append(target)
                f.write(data)
        written = file_state(path)
    except OSError as e:
        for target in created:
            with contextlib.suppress(OSError):
                os.remove(target)
        if temporary is not None:
            with contextlib.suppress(OSError):
                os.rmdir(temporary)
        details = {"output_dir": output_dir, "exception": str(e)}
        if output_dir is None:
            raise OpenKonnectError(
                ErrorCode.INTERNAL,
                "The snapshot could not be written to a temporary directory. See details.",
                details=details,
            ) from None
        raise E.invalid_argument(
            "The snapshot could not be written into output_dir, and no existing file was "
            "changed. Name a writable directory.",
            **details,
        ) from None
    return Snapshot(
        id=snapshot_id,
        path=path,
        directory=directory,
        sha256=written["sha256"],
        size=written["size"],
        copied=copied,
        missing=missing,
    )


def write_temporary_snapshot(capture: BoardCapture, directory: str) -> Snapshot:
    """:func:`write_snapshot` into a temporary directory the caller made.

    For tools with no ``output_dir`` argument (REV-01, REV-04, MFG-04), so a failed
    write is ``internal_error`` rather than the caller's bad argument.
    """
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


@contextlib.contextmanager
def temporary_snapshot(capture: BoardCapture, *, prefix: str) -> Iterator[Snapshot]:
    """Keep the snapshot and its parent private for the duration of a kct analysis."""
    with tempfile.TemporaryDirectory(prefix=prefix) as root:
        yield write_temporary_snapshot(capture, os.path.join(root, "board"))


def _load_check(snapshot: Snapshot, runner: Runner, kct: str | None) -> dict[str, Any]:
    """Load the snapshot with ``kct``. Raises, pointing to the kept snapshot, if it cannot."""
    kept = {"snapshot_path": snapshot.path, "snapshot_kept": True}

    def failed(message: str, **details: Any) -> OpenKonnectError:
        return OpenKonnectError(
            ErrorCode.KICAD_TOOLS_FAILED,
            f"{message} The snapshot is kept at {snapshot.path}.",
            details={**kept, **details},
        )

    kct_path = kct or find_kct()
    if kct_path is None:
        raise failed("The kct executable (kicad-tools) was not found on PATH.")
    argv = [kct_path, "pcb", "summary", snapshot.path]
    try:
        res = runner(argv, LOAD_TIMEOUT_S, snapshot.directory)
    except Exception as e:  # noqa: BLE001 - the snapshot must still be reported
        raise failed("kct could not be run.", exception=f"{type(e).__name__}: {e}") from None
    if res.timed_out:
        raise OpenKonnectError(
            ErrorCode.TIMEOUT,
            f"The snapshot was written completely, but kct did not finish loading it within "
            f"{LOAD_TIMEOUT_S:g} s. It is kept at {snapshot.path}.",
            details={**kept, "timeout_s": LOAD_TIMEOUT_S, "step": "load_check"},
        )
    if res.returncode != 0:
        raise failed(
            "kicad-tools could not load the snapshot.",
            exit_code=res.returncode,
            stdout_tail=res.stdout[-_OUTPUT_TAIL:],
            stderr_tail=res.stderr[-_OUTPUT_TAIL:],
        )
    return {"command": ["kct", *argv[1:]], "outcome": "ok"}


def snapshot_board(
    session: Session,
    output_dir: Any = None,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
) -> dict[str, Any]:
    """Run SES-11. Returns a complete result envelope."""
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()
    record: dict[str, Any] = {}

    def done(error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "load_timeout_s": LOAD_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **record, "meta": meta}

    try:
        # Refuse a bad argument before touching KiCad.
        directory = check_output_dir(output_dir)
        r = session.run_tool(lambda s: {"capture": capture_board(s)})
        ipc_meta = r["meta"]
        if not r["ok"]:
            return done(r["error"])
        capture: BoardCapture = r["capture"]
        snap = write_snapshot(capture, directory)
        record.update(
            source="live_editor",
            board={"path": capture.board_path, "project_dir": capture.project_dir},
            snapshot={
                "id": snap.id,
                "path": snap.path,
                "directory": snap.directory,
                "time": capture.time.isoformat(timespec="milliseconds"),
                "sha256": snap.sha256,
                "size": snap.size,
            },
            saved_file={
                "path": capture.board_path,
                "exists": capture.saved_sha256 is not None,
                "sha256": capture.saved_sha256,
            },
            differs=capture.differs,
            comparison=capture.comparison,
            differs_note=capture.differs_note,
            project_files={"copied": snap.copied, "missing": snap.missing, "note": _PROJECT_NOTE},
        )
        record["load_check"] = _load_check(snap, runner or default_runner, kct)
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
