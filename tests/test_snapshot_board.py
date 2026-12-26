"""SES-11 ``snapshot_board`` against a fake PCB editor.

The load check runs the installed ``kct`` where the test is about loading, and a
stub runner where it is about something else.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.backend import BoardRef
from openkonnect.board_state import file_state
from openkonnect.kct import CommandResult
from openkonnect.server import build_server
from openkonnect.tools import snapshot_board as S
from openkonnect.tools.snapshot_board import capture_board, snapshot_board, write_snapshot

from .conftest import SELECTION_BOARD, FakeBackend, make_session, timed_out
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
#: The fixture with R1 moved: a loadable board that is not the saved one.
EDITED = SAVED.replace("(at 110 60)", "(at 111 60)")
PRO = '{"meta": {"version": 3}}\n'
DRU = "(version 1)\n"

#: The only backend calls a snapshot may make: nothing saves, reverts or selects.
READ_CALLS = {"ping", "open_boards", "board_text", "kicad_version"}


def loads_ok(argv, timeout_s, cwd):
    return CommandResult(0, "", "")


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    ref = board_on_disk(d, SAVED)
    (d / "demo.kicad_pro").write_text(PRO)
    (d / "demo.kicad_dru").write_text(DRU)
    return d, ref


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """Temporary snapshot directories land under the test's own directory."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


def tree(d: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p.relative_to(d)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(d.rglob("*"))
        if p.is_file()
    }


def snap(fake, output_dir=None, **kw):
    kw.setdefault("runner", loads_ok)
    kw.setdefault("kct", "/bin/kct")
    return snapshot_board(make_session(fake), output_dir, **kw)


def test_holds_unsaved_text_and_leaves_the_saved_file_alone(project, private_tempdir):
    d, ref = project
    fake = SyncFake(ref, editor=EDITED)
    before, state = tree(d), file_state(ref.path)

    r = snapshot_board(make_session(fake))  # real kct

    assert r["ok"], r
    path = Path(r["snapshot"]["path"])
    assert path.read_text(encoding="utf-8") == EDITED
    assert r["snapshot"]["sha256"] == sha(EDITED)
    assert r["snapshot"]["size"] == len(EDITED.encode())
    assert r["snapshot"]["id"] in path.name
    assert r["snapshot"]["time"].endswith("+00:00")
    assert r["saved_file"] == {"path": ref.path, "exists": True, "sha256": sha(SAVED)}
    assert r["differs"] is True
    assert r["comparison"] == "canonical"
    assert "not proof of an unsaved edit" in r["differs_note"]
    assert r["load_check"]["outcome"] == "ok"
    assert r["meta"]["load_timeout_s"] == S.LOAD_TIMEOUT_S
    assert r["meta"]["timeout_s"] > 0
    # A new temporary directory, outside the project.
    assert path.parent.parent == private_tempdir
    assert tree(d) == before
    assert file_state(ref.path) == state


def test_makes_no_save_revert_or_selection_call(project):
    _, ref = project
    fake = SyncFake(ref, editor=EDITED)
    assert snap(fake)["ok"]
    assert set(fake.calls) <= READ_CALLS, fake.calls
    assert "board_text" in fake.calls


@pytest.mark.parametrize(
    "editor, version, saved, lookups",
    [
        (EDITED, "10.0.7", True, 1),
        (EDITED, "10.0.9", True, 1),
        (SAVED, "10.0.7", True, 0),
        (SAVED, "10.0.9", True, 0),
        (EDITED, "10.0.7", False, 0),
    ],
    ids=["edited-10.0.7", "edited-10.0.9", "identical-10.0.7", "identical-10.0.9", "file-gone"],
)
def test_kicad_is_asked_for_its_version_at_most_once(project, editor, version, saved, lookups):
    """Only a byte mismatch needs the version, and one reply settles the comparison."""
    _, ref = project
    fake = SyncFake(ref, editor=editor, kicad_version=version)
    if not saved:
        os.remove(ref.path)
    r = snap(fake)
    assert r["ok"], r
    assert fake.calls.count("kicad_version") == lookups, fake.calls


