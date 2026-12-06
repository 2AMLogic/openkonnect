"""The file-sync fakes the save, reload and handoff suites share.

``tests/test_save_before_external_write.py``, ``tests/test_sync_from_disk.py``
and ``tests/test_run_kct_handoff.py`` import the names they need from here, once
at the top of each module, so collecting one suite imports neither other.
:class:`SyncFake` extends the conftest fake with an editor buffer: ``board_text``
returns it, ``save_board`` writes it to the board's file, ``revert_board`` reads
the file back into it.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from kipy.errors import ApiError
from kipy.proto.common import ApiStatusCode

from .conftest import FakeBackend, board_ref, busy, timed_out, token_mismatch

FILE_TEXT = '(kicad_pcb (version 20241229) (generator "pcbnew"))\n'
EDITED_TEXT = '(kicad_pcb (version 20241229) (generator "pcbnew") (edited yes))\n'


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def write_saved_text(path: str, text: str) -> None:
    """Write the text a successful save leaves on disk, with an mtime of its own.

    The save check needs the digest or the mtime to change, and a rewrite that
    lands in the same filesystem clock tick as the write before it keeps the
    file's mtime (ZFS).
    """
    path = Path(path)
    try:
        old = path.stat()
    except FileNotFoundError:
        old = None
    path.write_text(text)
    if old is not None:
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 2_000_000_000))


class SyncFake(FakeBackend):
    """A fake PCB editor holding ``editor`` text for one board."""

    def __init__(
        self,
        ref,
        editor: str | None = None,
        *,
        text_supported: bool = True,
        save_writes: bool = True,
        save_error: BaseException | None = None,
        revert_error: BaseException | None = None,
        **script: Any,
    ) -> None:
        script.setdefault("open_boards", [[ref]])
        super().__init__(**script)
        self.ref = ref
        path = Path(ref.path)
        self.editor = editor if editor is not None else path.read_text()
        self.text_supported = text_supported
        self.save_writes = save_writes
        self.save_error = save_error
        self.revert_error = revert_error

    def board_text(self, ref) -> str:
        self.calls.append("board_text")
        if not self.text_supported:
            raise ApiError("not implemented", code=ApiStatusCode.AS_UNIMPLEMENTED)
        return self.editor

    def save_board(self, ref) -> None:
        self.calls.append("save_board")
        if self.save_error is not None:
            raise self.save_error
        if self.save_writes:
            write_saved_text(ref.path, self.editor)

    def revert_board(self, ref) -> None:
        self.calls.append("revert_board")
        if self.revert_error is not None:
            raise self.revert_error
        self.editor = Path(ref.path).read_text()


def board_on_disk(tmp_path: Path, text: str = FILE_TEXT, name: str = "demo"):
    (tmp_path / f"{name}.kicad_pcb").write_text(text)
    return board_ref(str(tmp_path), name)


# -- SES-07 fail fast ---------------------------------------------------------------


def connection_cases(ref):
    return [
        ("kicad_not_running", dict(sockets=[], running=False), {}),
        ("ipc_disabled", dict(sockets=[], running=True, api_cfg=False), {}),
        ("ipc_unreachable", dict(sockets=[], running=None), {}),
        ("kicad_busy", dict(busy_retries=1), dict(ping=busy())),
        ("timeout", {}, dict(ping=timed_out())),
        ("instance_changed", {}, dict(open_boards=token_mismatch())),
        ("no_document", {}, dict(open_boards=[[]])),
    ]


CODES = [c[0] for c in connection_cases(None)]


# -- KiCad 10.0.7's save form: equal by the strict token comparison (issue #37) ------

# The editor text repeats the header inside each footprint and writes short lists on
# one line; KiCad's save drops those header lines and breaks the lists (issue #23).
KICAD_EDITOR = (
    '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
    '\t(footprint "f" (version 20260206) (generator "pcbnew") (generator_version "10.0")\n'
    "\t\t(at 110 60) (font (size 1 1) (thickness 0.15))))\n"
)
KICAD_EDITED = KICAD_EDITOR.replace("(at 110 60)", "(at 111 60)")


def kicad_save_form(text: str) -> str:
    """How KiCad 10.0.7's save writes the editor ``text`` (shape of the #23 record)."""
    return text.replace(
        ' (version 20260206) (generator "pcbnew") (generator_version "10.0")', ""
    ).replace(
        " (font (size 1 1) (thickness 0.15))",
        "\n\t\t(font\n\t\t\t(size 1 1)\n\t\t\t(thickness 0.15)\n\t\t)",
    )


class KicadSaveFake(SyncFake):
    """A fake editor whose save writes KiCad 10.0.7's file form, not the editor text."""

    def save_board(self, ref) -> None:
        self.calls.append("save_board")
        write_saved_text(ref.path, kicad_save_form(self.editor))


# -- simulated concurrent writes ----------------------------------------------------


def file_written_after_first_read(monkeypatch, module, new_text: str) -> None:
    """Patch ``module.file_state``: the first read returns, then a third party writes."""
    real = module.file_state
    done = []

    def read_then_third_party_writes(path):
        fs = real(path)
        if not done:
            done.append(True)
            Path(path).write_text(new_text)
        return fs

    monkeypatch.setattr(module, "file_state", read_then_third_party_writes)
