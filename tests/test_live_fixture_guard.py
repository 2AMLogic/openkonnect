"""The one board check behind the ``live_kicad`` fixtures that need a named board (#216).

``require_open_fixture`` in ``tests/conftest.py`` takes the expected fixture and
the paths KiCad reports for its open boards, ignores the boards that were never
saved, and returns the first saved copy with the fixture's basename, or skips
naming the fixture. Five guards use it: ``opened`` (``tests/conftest.py``),
``board`` (``test_live_selection.py``), ``open_fixture`` (``test_live_handoff.py``),
``_require_fixture_open`` (``test_live_session.py``) and ``zones_open``
(``test_live_list_zones.py``).

The matcher is exercised in memory. The wiring is exercised by running the real
guards in a ``pytester`` sandbox that overrides only ``live_session`` with a fake
IPC session, so KiCad is never contacted: the boards open there are the file
names in ``GUARD_OPEN_BOARDS`` (``unsaved`` for a board that was never saved),
each a copy of a fixture in the sandbox's ``tmp_path``. A never-saved board and
a different saved board must skip every guard, and a saved copy of the expected
board must pass it. For ``zones_open``, that copy must be the first board
because ``list_zones`` reads the first board.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .conftest import FIXTURE_BOARD, SELECTION_BOARD, ZONES_BOARD, require_open_fixture

UNSAVED = "unsaved"
SANDBOX = "test_guards.py"


def basename(path: str) -> str:
    return os.path.basename(path)


#: A fixture board that is not the key, as a file name.
OTHER_BOARD = {
    FIXTURE_BOARD: SELECTION_BOARD,
    SELECTION_BOARD: FIXTURE_BOARD,
    ZONES_BOARD: SELECTION_BOARD,
}


def other_board(fixture: str) -> str:
    return basename(OTHER_BOARD[fixture])


def skip_reason(fixture: str, paths: list[str | None]) -> str:
    with pytest.raises(pytest.skip.Exception) as info:
        require_open_fixture(fixture, paths)
    return str(info.value)


@pytest.mark.parametrize(
    "fixture",
    [FIXTURE_BOARD, SELECTION_BOARD, ZONES_BOARD],
    ids=[basename(FIXTURE_BOARD), basename(SELECTION_BOARD), basename(ZONES_BOARD)],
)
def test_a_saved_copy_with_the_fixture_basename_passes(fixture: str, tmp_path: Path):
    copy = str(tmp_path / basename(fixture))
    assert require_open_fixture(fixture, [copy]) == copy


def test_the_first_saved_copy_wins():
    first = os.path.join("a", basename(SELECTION_BOARD))
    second = os.path.join("b", basename(SELECTION_BOARD))
    assert require_open_fixture(SELECTION_BOARD, [None, first, second]) == first


@pytest.mark.parametrize(
    ("paths", "open_boards"),
    [
        ([], "[]"),
        ([None], "[]"),
        ([os.path.join("elsewhere", basename(FIXTURE_BOARD))], f"['{basename(FIXTURE_BOARD)}']"),
        (
            [None, os.path.join("elsewhere", basename(FIXTURE_BOARD))],
            f"['{basename(FIXTURE_BOARD)}']",
        ),
    ],
    ids=["nothing open", "never saved", "other board", "never saved and other board"],
)
def test_without_the_fixture_it_skips_and_names_what_is_open(paths, open_boards):
    assert skip_reason(SELECTION_BOARD, paths) == (
        f"live_kicad: open {SELECTION_BOARD} in KiCad (open boards: {open_boards})"
    )


SANDBOX_CONFTEST = """
import os
import shutil
import sys

import pytest

from openkonnect.tools.session_status import session_status

from tests.conftest import FIXTURE_BOARD, FakeBackend, board_ref, make_session
from tests.test_session_status import unsaved_ref


@pytest.fixture
def live_session(monkeypatch, tmp_path):
    refs = []
    for name in filter(None, os.environ["GUARD_OPEN_BOARDS"].split(",")):
        if name == "unsaved":
            refs.append(unsaved_ref())
        else:
            shutil.copyfile(os.path.join(os.path.dirname(FIXTURE_BOARD), name), tmp_path / name)
            refs.append(board_ref(str(tmp_path), os.path.splitext(name)[0]))
    for module in ("tests.live.test_live_selection", "tests.live.test_live_handoff"):
        monkeypatch.setattr(f"{module}.find_kct", lambda: sys.executable)
    listings = [refs]
    if "GUARD_BOARD_ERROR" in os.environ:
        listings.append(ValueError(os.environ["GUARD_BOARD_ERROR"]))
    session = make_session(FakeBackend(open_boards=listings))
    status = session.run_tool(session_status)
    assert status["ok"] and status["ipc_reachable"], status
    return session