@pytest.mark.parametrize("version, comparison", [("10.0.7", "canonical"), ("10.0.9", "bytes")])
def test_a_second_version_request_is_never_made(project, version, comparison):
    """A timeout scripted behind the first reply is not reached, so the snapshot is written."""
    _, ref = project
    fake = SyncFake(ref, editor=EDITED, kicad_version=[version, timed_out()])
    r = snap(fake)
    assert r["ok"], r
    assert (r["differs"], r["comparison"]) == (True, comparison), r
    assert fake.calls.count("kicad_version") == 1, fake.calls
    assert Path(r["snapshot"]["path"]).read_text(encoding="utf-8") == EDITED


def test_a_timeout_on_the_required_version_request_writes_nothing(project, private_tempdir):
    """The one lookup an edited board needs still binds: its timeout propagates."""
    _, ref = project
    fake = SyncFake(ref, editor=EDITED, kicad_version=[timed_out()])
    r = snap(fake)
    assert r["error"]["code"] == "timeout", r
    assert fake.calls.count("kicad_version") == 1, fake.calls
    assert list(private_tempdir.iterdir()) == []


@pytest.mark.parametrize("version", ["10.0.7", "10.0.9"])
def test_byte_identical_board_does_not_differ(project, version):
    _, ref = project
    r = snap(SyncFake(ref, kicad_version=version))
    assert (r["differs"], r["comparison"]) == (False, "bytes"), r


@pytest.mark.parametrize(
    "version, differs, comparison", [("10.0.7", False, "canonical"), ("10.0.9", True, "bytes")]
)
def test_kicad_save_form_is_compared_as_the_version_allows(tmp_path, version, differs, comparison):
    ref = board_on_disk(tmp_path, kicad_save_form(KICAD_EDITOR))
    r = snap(KicadSaveFake(ref, editor=KICAD_EDITOR, kicad_version=version))
    assert (r["differs"], r["comparison"]) == (differs, comparison), r


def test_saved_file_gone_from_disk_is_unknown(project):
    _, ref = project
    fake = SyncFake(ref)
    os.remove(ref.path)
    r = snap(fake)
    assert r["ok"], r
    assert r["differs"] == "unknown" and r["comparison"] == "none"
    assert r["saved_file"] == {"path": ref.path, "exists": False, "sha256": None}
    assert not os.path.exists(ref.path)


def test_project_files_are_copied_under_the_snapshot_stem(project, tmp_path):
    d, ref = project
    out = tmp_path / "out" / "nested"  # created when missing
    r = snap(SyncFake(ref), str(out))
    assert r["ok"], r
    stem = Path(r["snapshot"]["path"]).with_suffix("")
    assert stem.parent == out
    assert r["project_files"]["missing"] == []
    assert r["project_files"]["copied"] == [
        {"source": str(d / "demo.kicad_pro"), "path": f"{stem}.kicad_pro"},
        {"source": str(d / "demo.kicad_dru"), "path": f"{stem}.kicad_dru"},
    ]
    assert Path(f"{stem}.kicad_pro").read_text() == PRO
    assert Path(f"{stem}.kicad_dru").read_text() == DRU
    assert "saved on disk" in r["project_files"]["note"]


def test_absent_project_files_are_listed_as_missing(tmp_path):
    ref = board_on_disk(tmp_path, SAVED)
    out = tmp_path / "out"
    r = snap(SyncFake(ref), str(out))
    assert r["ok"], r
    assert r["project_files"]["copied"] == []
    assert r["project_files"]["missing"] == [
        str(tmp_path / "demo.kicad_pro"),
        str(tmp_path / "demo.kicad_dru"),
    ]
    assert [p.name for p in out.iterdir()] == [Path(r["snapshot"]["path"]).name]


