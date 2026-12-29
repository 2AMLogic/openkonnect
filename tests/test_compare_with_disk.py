"""SES-12 ``compare_with_disk`` against a fake PCB editor.

The diffs run the installed, locked ``kct pcb diff`` on boards derived from the
fixtures. A stub runner stands in only where the test is about how a run of
``kct`` ends. After every call the temporary directory must be gone.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import anyio
import pytest
from kicad_tools.pcb.diff import KINDS as KCT_KINDS
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.backend import BoardRef
from openkonnect.board_state import file_state
from openkonnect.kct import CommandResult, default_runner
from openkonnect.server import build_server
from openkonnect.tools import compare_with_disk as C
from openkonnect.tools.compare_with_disk import compare_with_disk

from .conftest import SELECTION_BOARD, ZONES_BOARD, FakeBackend, make_session
from .file_sync_fakes import (
    CODES,
    KICAD_EDITOR,
    KicadSaveFake,
    SyncFake,
    board_on_disk,
    connection_cases,
    kicad_save_form,
    sha,
)

SAVED = Path(SELECTION_BOARD).read_text(encoding="utf-8")
ZONES = Path(ZONES_BOARD).read_text(encoding="utf-8")


def edit(text: str, old: str, new: str) -> str:
    """``text`` with the first ``old`` replaced; a fixture that lost ``old`` fails loudly."""
    assert old in text, old
    return text.replace(old, new, 1)


def footprint_block(text: str, ref: str) -> str:
    """The whole ``(footprint …)`` list whose reference is ``ref``."""
    mark = text.index(f'(property "Reference" "{ref}"')
    start = text.rindex("\t(footprint ", 0, mark)
    return text[start : text.index("\n\t)\n", mark) + len("\n\t)\n")]


def with_item(text: str, item: str) -> str:
    """``text`` with ``item`` appended inside the top-level list."""
    return text.rstrip().removesuffix(")") + f"\t{item}\n)\n"


MOVED = edit(SAVED, "(at 110 60)", "(at 111 60)")
NO_R3 = edit(SAVED, footprint_block(SAVED, "R3"), "")
R4 = (
    footprint_block(SAVED, "R3")
    .replace('"R3"', '"R4"')
    .replace("6f1d1a3e-1003-", "6f1d1a3e-1004-")
    .replace("(at 130 65)", "(at 135 70)")
)
WITH_R4 = edit(SAVED, "\t(gr_rect", R4 + "\t(gr_rect")
BOARD_TEXT = with_item(
    SAVED,
    '(gr_text "note" (at 120 70) (layer "F.SilkS") '
    '(uuid "6f1d1a3e-9000-4000-8000-000000000001") '
    "(effects (font (size 1 1) (thickness 0.15))))",
)
SEGMENT_1 = "6f1d1a3e-2000-4000-8000-000000000001"
VIA_ID = "6f1d1a3e-9000-4000-8000-000000000002"
WITH_VIA = with_item(
    SAVED,
    f'(via (at 109 57) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1) (uuid "{VIA_ID}"))',
)

#: The only backend calls a comparison may make: nothing saves, reverts or selects.
READ_CALLS = {"ping", "open_boards", "board_text", "kicad_version"}


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """Temporary comparison directories land here, and none may be left behind."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    yield d
    assert list(d.iterdir()) == []


def project_on_disk(tmp_path: Path, saved: str = SAVED):
    d = tmp_path / "proj"
    d.mkdir()
    ref = board_on_disk(d, saved)
    (d / "demo.kicad_pro").write_text('{"meta": {"version": 3}}\n')
    return d, ref


@pytest.fixture
def project(tmp_path):
    return project_on_disk(tmp_path)


def tree(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()}


def compare(ref, editor: str, kinds=None, **kw):
    return compare_with_disk(make_session(SyncFake(ref, editor=editor)), kinds, **kw)


def never_runs(argv, timeout_s, cwd):
    raise AssertionError("kct ran")


def changed_groups(result) -> set[str]:
    """The summary groups that list anything."""
    return {
        group
        for group, entry in result["summary"].items()
        if any(v for k, v in entry.items() if k != "pads") or any(entry.get("pads", {}).values())
    }


# -- what differs -------------------------------------------------------------


