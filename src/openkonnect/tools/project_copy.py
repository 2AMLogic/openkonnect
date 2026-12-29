"""A private, hash-verified copy of a saved board and the files the engines read with it.

The engines of ``signoff_check`` run on this copy, never on the user's files: a
board that changes and changes back during a check cannot reach them, and what
they write (``.kicad_prl``) is thrown away with the copy.

The copy keeps the layout: the board's directory, and its parent's
``project.kct``, ``manufacturing`` and ``output``. When ``project.kct`` is in the
parent, the whole parent is the project and is copied. Only design files are
copied (by suffix), and everything under a ``manufacturing`` directory.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any

from ..board_state import file_state
from ..errors import ErrorCode, OpenKonnectError

#: Bounds on the copy, so that a board saved in a home directory does not copy it.
MAX_FILES = 5000
MAX_BYTES = 512 * 1024 * 1024

_SUFFIXES = (
    ".kicad_pcb",
    ".kicad_pro",
    ".kicad_prl",
    ".kicad_sch",
    ".kicad_dru",
    ".kicad_sym",
    ".kicad_mod",
    ".kicad_wks",
    ".kct",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".csv",
)
_NAMES = ("sym-lib-table", "fp-lib-table")
_SHEET_FILE = re.compile(r'\(property\s+"Sheet ?file"\s+"((?:[^"\\]|\\.)*)"')


def _too_large(root: str) -> OpenKonnectError:
    return OpenKonnectError(
        ErrorCode.KICAD_TOOLS_FAILED,
        "The project is too large to copy for the check. Keep the board in a project "
        "directory of its own.",
        details={"directory": root, "max_files": MAX_FILES, "max_bytes": MAX_BYTES},
    )


class ProjectCopy:
    """The copy of one board's project under ``tmp``."""

    def __init__(self, board_path: str, sha256: str, tmp: str) -> None:
        board_dir = os.path.dirname(os.path.abspath(board_path))
        #: The directory whose layout the copy mirrors: the board's parent.
        self.source = os.path.dirname(board_dir)
        # Keep the directory names: kct treats some of them differently.
        self.root = os.path.join(os.path.realpath(tmp), os.path.basename(self.source) or "root")
        self.not_copied: list[str] = []
        self._files = 0
        self._bytes = 0
        os.makedirs(self.root)

        if os.path.isfile(os.path.join(self.source, "project.kct")):
            self._tree(self.source)
        else:
            self._tree(board_dir)
            for name in ("manufacturing", "output"):
                self._tree(os.path.join(self.source, name))
        self._sheets()

        self.board = self._target(os.path.join(board_dir, os.path.basename(board_path)))
        if not os.path.isfile(self.board):
            self._file(board_path)
        copied = file_state(self.board)["sha256"]
        if copied != sha256:
            raise OpenKonnectError(
                ErrorCode.STALE_INPUT,
                "The board file changed before it could be checked, so there is no verdict. "
                "Run signoff_check again when nothing else is writing the board.",
                details={"path": board_path, "sha256_before": sha256, "sha256_after": copied},
            )

    def _target(self, path: str) -> str:
        return os.path.normpath(os.path.join(self.root, os.path.relpath(path, self.source)))

    def _file(self, path: str) -> None:
        target = self._target(path)
        if os.path.exists(target):
            return
        try:
            size = os.path.getsize(path)
            self._files += 1
            self._bytes += size
            if self._files > MAX_FILES or self._bytes > MAX_BYTES:
                raise _too_large(self.source)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(path, target)  # follows links: the copy never points back
        except OSError:
            self.not_copied.append(path)

    def _tree(self, top: str) -> None:
        seen: set[str] = set()
        for directory, subdirs, names in os.walk(top, followlinks=True):
            real = os.path.realpath(directory)
            if real in seen:
                subdirs[:] = []
                continue
            seen.add(real)
            if len(seen) > MAX_FILES:
                raise _too_large(top)
            subdirs[:] = sorted(d for d in subdirs if not d.startswith("."))
            bundle = "manufacturing" in os.path.relpath(directory, self.source).split(os.sep)
            for name in sorted(names):
                if bundle or name in _NAMES or name.lower().endswith(_SUFFIXES):
                    self._file(os.path.join(directory, name))

    def _sheets(self) -> None:
        """Copy sub-sheets that lie outside the copied directories.

        A sheet that cannot be placed in the copy is listed in ``not_copied``,
        so that ERC without it cannot pass.
        """
        queue = []
        for directory, _, names in os.walk(self.root):
            queue += [os.path.join(directory, n) for n in names if n.endswith(".kicad_sch")]
        while queue:
            sheet = queue.pop()
            original = os.path.join(self.source, os.path.relpath(sheet, self.root))
            try:
                with open(sheet, encoding="utf-8", errors="replace") as f:
                    refs = _SHEET_FILE.findall(f.read())
            except OSError:
                self.not_copied.append(original)
                continue
            for ref in refs:
                if os.path.isabs(ref) or "${" in ref:
                    continue  # KiCad reads it where it is
                path = os.path.normpath(os.path.join(os.path.dirname(original), ref))
                if not os.path.isfile(path) or os.path.exists(self._target(path)):
                    continue
                if os.path.relpath(path, self.source).split(os.sep)[0] == os.pardir:
                    self.not_copied.append(path)
                    continue
                self._file(path)
                queue.append(self._target(path))

    def original_paths(self, value: Any) -> Any:
        """``value`` with the copy's paths replaced by the user's."""
        if isinstance(value, str):
            escaped = json.dumps(self.root)[1:-1]
            return value.replace(self.root, self.source).replace(escaped, self.source)
        if isinstance(value, dict):
            return {k: self.original_paths(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.original_paths(v) for v in value]
        return value
