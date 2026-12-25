"""LAY-09 ``design_rules``: the open board's rules, as saved in its project files.

Only the open board's project is learned from KiCad over IPC. The rules come
from ``<project>.kicad_pro`` and ``<project>.kicad_dru`` on disk, loaded by
kicad-tools. This module walks the dict and tree kicad-tools returns; it parses
no file itself and writes none.

The loaded project dict is read directly, not through kicad-tools'
``get_netclass_definitions`` and its siblings: those insert containers that are
missing, with a synthesized ``Default`` class among them, so their results do
not say what the file says.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any, TypeVar

from kicad_tools.core.project_file import load_project
from kicad_tools.core.sexp_file import load_design_rules
from kicad_tools.sexp import SExp

from .. import errors as E
from ..board_state import file_state
from ..session import Session
from .common import check_str, require_board, require_saved

DESCRIPTION = (
    "Report the design rules of the open board's project, read from the SAVED project "
    "files: the board minimums and the net classes with their patterns and assigned "
    "nets (<project>.kicad_pro), and the custom rules (<project>.kicad_dru, if there is "
    "one). Unsaved edits made in KiCad's rules dialog are not visible. Lengths are in "
    "millimetres; booleans and counts are as stored. board_minimums.values uses the "
    "project file's own key names. In a net class, null means the file does not set "
    "that value for the class; defaults that KiCad or kicad-tools would fill in are "
    "not reported. Custom rule values are the text of the .kicad_dru file, units "
    "included, in file order. Optional filters, both exact and case-sensitive: "
    "net_class keeps only that net class (board minimums and custom rules are still "
    "reported; openkonnect does not work out which custom rules apply to it); rule "
    "matches a custom rule's name or a board minimum's key such as 'min_clearance', "
    "and reports only the matching sections. An unknown name is not_found. This does "
    "not run DRC or compare the rules with a manufacturer's limits."
)

NOTE = (
    "Read from the saved project files. Unsaved edits made in KiCad's rules dialog are "
    "not visible on KiCad 10."
)

#: Net class keys that are PCB lengths in millimetres. Reported as ``<key>_mm``.
_CLASS_LENGTHS = (
    "clearance",
    "track_width",
    "via_diameter",
    "via_drill",
    "microvia_diameter",
    "microvia_drill",
    "diff_pair_width",
    "diff_pair_gap",
    "diff_pair_via_gap",
)

#: Net class keys that only style the drawing (schematic widths are not in mm),
#: so they are not design rules and are left out.
_CLASS_DISPLAY = frozenset(
    {"pcb_color", "schematic_color", "line_style", "wire_width", "bus_width"}
)

_T = TypeVar("_T")


def design_rules(session: Session, net_class: Any = None, rule: Any = None) -> dict[str, Any]:
    net_class = check_str("net_class", net_class)
    rule = check_str("rule", rule)
    ref = require_board(session)
    require_saved(ref)
    if not ref.project_dir or not ref.project_name:
        raise E.OpenKonnectError(
            E.ErrorCode.NO_DOCUMENT,
            "KiCad reports no project for the open board, so there are no project files "
            "to read. Open the board through its project, then call this tool again.",
            details={"kind": "project"},
        )
    base = os.path.join(ref.project_dir, ref.project_name)
    files: list[dict[str, str]] = []

    project_path = f"{base}.kicad_pro"
    project = _read(project_path, load_project, files)
    if project is None:
        raise E.OpenKonnectError(
            E.ErrorCode.NO_DOCUMENT,
            f"The open board's project file {project_path} does not exist. Save the "
            "project in KiCad, then call this tool again.",
            details={"kind": "project", "path": project_path},
        )

    rules_path = f"{base}.kicad_dru"
    tree = _read(rules_path, load_design_rules, files)

    minimums = _board_minimums(project, project_path)
    classes = _net_classes(project, project_path)
    custom = _custom_rules(tree, rules_path)

    result: dict[str, Any] = {
        "source": "saved_file",
        "note": NOTE,
        "board": {"path": ref.path},
        "files": files,
        "board_minimums": minimums,
        "net_classes": classes,
        "custom_rules": custom,
    }
    if net_class is not None:
        _keep_class(result, net_class)
    if rule is not None:
        _keep_rule(result, rule, net_class)
    return result


# -- reading -------------------------------------------------------------------


def _failed(path: str, message: str, **details: Any) -> E.OpenKonnectError:
    return E.OpenKonnectError(
        E.ErrorCode.KICAD_TOOLS_FAILED, message, details={"path": path, **details}
    )


def _read(path: str, load: Callable[[str], _T], files: list[dict[str, str]]) -> _T | None:
    """``load(path)`` through kicad-tools, or None when there is no such file.

    Appends the file's path and hash to ``files``. The hash is taken on both
    sides of the load, so it is the hash of what was loaded.
    """
    try:
        before = file_state(path)
        if not before["exists"]:
            return None
        data = load(path)
        after = file_state(path)
    except Exception as exc:  # whatever kicad-tools raises, it is its failure
        raise _failed(
            path,
            f"kicad-tools could not read {path}. Fix the file (or save it again from "
            "KiCad), then call this tool again.",
            exception=type(exc).__name__,
            kicad_tools_message=str(exc),
        ) from exc
    if after["sha256"] != before["sha256"]:
        raise E.OpenKonnectError(
            E.ErrorCode.STALE_INPUT,
            f"{path} changed while it was being read. Call this tool again.",
            retryable=True,
            details={"path": path},
        )
    files.append({"path": path, "sha256": before["sha256"]})
    return data


def _section(data: Any, keys: tuple[str, ...], kind: type, path: str) -> Any:
    """``data[k1][k2]...`` if the file has it, else None. Never inserts anything.

    Raises ``kicad_tools_failed`` when a value on the way is present but is not
    the JSON type a project file has there.
    """
    node = data
    for depth, key in enumerate((None, *keys)):
        if key is not None:
            node = node.get(key)
            if node is None:
                return None
        expected = dict if depth < len(keys) else kind
        if not isinstance(node, expected):
            where = ".".join(keys[:depth]) or "the top level"
            raise _failed(
                path,
                f"{path} is not a KiCad project file that can be read: {where} is not "
                f"a JSON {'object' if expected is dict else 'array'}.",
            )
    return node


def _entries(data: Any, keys: tuple[str, ...], name_key: str, path: str) -> list[dict] | None:
    """A list of objects that each carry the string ``name_key``, or None if absent."""
    items = _section(data, keys, list, path)
    if items is None:
        return None
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get(name_key), str):
            raise _failed(
                path,
                f"{path}: an entry of {'.'.join(keys)} is not an object with a "
                f"'{name_key}' string.",
            )
    return items


# -- the project file ----------------------------------------------------------


def _board_minimums(project: Any, path: str) -> dict[str, Any]:
    # Not kicad-tools' get_rule_defaults: it reads rules.defaults, which holds
    # none of the minimums.
    values = _section(project, ("board", "design_settings", "rules"), dict, path)
    result: dict[str, Any] = {"present": bool(values), "values": dict(values or {})}
    if not values:
        result["reason"] = "The project file sets no board minimums."
    return result


def _net_classes(project: Any, path: str) -> dict[str, Any]:
    defined = _entries(project, ("net_settings", "classes"), "name", path)
    patterns = _entries(project, ("net_settings", "netclass_patterns"), "netclass", path) or []
    assignments = _section(project, ("net_settings", "netclass_assignments"), dict, path) or {}

    assigned: dict[str, list[str]] = {}
    for net, names in assignments.items():
        for name in names if isinstance(names, list) else [names]:
            if isinstance(name, str):
                assigned.setdefault(name, []).append(net)

    classes = []
    for entry in defined or []:
        name = entry["name"]
        row: dict[str, Any] = {"name": name, "priority": entry.get("priority")}
        row.update({f"{key}_mm": entry.get(key) for key in _CLASS_LENGTHS})
        row["patterns"] = [p.get("pattern") for p in patterns if p["netclass"] == name]
        row["assigned_nets"] = assigned.get(name, [])
        row["other"] = {
            k: v
            for k, v in entry.items()
            if k not in _CLASS_LENGTHS and k not in _CLASS_DISPLAY and k not in ("name", "priority")
        }
        classes.append(row)

    names = {row["name"] for row in classes}
    result: dict[str, Any] = {
        "present": bool(classes),
        "classes": classes,
        # Patterns and assignments that name a class the file does not define.
        "undefined_class_patterns": [dict(p) for p in patterns if p["netclass"] not in names],
        "undefined_class_assignments": {k: v for k, v in assigned.items() if k not in names},
    }
    if not classes:
        result["reason"] = "The project file defines no net classes."
    return result


# -- the custom rules ----------------------------------------------------------


def _text(node: SExp) -> str:
    """An atom as written in the file, without the quotes."""
    return node.value if isinstance(node.value, str) else node.to_string(compact=True)


def _clauses(nodes: list[SExp]) -> dict[str, Any]:
    """``{name: value}`` for list nodes; a name used twice collects a list."""
    found: dict[str, list[Any]] = {}
    for node in nodes:
        found.setdefault(node.name, []).append(_value(node))
    return {name: values[0] if len(values) == 1 else values for name, values in found.items()}


def _value(node: SExp) -> Any:
    """What follows a clause's name: True for a bare flag, text, a list, or clauses."""
    atoms = [_text(c) for c in node.children if c.is_atom]
    lists = [c for c in node.children if not c.is_atom]
    if lists:
        return {**_clauses(lists), **({"values": atoms} if atoms else {})}
    if not atoms:
        return True
    return atoms[0] if len(atoms) == 1 else atoms