def test_identical_board_does_not_differ_and_kct_is_not_needed(project):
    d, ref = project
    before = tree(d)
    fake = SyncFake(ref)
    r = compare_with_disk(make_session(fake), runner=never_runs)

    assert r["ok"], r
    assert (r["differs"], r["basis"]) == (False, "bytes")
    assert "byte-identical" in r["basis_note"]
    assert list(r["summary"]) == list(C.KINDS) == r["kinds"]
    assert changed_groups(r) == set()
    assert r["saved_file"] == {"path": ref.path, "exists": True, "sha256": sha(SAVED)}
    assert r["meta"]["diff_timeout_s"] == C.DIFF_TIMEOUT_S
    assert set(fake.calls) <= READ_CALLS, fake.calls
    assert tree(d) == before


def test_kicad_save_form_is_a_canonical_match(tmp_path):
    ref = board_on_disk(tmp_path, kicad_save_form(KICAD_EDITOR))
    fake = KicadSaveFake(ref, editor=KICAD_EDITOR, kicad_version="10.0.7")
    r = compare_with_disk(make_session(fake), runner=never_runs)
    assert (r["differs"], r["basis"]) == (False, "canonical"), r


def test_moved_footprint(project):
    d, ref = project
    before, state = tree(d), file_state(ref.path)
    fake = SyncFake(ref, editor=MOVED)

    r = compare_with_disk(make_session(fake))  # real kct

    assert r["ok"], r
    assert (r["differs"], r["basis"]) == (True, "kct_pcb_diff"), r
    footprints = r["summary"]["footprints"]
    assert footprints["moved"] == ["R1"]
    assert footprints["added"] == footprints["removed"] == footprints["changed"] == []
    assert sorted(footprints["pads"]["changed"]) == ["R1.1", "R1.2"]
    assert changed_groups(r) == {"footprints"}
    assert r["other_kinds_differ"] == []
    assert set(fake.calls) <= READ_CALLS, fake.calls
    assert file_state(ref.path) == state
    assert tree(d) == before


@pytest.mark.parametrize(
    "editor, status, ref_des",
    [(NO_R3, "removed", "R3"), (WITH_R4, "added", "R4")],
    ids=["removed", "added"],
)
def test_added_and_removed_footprint(project, editor, status, ref_des):
    _, ref = project
    r = compare(ref, editor)
    assert r["differs"] is True, r
    footprints = r["summary"]["footprints"]
    assert footprints[status] == [ref_des]
    assert sorted(footprints["pads"][status]) == [f"{ref_des}.1", f"{ref_des}.2"]
    assert footprints["moved"] == footprints["changed"] == []


def test_changed_value_is_changed_not_moved(project):
    _, ref = project
    r = compare(ref, edit(SAVED, '(property "Value" "1k"', '(property "Value" "2k2"'))
    footprints = r["summary"]["footprints"]
    assert (footprints["changed"], footprints["moved"]) == (["R3"], []), r


def test_added_via_and_removed_segment(project):
    _, ref = project
    start = WITH_VIA.index("\t(segment")
    end = WITH_VIA.index("\t(segment", start + 1)
    r = compare(ref, WITH_VIA[:start] + WITH_VIA[end:])
    assert r["differs"] is True, r
    copper = r["summary"]["copper"]
    assert copper["added"] == [{"id": VIA_ID, "kind": "via", "layer": "F.Cu-B.Cu", "net": "VIN"}]
    assert copper["removed"] == [
        {"id": SEGMENT_1, "kind": "segment", "layer": "F.Cu", "net": "VIN"}
    ]
    assert changed_groups(r) == {"copper"}


def test_zone_changes(tmp_path):
    _, ref = project_on_disk(tmp_path, ZONES)
    r = compare(ref, edit(ZONES, "(priority 2)", "(priority 5)"))
    assert r["differs"] is True, r
    (changed,) = r["summary"]["zones"]["changed"]
    assert changed == {
        "id": "6f1d1a3e-4000-4000-8000-000000000002",
        "kind": "zone",
        "layer": "F.Cu",
        "net": "GND",
    }
    assert changed_groups(r) == {"zones"}


def test_graphics_change(project):
    _, ref = project
    r = compare(ref, edit(SAVED, "(end 140 75)", "(end 141 75)"))
    (changed,) = r["summary"]["graphics"]["changed"]
    assert changed["layer"] == "Edge.Cuts" and "net" not in changed, r


def test_every_kct_item_kind_belongs_to_a_group():
    assert sorted(k for members in C.KIND_GROUPS.values() for k in members) == sorted(KCT_KINDS)


# -- no false clean (C-5) ------------------------------------------------------


