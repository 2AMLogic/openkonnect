"""Files KiCad and ``kct`` leave in ``tests/fixtures/`` stay out of ``git status`` (#33).

The ignore checks ask git itself (``git check-ignore``, ``git ls-files -ci``)
against the repo's real ``.gitignore``. Only committed ``.gitignore`` rules
count: a match from a developer's ``core.excludesFile`` or the clone's
``.git/info/exclude`` neither satisfies nor breaks a check, so local runs agree
with CI (#42). They skip when git or a work tree is unavailable (for example,
in an unpacked sdist). No KiCad needed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from .conftest import remove_kct_artifacts

REPO = Path(__file__).resolve().parent.parent

IGNORED = [
    "tests/fixtures/board.kicad_prl",
    "tests/fixtures/board.kicad_pro",
    "tests/fixtures/board.route.json",
    "tests/fixtures/~board.kicad_pcb.lck",
    "tests/fixtures/~board.kicad_pro.lck",
    "tests/fixtures/~selection.kicad_pcb.lck",
    "tests/fixtures/~selection.kicad_pro.lck",
    "tests/fixtures/~zones.kicad_pcb.lck",
    "anywhere/x.kicad_prl",
    "anywhere/~x.kicad_pcb.lck",
]

NOT_IGNORED = [
    "tests/fixtures/board.kicad_pcb",
    "tests/fixtures/selection.kicad_pcb",
    "tests/fixtures/zones.kicad_pcb",
    "tests/fixtures/fp_edge.kicad_pcb",
    "boards/x/x.kicad_pro",
]


# ``git check-ignore`` rejects literal and glob pathspec modes ("pathspec magic
# not supported by this command"), so a caller's setting must not reach it.
_PATHSPEC_ENV = ("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS")


def _git(*args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _PATHSPEC_ENV}
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        text=True,
        check=False,
        input=input,
        env=env,
    )


@pytest.fixture(scope="module")
def git_tree() -> frozenset[str]:
    """Skip without git or a work tree; return the tracked ``.gitignore`` files."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    r = _git("rev-parse", "--is-inside-work-tree")
    if r.returncode != 0 or r.stdout.strip() != "true":
        pytest.skip("not a git work tree")
    r = _git("ls-files", "-z")
    assert r.returncode == 0, r.stderr
    return frozenset(p for p in r.stdout.split("\0") if PurePosixPath(p).name == ".gitignore")


def _parse_check_ignore_z(stdout: str) -> tuple[str, str, str, str] | None:
    """Parse one ``check-ignore -v -z`` record into ``(source, line, pattern, path)``.

    The record is ``<source>\\0<line>\\0<pattern>\\0<path>\\0``, unquoted, so any
    field may hold ``:``. Empty output (no match) yields ``None``.
    """
    if stdout == "":
        return None
    fields = stdout.split("\0")
    assert len(fields) == 5 and fields[4] == "", f"not one -z record: {stdout!r}"
    source, line, pattern, path = fields[:4]
    return source, line, pattern, path


def _repo_ignore_source(
    path: str, tracked: frozenset[str]
) -> tuple[str | None, subprocess.CompletedProcess[str]]:
    """Return the tracked ``.gitignore`` whose rule ignores ``path``, if any.

    ``check-ignore -v -z --stdin`` reports only the highest-precedence match, as
    the NUL-terminated record ``<source>\\0<line>\\0<pattern>\\0<path>\\0`` with no
    C-quoting (see :func:`_parse_check_ignore_z`); repo ``.gitignore`` files outrank
    ``.git/info/exclude`` and ``core.excludesFile``, so when a committed rule
    matches it is the one reported. A match from any other source, or a
    negated (``!``) pattern, yields ``None``.
    """
    r = _git("check-ignore", "-v", "-z", "--stdin", "--no-index", input=path + "\0")
    if r.returncode == 1:
        return None, r
    assert r.returncode == 0, f"{path}: {r.stdout!r}{r.stderr}"
    parsed = _parse_check_ignore_z(r.stdout)
    assert parsed is not None and parsed[3] == path, f"{path}: {r.stdout!r}"
    source, _line, pattern, _path = parsed
    if source not in tracked or pattern.startswith("!"):
        return None, r
    return source, r


def test_parse_check_ignore_z_keeps_colons_in_every_field():
    record = "a:b/.gitignore\x002\x00x:*.kicad_prl\x00a:b/x:y.kicad_prl\x00"
    assert _parse_check_ignore_z(record) == (
        "a:b/.gitignore",
        "2",
        "x:*.kicad_prl",
        "a:b/x:y.kicad_prl",
    )


def test_parse_check_ignore_z_empty_is_no_match():
    assert _parse_check_ignore_z("") is None


@pytest.mark.parametrize("path", IGNORED)
def test_kicad_and_kct_files_are_ignored(git_tree, path):
    source, r = _repo_ignore_source(path, git_tree)
    assert source is not None, (
        f"{path} is not ignored by a tracked .gitignore: {r.stdout!r}{r.stderr}"
    )


@pytest.mark.parametrize("path", NOT_IGNORED)
def test_sources_and_real_projects_are_not_ignored(git_tree, path):
    source, r = _repo_ignore_source(path, git_tree)
    assert source is None, f"{path} is ignored by {source}: {r.stdout!r}"


def test_no_tracked_file_is_ignored(git_tree):
    r = _git("ls-files", "-ci", "--exclude-per-directory=.gitignore")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_remove_kct_artifacts_deletes_only_the_route_record(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)")
    (tmp_path / "board.kicad_pro").write_text("{}")
    (tmp_path / "board.route.json").write_text("{}")
    remove_kct_artifacts(board)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["board.kicad_pcb", "board.kicad_pro"]


def test_remove_kct_artifacts_is_a_no_op_when_absent(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)")
    remove_kct_artifacts(board)
    assert [p.name for p in tmp_path.iterdir()] == ["board.kicad_pcb"]