"""

SANDBOX_TESTS = """
from tests.conftest import opened
from tests.live.test_live_handoff import open_fixture
from tests.live.test_live_list_zones import zones_open
from tests.live.test_live_selection import board
from tests.live.test_live_session import _require_fixture_open


def test_opened(opened):
    assert opened is not None


def test_board(board, tmp_path):
    assert board.path == str(tmp_path / "selection.kicad_pcb")


def test_open_fixture(open_fixture, tmp_path):
    assert open_fixture == tmp_path / "selection.kicad_pcb"


def test_zones_open(zones_open):
    assert zones_open is not None


def test_require_fixture_open(live_session):
    assert _require_fixture_open(live_session)["ok"] is True
"""

ANY_BOARD_GUARDS = [
    pytest.param("test_opened", SELECTION_BOARD, id="opened"),
    pytest.param("test_board", SELECTION_BOARD, id="board"),
    pytest.param("test_open_fixture", SELECTION_BOARD, id="open_fixture"),
    pytest.param("test_require_fixture_open", FIXTURE_BOARD, id="_require_fixture_open"),
]
GUARDS = [*ANY_BOARD_GUARDS, pytest.param("test_zones_open", ZONES_BOARD, id="zones_open")]

PRECEDING = {
    "alone": lambda other: [],
    "after unsaved": lambda other: [UNSAVED],
    "after other": lambda other: [other],
}


@pytest.fixture
def sandbox(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeconftest(SANDBOX_CONFTEST)
    pytester.makepyfile(test_guards=SANDBOX_TESTS)
    return pytester


def run_guard(
    sandbox: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    test: str,
    open_boards: list[str],
) -> pytest.RunResult:
    monkeypatch.setenv("GUARD_OPEN_BOARDS", ",".join(open_boards))
    return sandbox.runpytest(f"{SANDBOX}::{test}", "-rs")


def skipped_reason(result: pytest.RunResult) -> str:
    [line] = [out for out in result.outlines if out.startswith("SKIPPED")]
    return line[line.index("live_kicad: ") :]


@pytest.mark.parametrize(("test", "fixture"), GUARDS)
def test_guard_skips_a_never_saved_board(
    sandbox: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, test: str, fixture: str
):
    result = run_guard(sandbox, monkeypatch, test, [UNSAVED])
    result.assert_outcomes(skipped=1)
    assert skipped_reason(result) == f"live_kicad: open {fixture} in KiCad (open boards: [])"


@pytest.mark.parametrize(("test", "fixture"), GUARDS)
def test_guard_skips_a_different_saved_board(
    sandbox: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, test: str, fixture: str
):
    other = other_board(fixture)
    result = run_guard(sandbox, monkeypatch, test, [other])
    result.assert_outcomes(skipped=1)
    assert skipped_reason(result) == (
        f"live_kicad: open {fixture} in KiCad (open boards: ['{other}'])"
    )


@pytest.mark.parametrize("preceding", list(PRECEDING))
@pytest.mark.parametrize(("test", "fixture"), ANY_BOARD_GUARDS)
def test_guard_passes_a_saved_copy_of_its_fixture(
    sandbox: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    test: str,
    fixture: str,
    preceding: str,
):
    boards = [*PRECEDING[preceding](other_board(fixture)), basename(fixture)]
    result = run_guard(sandbox, monkeypatch, test, boards)
    result.assert_outcomes(passed=1)


@pytest.mark.parametrize("following", [[], [basename(FIXTURE_BOARD)]], ids=["alone", "first"])
def test_zones_guard_passes_with_fixture_first(sandbox, monkeypatch, following):
    result = run_guard(sandbox, monkeypatch, "test_zones_open", [basename(ZONES_BOARD), *following])
    result.assert_outcomes(passed=1)


@pytest.mark.parametrize(
    "boards",
    [[], [UNSAVED, basename(ZONES_BOARD)], [basename(FIXTURE_BOARD), basename(ZONES_BOARD)]],
    ids=["nothing open", "unsaved first", "other first"],
)
def test_zones_guard_skips_without_fixture_first(sandbox, monkeypatch, boards):
    result = run_guard(sandbox, monkeypatch, "test_zones_open", boards)
    result.assert_outcomes(skipped=1)
    assert skipped_reason(result).startswith(f"live_kicad: open {ZONES_BOARD} in KiCad")


def test_zones_guard_reports_board_enumeration_errors(sandbox, monkeypatch):
    monkeypatch.setenv("GUARD_BOARD_ERROR", "could not enumerate boards")
    result = run_guard(sandbox, monkeypatch, "test_zones_open", [basename(ZONES_BOARD)])
    result.assert_outcomes(errors=1)
    assert "internal_error" in result.stdout.str()
    assert "could not enumerate boards" in result.stdout.str()