def _rule(node: SExp) -> dict[str, Any]:
    atoms = [_text(c) for c in node.children if c.is_atom]
    lists = [c for c in node.children if not c.is_atom]
    constraints = []
    for c in (c for c in lists if c.name == "constraint"):
        args = [_text(a) for a in c.children if a.is_atom]
        row: dict[str, Any] = {"type": args[0] if args else None}
        row.update(_clauses([a for a in c.children if not a.is_atom]))
        if args[1:]:
            row["values"] = args[1:]
        constraints.append(row)
    result: dict[str, Any] = {
        "name": atoms[0] if atoms else None,
        "severity": None,
        "layer": None,
        "condition": None,
    }
    result.update(_clauses([c for c in lists if c.name != "constraint"]))
    result["constraints"] = constraints
    # The whole rule, so nothing the fields above do not model is lost.
    result["text"] = node.to_string(compact=True)
    return result


def _custom_rules(tree: SExp | None, path: str) -> dict[str, Any]:
    if tree is None:
        return {
            "present": False,
            "rules": [],
            "reason": f"No custom rules: {path} does not exist.",
        }
    rules, other = [], []
    version = None
    for node in tree.children:
        if node.name == "rule":
            rules.append(_rule(node))
        elif node.name == "version":
            version = _value(node)
        else:
            other.append(node.to_string(compact=True))
    result: dict[str, Any] = {"present": True, "version": version, "rules": rules}
    if other:
        result["other"] = other
    return result


# -- filters -------------------------------------------------------------------


def _keep_class(result: dict[str, Any], name: str) -> None:
    section = result["net_classes"]
    matched = [c for c in section["classes"] if c["name"] == name]
    if not matched:
        available = [c["name"] for c in section["classes"]]
        raise E.not_found(
            f"The saved project file defines no net class named {name!r}.",
            net_class=name,
            available=available,
        )
    result["net_classes"] = {"present": True, "classes": matched}


def _keep_rule(result: dict[str, Any], name: str, net_class: str | None) -> None:
    minimums = result.pop("board_minimums")
    custom = result.pop("custom_rules")
    if net_class is None:
        del result["net_classes"]
    matched = [r for r in custom["rules"] if r["name"] == name]
    if name in minimums["values"]:
        result["board_minimums"] = {"present": True, "values": {name: minimums["values"][name]}}
    if matched:
        result["custom_rules"] = {**custom, "rules": matched}
        result["custom_rules"].pop("other", None)
    if name not in minimums["values"] and not matched:
        raise E.not_found(
            f"No custom rule or board minimum named {name!r} in the saved project files.",
            rule=name,
            available_custom_rules=[r["name"] for r in custom["rules"]],
            available_board_minimums=sorted(minimums["values"]),
        )