@pytest.mark.parametrize(
    "editor",
    [
        BOARD_TEXT,
        edit(SAVED, "(thickness 1.6)", "(thickness 1.2)"),
        edit(SAVED, "(at 0 -1.5 0)", "(at 0 -2.5 0)"),
    ],
    ids=["board-text", "board-thickness", "reference-field-moved"],
)
def test_a_change_kct_ignores_is_not_reported_as_a_match(project, editor):
    _, ref = project
    r = compare(ref, editor)  # real kct
    assert r["ok"], r
    assert (r["differs"], r["basis"]) == ("unknown", "kct_pcb_diff"), r
    assert "not a match" in r["basis_note"] and "does not compare" in r["basis_note"]
    assert changed_groups(r) == set()


# -- kinds ----------------------------------------------------------------------


@pytest.mark.parametrize("kinds", [["copper"], "copper", ["copper", "copper"]])
def test_kinds_limits_the_summary(project, kinds):
    _, ref = project
    r = compare(ref, edit(WITH_VIA, "(at 110 60)", "(at 111 60)"), kinds)
    assert r["differs"] is True, r
    assert r["kinds"] == ["copper"] and list(r["summary"]) == ["copper"]
    assert [i["id"] for i in r["summary"]["copper"]["added"]] == [VIA_ID]
    assert r["other_kinds_differ"] == ["footprints"]


def test_differences_only_in_other_kinds_are_named_not_hidden(project):
    _, ref = project
    r = compare(ref, MOVED, ["zones"])
    assert r["differs"] == "unknown", r
    assert r["other_kinds_differ"] == ["footprints"]
    assert "footprints" in r["basis_note"]
    assert list(r["summary"]) == ["zones"]


@pytest.mark.parametrize("kinds", [None, []])
def test_no_kinds_means_every_kind(project, kinds):
    _, ref = project
    assert compare(ref, SAVED, kinds)["kinds"] == list(C.KINDS)


@pytest.mark.parametrize(
    "kinds", [["tracks"], "", ["copper", "nope"], 3, {"copper": True}, [1], [None]]
)
def test_bad_kinds_is_invalid_argument_before_kicad(project, kinds):
    _, ref = project
    fake = SyncFake(ref, editor=MOVED)
    r = compare_with_disk(make_session(fake), kinds)
    assert r["ok"] is False
    assert r["error"]["code"] == "invalid_argument", r
    assert fake.calls == []


# -- when the boards cannot be compared ----------------------------------------


def assert_not_compared(r, *words: str) -> None:
    assert r["ok"], r
    assert (r["differs"], r["basis"]) == ("unknown", "none"), r
    assert "summary" not in r
    for word in words:
        assert word in r["basis_note"], r["basis_note"]


def test_the_temporary_directory_holds_the_comparison_and_is_removed(project, private_tempdir):
    d, ref = project
    session = make_session(SyncFake(ref, editor=MOVED))
    seen: dict[str, object] = {}

    def spy(argv, timeout_s, cwd):
        saved, snapshot = Path(argv[-2]), Path(argv[-1])
        assert argv[1:5] == ["pcb", "diff", "--format", "json"]
        assert timeout_s == C.DIFF_TIMEOUT_S
        assert saved.parent == snapshot.parent == Path(cwd)
        assert Path(cwd).parent == private_tempdir  # outside the project
        assert saved.read_text(encoding="utf-8") == SAVED
        assert snapshot.read_text(encoding="utf-8") == MOVED
        assert snapshot.with_suffix(".kicad_pro").is_file()
        assert session.run_tool(lambda s: {})["ok"]  # the session lock is free
        seen["cwd"] = cwd
        seen["result"] = default_runner(argv, timeout_s, cwd)
        return seen["result"]

    r = compare_with_disk(session, runner=spy)

    assert seen["result"].returncode == 2
    assert r["differs"] is True, r
    assert not os.path.exists(seen["cwd"])