def test_project_directory_as_output_dir_leaves_every_file_alone(project):
    """The snapshot's name never equals the board's, so this is allowed."""
    d, ref = project
    before = tree(d)
    first = snap(SyncFake(ref, editor=EDITED), str(d))
    second = snap(SyncFake(ref, editor=EDITED), str(d))
    assert first["ok"] and second["ok"], (first, second)
    assert first["snapshot"]["path"] != second["snapshot"]["path"] != ref.path
    after = tree(d)
    assert {k: after[k] for k in before} == before
    assert len(after) == len(before) + 6


@pytest.mark.parametrize("where", ["board", "project_file", "relative", "nul", "not_a_string"])
def test_bad_output_dir_is_refused_before_kicad_and_writes_nothing(project, where):
    d, ref = project
    output_dir = {
        "board": ref.path,  # would put the snapshot on the open board's own path
        "project_file": str(d / "demo.kicad_pro"),
        "relative": "snapshots",
        "nul": str(d / "a\x00b"),
        "not_a_string": 3,
    }[where]
    fake = SyncFake(ref, editor=EDITED)
    before = tree(d)
    r = snap(fake, output_dir)
    assert r["ok"] is False
    assert r["error"]["code"] == "invalid_argument"
    assert fake.calls == []
    assert tree(d) == before


@pytest.mark.parametrize("taken", [".kicad_pcb", ".kicad_pro", ".kicad_dru"])
def test_an_existing_file_is_never_overwritten(project, tmp_path, monkeypatch, taken):
    d, ref = project
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(S, "_new_id", lambda when: "fixed")
    (out / f"demo-snapshot-fixed{taken}").write_text("mine")
    before = tree(out)
    r = snap(SyncFake(ref, editor=EDITED), str(out))
    assert r["ok"] is False
    assert r["error"]["code"] == "invalid_argument"
    assert tree(out) == before


def test_a_symlink_to_the_board_at_the_snapshot_name_is_refused(project, tmp_path, monkeypatch):
    _, ref = project
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(S, "_new_id", lambda when: "fixed")
    (out / "demo-snapshot-fixed.kicad_pcb").symlink_to(ref.path)
    r = snap(SyncFake(ref, editor=EDITED), str(out))
    assert r["error"]["code"] == "invalid_argument", r
    assert Path(ref.path).read_text() == SAVED


@pytest.mark.parametrize("output", ["named", "temporary"])
def test_a_failed_write_removes_what_it_created(
    project, tmp_path, monkeypatch, private_tempdir, output
):
    _, ref = project
    out = tmp_path / "out"
    out.mkdir()

    def fail(path):
        raise OSError("disk full")

    monkeypatch.setattr(S, "file_state", fail)
    r = snap(SyncFake(ref), str(out) if output == "named" else None)
    assert r["error"]["code"] == ("invalid_argument" if output == "named" else "internal_error"), r
    assert list(out.iterdir()) == []
    assert list(private_tempdir.iterdir()) == []


def test_unreadable_project_file_writes_nothing(project, tmp_path):
    d, ref = project
    (d / "demo.kicad_dru").unlink()
    (d / "demo.kicad_dru").mkdir()
    out = tmp_path / "out"
    r = snap(SyncFake(ref), str(out))
    assert r["error"]["code"] == "internal_error", r
    assert not out.exists()


def test_never_saved_board_is_no_document(private_tempdir):
    ref = BoardRef(path=None, file_name="", project_dir=None, project_name=None)
    fake = FakeBackend(open_boards=[[ref]])
    r = snap(fake)
    assert r["error"]["code"] == "no_document", r
    assert r["error"]["details"]["saved"] is False
    assert "board_text" not in fake.calls
    assert list(private_tempdir.iterdir()) == []


@pytest.mark.parametrize("code", CODES)
def test_connection_errors_write_nothing(project, private_tempdir, code):
    _, ref = project
    _, session_kw, script = next(c for c in connection_cases(ref) if c[0] == code)
    fake = SyncFake(ref, **script)
    r = snapshot_board(make_session(fake, **session_kw))
    assert r["error"]["code"] == code, r
    assert list(private_tempdir.iterdir()) == []


