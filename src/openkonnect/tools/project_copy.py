"""A private, hash-verified copy of a saved board and the files the engines read with it.

The engines of ``signoff_check`` run on this copy, never on the user's files: a
board that changes and changes back during a check cannot reach them, and what
they write (``.kicad_prl``) is thrown away with the copy.

The copy keeps the layout: the board's directory, and its parent's
``project.kct``, ``manufacturing`` and ``output``. When ``project.kct`` is in the
parent, the whole parent is the project and is copied. Only design files are
copied (by suffix), everything under a ``manufacturing`` directory, and the
local 3D models the board names. The artifact paths of ``project.kct`` are
rebound so that they name the copy.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import yaml
from kicad_tools.core.sheet_properties import sheet_file
from kicad_tools.pcb.model_audit import audit_pcb_models
from kicad_tools.sexp import parse_file
from kicad_tools.spec import load_spec
from kicad_tools.sync.discover import (
    SOURCE_PROJECT_KCT,
    pcb_matches_spec,
    project_spec_for_pcb,
    resolve_schematic_for_pcb,
    resolve_schematic_with_spec,
)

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
#: The ``project.artifacts`` keys of ``project.kct`` that name a file.
_ARTIFACTS = ("schematic", "pcb", "pcb_routed", "project")


def _too_large(root: Path) -> OpenKonnectError:
    return OpenKonnectError(
        ErrorCode.KICAD_TOOLS_FAILED,
        "The project is too large to copy for the check. Keep the board in a project "
        "directory of its own.",
        details={"directory": str(root), "max_files": MAX_FILES, "max_bytes": MAX_BYTES},
    )


def _source_schematic(board: Path) -> tuple[Path | None, str | None]:
    """Use kct's board matching and discovery, but refuse a missing declared schematic."""
    config = project_spec_for_pcb(board)
    if config is not None:
        try:
            if not config.is_file():
                raise ValueError("project.kct must be a regular file")
            if config.stat().st_size > MAX_BYTES:
                raise _too_large(config.parent)
            spec = load_spec(config)
        except (OSError, ValueError) as exc:
            raise OpenKonnectError(
                ErrorCode.KICAD_TOOLS_FAILED,
                "Could not read the project declaration for schematic selection.",
                details={"path": str(config), "reason": str(exc)},
            ) from None
        artifacts = spec.project.artifacts
        if artifacts and artifacts.schematic and pcb_matches_spec(board, config, spec):
            return config.parent / artifacts.schematic, SOURCE_PROJECT_KCT
    return resolve_schematic_with_spec(board, None)