def test_board_kct_cannot_load_is_unknown(project):
    _, ref = project
    r = compare(ref, SAVED[: len(SAVED) // 2])  # real kct, exit 1
    assert_not_compared(r, "exit code 1")


@pytest.mark.parametrize(
    "result, words",
    [
        (CommandResult(None, "", "", timed_out=True), "did not finish"),
        (CommandResult(1, "", "Error: old: cannot load"), "cannot load"),
        (CommandResult(0, "not json", ""), "could not be read"),
        (CommandResult(2, "", "usage: kct"), "could not be read"),
        (CommandResult(2, '{"items": []}', ""), "disagree"),
        (CommandResult(2, '{"items": [{"kind": "hologram"}]}', ""), "could not be read"),
    ],
    ids=["timeout", "load-failure", "not-json", "usage-error", "inconsistent", "unknown-kind"],
)
def test_a_kct_run_that_gives_no_diff_is_unknown(project, result, words):
    _, ref = project
    r = compare(ref, MOVED, runner=lambda *a: result, kct="/bin/kct")
    assert_not_compared(r, words)


def test_missing_kct_is_unknown(project, monkeypatch):
    _, ref = project
    monkeypatch.setattr(C, "find_kct", lambda: None)
    assert_not_compared(compare(ref, MOVED), "not found on PATH")


def test_kct_that_cannot_start_is_unknown(project, tmp_path):
    _, ref = project
    assert_not_compared(compare(ref, MOVED, kct=str(tmp_path / "no-kct")), "could not be run")


def test_an_unexpected_exception_is_structured_and_leaves_nothing(project, monkeypatch):
    _, ref = project

    def boom(items, kinds):
        raise RuntimeError("boom")

    monkeypatch.setattr(C, "_diff_result", boom)
    r = compare(ref, MOVED)
    assert r["error"]["code"] == "internal_error", r


def test_snapshot_that_cannot_be_written_is_unknown(project):
    d, ref = project
    (d / "demo.kicad_dru").mkdir()  # an unreadable project file
    r = compare(ref, MOVED, runner=never_runs)
    assert_not_compared(r, "snapshot could not be written", "demo.kicad_dru")


def test_temporary_directory_that_cannot_be_made_is_unknown(project, monkeypatch, tmp_path):
    _, ref = project
    with monkeypatch.context() as m:
        m.setattr(tempfile, "tempdir", str(tmp_path / "no-such-dir"))
        r = compare(ref, MOVED, runner=never_runs)
    assert_not_compared(r, "could not be used")


def test_board_text_not_served_is_unknown(project):
    _, ref = project
    r = compare_with_disk(make_session(SyncFake(ref, text_supported=False)), runner=never_runs)
    assert_not_compared(r, "did not serve the board as text")


def test_saved_file_gone_from_disk_is_unknown(project):
    _, ref = project
    fake = SyncFake(ref)
    os.remove(ref.path)
    r = compare_with_disk(make_session(fake), runner=never_runs)
    assert_not_compared(r, "no longer on disk")
    assert r["saved_file"] == {"path": ref.path, "exists": False, "sha256": None}
    assert not os.path.exists(ref.path)


def test_file_written_during_the_comparison_is_unknown(project, monkeypatch):
    """The capture saw one file; a different one must not be diffed under its hash."""
    _, ref = project
    monkeypatch.setattr(C, "read_bytes", lambda path: WITH_VIA.encode())
    assert_not_compared(compare(ref, MOVED, runner=never_runs), "changed")


# -- SES-07 and the capture's bound -------------------------------------------


def test_never_saved_board_is_no_document():
    ref = BoardRef(path=None, file_name="", project_dir=None, project_name=None)
    r = compare_with_disk(make_session(FakeBackend(open_boards=[[ref]])))
    assert r["error"]["code"] == "no_document", r


@pytest.mark.parametrize("code", CODES)
def test_connection_errors(project, code):
    _, ref = project
    _, session_kw, script = next(c for c in connection_cases(ref) if c[0] == code)
    r = compare_with_disk(make_session(SyncFake(ref, **script), **session_kw), runner=never_runs)
    assert r["ok"] is False
    assert r["error"]["code"] == code, r
    assert "differs" not in r


def test_timeout_during_capture(project):
    _, ref = project

    class Slow(SyncFake):
        def board_text(self, ref):
            time.sleep(0.3)
            return super().board_text(ref)

    r = compare_with_disk(make_session(Slow(ref), timeout_s=0.05), runner=never_runs)
    assert r["error"]["code"] == "timeout", r


# -- over MCP ---------------------------------------------------------------------


def test_over_mcp(project):
    _, ref = project
    session = make_session(SyncFake(ref, editor=MOVED))

    async def go():
        server = build_server(session)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            tools = (await client.list_tools()).tools
            good = await client.call_tool("compare_with_disk", {"kinds": ["footprints"]})
            bad = await client.call_tool("compare_with_disk", {"kinds": 3})
            return tools, good, bad

    tools, good, bad = anyio.run(go)
    (tool,) = [t for t in tools if t.name == "compare_with_disk"]
    assert tool.annotations.readOnlyHint is True
    assert tool.inputSchema["properties"]["kinds"]["anyOf"][0]["items"]["enum"] == list(C.KINDS)
    assert "kinds" not in tool.inputSchema.get("required", [])
    assert good.isError is False, good.structuredContent
    assert good.structuredContent["summary"]["footprints"]["moved"] == ["R1"]
    assert bad.isError is True
    assert bad.structuredContent["error"]["code"] == "invalid_argument"