def test_board_text_not_served_is_a_structured_error(project, private_tempdir):
    _, ref = project
    r = snap(SyncFake(ref, text_supported=False))
    assert r["error"]["code"] == "unsupported_on_this_kicad", r
    assert list(private_tempdir.iterdir()) == []


def test_timeout_during_capture_writes_nothing_even_after_the_worker_ends(project, private_tempdir):
    _, ref = project

    class Slow(SyncFake):
        done = False

        def board_text(self, ref):
            time.sleep(0.3)
            self.done = True
            return super().board_text(ref)

    fake = Slow(ref)
    r = snapshot_board(make_session(fake, timeout_s=0.05))
    assert r["error"]["code"] == "timeout", r
    deadline = time.monotonic() + 5
    while not fake.done and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)  # let the abandoned worker finish its capture
    assert fake.done
    assert list(private_tempdir.iterdir()) == []


def kept_snapshot(r) -> Path:
    path = Path(r["error"]["details"]["snapshot_path"])
    assert r["error"]["details"]["snapshot_kept"] is True
    assert str(path) in r["error"]["message"]
    assert r["snapshot"]["path"] == str(path)
    return path


def test_board_kct_cannot_load_is_kicad_tools_failed_and_kept(project):
    _, ref = project
    broken = SAVED[: len(SAVED) // 2]
    r = snapshot_board(make_session(SyncFake(ref, editor=broken)))  # real kct
    assert r["error"]["code"] == "kicad_tools_failed", r
    assert r["error"]["details"]["exit_code"] != 0
    assert kept_snapshot(r).read_text(encoding="utf-8") == broken


def test_missing_kct_is_kicad_tools_failed_and_kept(project, monkeypatch):
    _, ref = project
    monkeypatch.setattr(S, "find_kct", lambda: None)
    r = snapshot_board(make_session(SyncFake(ref)))
    assert r["error"]["code"] == "kicad_tools_failed", r
    assert kept_snapshot(r).is_file()


def test_kct_that_cannot_start_is_kicad_tools_failed_and_kept(project, tmp_path):
    _, ref = project
    r = snapshot_board(make_session(SyncFake(ref)), kct=str(tmp_path / "no-such-kct"))
    assert r["error"]["code"] == "kicad_tools_failed", r
    assert kept_snapshot(r).is_file()


def test_load_check_timeout_is_timeout_and_keeps_the_snapshot(project):
    _, ref = project
    r = snap(SyncFake(ref), runner=lambda *a: CommandResult(None, "", "", timed_out=True))
    assert r["error"]["code"] == "timeout", r
    assert r["error"]["details"]["step"] == "load_check"
    assert kept_snapshot(r).read_text(encoding="utf-8") == SAVED


def test_load_check_runs_without_the_session_lock(project):
    _, ref = project
    session = make_session(SyncFake(ref))

    def runner(argv, timeout_s, cwd):
        assert argv[1:3] == ["pcb", "summary"] and timeout_s == S.LOAD_TIMEOUT_S
        assert session.run_tool(lambda s: {})["ok"]
        return CommandResult(0, "", "")

    r = snapshot_board(session, runner=runner, kct="/bin/kct")
    assert r["ok"], r


def test_capture_and_write_are_reusable(project, tmp_path):
    """What SES-12 calls: capture under run_tool, then write to its own directory."""
    _, ref = project
    session = make_session(SyncFake(ref, editor=EDITED))
    r = session.run_tool(lambda s: {"capture": capture_board(s)})
    assert r["ok"], r
    snapshot = write_snapshot(r["capture"])
    assert Path(snapshot.path).read_text(encoding="utf-8") == EDITED
    assert snapshot.directory == os.path.dirname(snapshot.path)


def test_over_mcp(project, tmp_path):
    _, ref = project
    session = make_session(SyncFake(ref, editor=EDITED))

    async def go():
        server = build_server(session)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("snapshot_board", {"output_dir": str(tmp_path / "o")})

    result = anyio.run(go)
    assert result.isError is False, result.structuredContent
    assert Path(result.structuredContent["snapshot"]["path"]).parent == tmp_path / "o"