class ProjectCopy:
    """The copy of one board's project under ``tmp``."""

    def __init__(self, board_path: str, sha256: str, tmp: str) -> None:
        board = Path(board_path).resolve()
        self._schematic = _source_schematic(board)
        self.source = board.parent.parent
        # Mirror the board's directory and its parent. kct uses their layout.
        self.root = Path(tmp).resolve() / (self.source.name or "root")
        self.not_copied: list[str] = []
        self._files = 0
        self._bytes = 0
        self.root.mkdir()

        if (self.source / "project.kct").is_file():
            self._tree(self.source)
        else:
            self._tree(board.parent)
            for name in ("manufacturing", "output"):
                self._tree(self.source / name)

        self._file(board)
        self.board = str(self._target(board))
        copied = file_state(self.board)["sha256"]
        if copied != sha256:
            raise OpenKonnectError(
                ErrorCode.STALE_INPUT,
                "The board file changed before it could be checked, so there is no verdict. "
                "Run signoff_check again when nothing else is writing the board.",
                details={"path": board_path, "sha256_before": sha256, "sha256_after": copied},
            )
        self._rebind_declaration(board)
        self._stage_models(board)

    def _rebind_declaration(self, board: Path) -> None:
        """Point the copied ``project.kct`` at the copy, not at the user's files.

        An artifact path that is absolute, or leaves the mirrored layout and
        comes back, would otherwise stop naming the copied board, and kct would
        skip the project's requirements.
        """
        config = project_spec_for_pcb(board)
        if config is None:
            return
        staged = self._target(config)
        if not staged.is_file():
            raise self._declaration_error(config)
        data = yaml.safe_load(staged.read_text(encoding="utf-8"))
        artifacts = ((data or {}).get("project") or {}).get("artifacts") or {}
        rebound = {}
        for key in _ARTIFACTS:
            value = artifacts.get(key)
            if not value:
                continue
            named = config.parent / value
            named = named.parent.resolve() / named.name
            if named.is_relative_to(self.source):
                rebound[key] = Path(os.path.relpath(named, config.parent)).as_posix()
        if any(artifacts[key] != value for key, value in rebound.items()):
            artifacts.update(rebound)
            staged.unlink()  # copy2 kept the mode, which may be read-only
            staged.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        before = pcb_matches_spec(board, config, load_spec(config))
        if pcb_matches_spec(self.board, staged, load_spec(staged)) != before:
            raise self._declaration_error(config)

    @staticmethod
    def _declaration_error(config: Path) -> OpenKonnectError:
        return OpenKonnectError(
            ErrorCode.KICAD_TOOLS_FAILED,
            "The project declaration could not be staged in the private project.",
            details={"path": str(config)},
        )

    def _stage_models(self, board: Path) -> None:
        """Copy the project's own 3D models, which ``kct check`` looks for.

        A model that kct classifies differently on the copy was not staged, and
        is listed in ``not_copied``.
        """
        try:
            original = audit_pcb_models(board).refs
        except Exception:  # noqa: BLE001 - kct check reports a board it cannot read
            return
        for _, _, _, path in original:
            if path and os.path.isfile(path):
                model = Path(os.path.abspath(path))
                if model.is_relative_to(self.source):
                    self._file(model)
        staged = audit_pcb_models(Path(self.board)).refs
        for (_, raw, before, path), (_, _, after, _) in zip(original, staged, strict=True):
            missed = str(path or raw)
            if before != after and missed not in self.not_copied:
                self.not_copied.append(missed)

    def _target(self, path: Path) -> Path:
        return self.root / path.relative_to(self.source)

    def _file(self, path: Path) -> None:
        target = self._target(path)
        if target.exists():
            return
        try:
            if not path.is_file():
                self.not_copied.append(str(path))
                return
            self._files += 1
            self._bytes += path.stat().st_size
            if self._files > MAX_FILES or self._bytes > MAX_BYTES:
                raise _too_large(self.source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)  # follows links: the copy never points back
        except OSError:
            self.not_copied.append(str(path))

    def _tree(self, top: Path, *, recursive: bool = True) -> None:
        resolved: dict[Path, Path] = {}
        for directory, subdirs, names in os.walk(top, followlinks=True):
            folder = Path(directory)
            real = folder.resolve()
            if real == self.root:
                subdirs.clear()
                continue
            # Sibling aliases need a copy at each path. Only a return to an
            # ancestor of this path would recurse into a directory cycle.
            if any(resolved.get(parent) == real for parent in folder.parents):
                self.not_copied.append(str(folder))
                subdirs.clear()
                continue
            resolved[folder] = real
            if len(resolved) > MAX_FILES:
                raise _too_large(top)
            subdirs[:] = sorted(d for d in subdirs if not d.startswith(".")) if recursive else []
            bundle = "manufacturing" in folder.relative_to(self.source).parts
            for name in sorted(names):
                if bundle or name in _NAMES or name.lower().endswith(_SUFFIXES):
                    self._file(folder / name)

    def stage_schematic(self) -> tuple[Path | None, str | None]:
        """Stage the selected root and its dependencies for kct's explicit input."""
        sheet, source = self._schematic
        if sheet is None:
            # A partial copy (for example, one of two candidate roots) must not
            # turn ambiguous source discovery into an unintended ERC target.
            unexpected = resolve_schematic_for_pcb(self.board)
            if unexpected is not None:
                raise self._sheet_error(self.original_paths(str(unexpected)))
            return None, None

        # Resolve the directory as the filesystem does (including links and ".."),
        # keeping the filename used by the schematic's project settings.
        sheet = sheet.parent.resolve() / sheet.name
        if not sheet.is_relative_to(self.source) or not sheet.is_file():
            raise self._sheet_error(sheet)
        if not self._target(sheet).exists():
            self._tree(sheet.parent, recursive=sheet.parent != self.source)
        self._sheets(sheet)
        return self._target(sheet), source

    @staticmethod
    def _sheet_error(path: Path | str) -> OpenKonnectError:
        return OpenKonnectError(
            ErrorCode.KICAD_TOOLS_FAILED,
            f"The schematic input {str(path)!r} could not be staged in the private project.",
            details={"path": str(path)},
        )

    def _sheets(self, root_sheet: Path) -> None:
        """Follow only the selected hierarchy. Every sheet must resolve inside the copy."""
        pending = [root_sheet]
        seen: set[Path] = set()
        while pending:
            sheet = pending.pop()
            if sheet in seen:
                continue
            seen.add(sheet)
            self._file(sheet)
            target = self._target(sheet)
            try:
                children = parse_file(target).find_children("sheet")
            except (OSError, ValueError):
                raise self._sheet_error(sheet) from None
            for child in children:
                ref = sheet_file(child)
                if not ref or os.path.isabs(ref) or "${" in ref:
                    raise self._sheet_error(ref or sheet)
                # The same relative reference must land at the corresponding
                # file in both trees, including when it traverses "..".
                original = sheet.parent / ref
                child_path = Path(os.path.abspath(original))
                if (
                    not child_path.is_relative_to(self.source)
                    or not original.is_file()
                    or not child_path.is_file()
                    or not child_path.samefile(original)
                    or self._target(child_path) != Path(os.path.abspath(target.parent / ref))
                ):
                    raise self._sheet_error(child_path)
                pending.append(child_path)

    def original_paths(self, value: Any) -> Any:
        """``value`` with the copy's paths replaced by the user's."""
        if isinstance(value, str):
            root, source = str(self.root), str(self.source)
            escaped = json.dumps(root)[1:-1]
            return value.replace(root, source).replace(escaped, json.dumps(source)[1:-1])
        if isinstance(value, dict):
            return {k: self.original_paths(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.original_paths(v) for v in value]
        return value
