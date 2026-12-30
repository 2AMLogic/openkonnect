"""REV-02 ``signoff_check`` against a fake PCB editor.

A stub runner plays both engines for the verdict rules and their failures. Some
tests run the installed ``kct check`` with ``kicad-cli`` stubbed. Installed-engine
tests exercise both binaries when ``kicad-cli`` is available.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.board_state import file_state
from openkonnect.kct import CommandResult, default_runner, find_kct
from openkonnect.server import build_server
from openkonnect.tools import project_copy
from openkonnect.tools import signoff_check as S
from openkonnect.tools.signoff_check import signoff_check

from .conftest import FIXTURE_BOARD, SELECTION_BOARD, ZONES_BOARD, make_session
from .file_sync_fakes import (
    CODES,
    EDITED_TEXT,
    FILE_TEXT,
    SyncFake,
    board_on_disk,
    connection_cases,
    sha,
)
from .live import test_live_signoff_check as live_signoff

KCT = "/opt/bin/kct"
CLI = "/opt/bin/kicad-cli"
META = ("drc", "erc", "lvs", "manifest")


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    (d / "demo.kicad_sch").write_text("(kicad_sch)")
    return d, board_on_disk(d, FILE_TEXT)


# -- the two engines, stubbed ----------------------------------------------------


def finding(severity: str, rule: str = "clearance") -> dict:
    locators = dict.fromkeys(("refs", "pads", "nets", "point", "bbox", "layer"))
    head = {"schema_version": 1, "rule_id": rule, "severity": severity, "waived": False}
    return {**head, **locators}


def kct_report(
    board: str,
    *,
    verdict: str = "pass",
    errors: int = 0,
    sub: dict[str, str] | None = None,
    blocking: list[str] | None = None,
    coverage: dict | None = None,
    schematic: dict | None = None,
    **changes,
) -> dict:
    meta = {name: {"status": "PASSED", "detail": f"{name} detail"} for name in META}
    for name, status in (sub or {}).items():
        meta[name]["status"] = status
    document = {
        "schema_version": 1,
        "pcb_sha256": file_state(board)["sha256"],
        "manufacturer": "jlcpcb",
        "verdict": verdict,
        "summary": {
            "errors": errors,
            "warnings": 0,
            "coverage_blocking_unknown": blocking or [],
        },
        "coverage": coverage or {"clearance": {"state": "checked", "reason": None}},
        "meta_checks": {
            **meta,
            "schematic": schematic or {"path": "demo.kicad_sch", "source": "--schematic"},
        },
        "findings": [finding("error")] * errors,
    }
    document.update(changes)
    return document


def cli_entry(severity: str, rule: str = "clearance") -> dict:
    return {"type": rule, "severity": severity, "description": rule, "items": []}


def cli_report(violations=(), unconnected=(), source: str = "demo.kicad_pcb") -> dict:
    return {
        "source": source,
        "kicad_version": "10.0.9",
        "ignored_checks": [{"key": "missing_courtyard", "description": "no courtyard"}],
        "violations": list(violations),
        "unconnected_items": list(unconnected),
        "schematic_parity": [],
    }


class Engines:
    """A runner that plays ``kct check`` and ``kicad-cli pcb drc``.

    ``kct`` and ``cli`` are each a report ``dict``, keyword arguments for
    :func:`kct_report`, a ``str`` to print or write as it is, a
    ``CommandResult`` to end with, or a callable run with the argv.
    """

    def __init__(self, kct=None, cli=None) -> None:
        self.kct = {} if kct is None else kct
        self.cli = cli_report() if cli is None else cli
        self.argv: dict[str, list[str]] = {}
        self.timeouts: dict[str, float] = {}

    def __call__(self, argv, timeout_s, cwd):
        name = "kct" if argv[1] == "check" else "cli"
        self.argv[name] = argv
        self.timeouts[name] = timeout_s
        plan = self.kct if name == "kct" else self.cli
        if callable(plan):
            plan = plan(argv)
        if isinstance(plan, CommandResult):
            return plan
        if name == "kct":
            if not isinstance(plan, str):
                if "--schematic" in argv:
                    sheet = Path(argv[argv.index("--schematic") + 1])
                    reported = {"path": sheet.relative_to(cwd).as_posix(), "source": "--schematic"}
                else:
                    reported = {"path": None, "source": None}
                plan = json.dumps(kct_report(argv[2], schematic=reported, **plan))
            return CommandResult(0, plan, "")
        text = plan if isinstance(plan, str) else json.dumps(plan)
        Path(argv[argv.index("-o") + 1]).write_text(text)
        return CommandResult(0, "Found 0 violations\n", "")


def never_runs(argv, timeout_s, cwd):
    raise AssertionError("an engine ran")


def check(ref, runner=None, *, editor=None, fake=None, **kw):
    fake = fake or SyncFake(ref, editor=editor)
    kw.setdefault("kct", KCT)
    kw.setdefault("kicad_cli", CLI)
    return signoff_check(make_session(fake), runner=runner or Engines(), **kw)


# -- every combination of the two engines ----------------------------------------

_CRASH = CommandResult(1, "", "boom")
KCT_STATES = {
    "pass": {},
    "fail": {"verdict": "fail", "errors": 1},
    "not_run": _CRASH,
}
CLI_STATES = {
    "pass": cli_report(),
    "fail": cli_report([cli_entry("error")]),
    "not_run": _CRASH,
}


@pytest.mark.parametrize("cli_state", CLI_STATES)
@pytest.mark.parametrize("kct_state", KCT_STATES)
def test_every_combination_of_the_engines(project, kct_state, cli_state):
    r = check(project[1], Engines(KCT_STATES[kct_state], CLI_STATES[cli_state]))

    states = (kct_state, cli_state)
    expected = "fail" if "fail" in states else "incomplete" if "not_run" in states else "pass"
    assert r["verdict"] == expected, r
    assert bool(r["reasons"]) == (expected != "pass")
    assert r["ok"] is ("not_run" not in states)
    for name, state in (("kct", kct_state), ("kicad_cli", cli_state)):
        engine = r["engines"][name]
        assert engine["ran"] is (state != "not_run")
        if state == "not_run":
            assert engine["counts"] is None and "findings" not in engine
            assert engine["error"]["code"]
        else:
            assert engine["counts"]["errors"] == (1 if state == "fail" else 0)
            assert engine["counts"]["warnings"] == 0
            assert len(engine["findings"]) == engine["counts"]["total"]


def test_pass_result_shape(project):
    d, ref = project
    engines = Engines()
    r = check(ref, engines)

    assert r["ok"] and r["verdict"] == "pass" and r["reasons"] == []
    assert r["pcb_sha256"] == sha(FILE_TEXT) == r["engines"]["kct"]["pcb_sha256"]
    assert r["board"] == {"path": ref.path}
    assert r["manufacturer"]["used"] == "jlcpcb" and r["manufacturer"]["requested"] is None
    assert r["engines"]["kicad_cli"]["version"] == "10.0.9"
    assert r["engines"]["kicad_cli"]["ignored_checks"] == ["missing_courtyard"]
    assert r["editor"]["action"] == "none" and r["editor"]["editor_matches_file"] is True
    assert "note" not in r["editor"]
    assert r["schematic"]["saved_state"] == "unverified"
    assert "Not verified" in r["schematic"]["note"]
    assert r["schematic"]["read"] == {"path": "demo.kicad_sch", "source": "sibling"}
    assert r["meta"]["kct_timeout_s"] == engines.timeouts["kct"] == S.KCT_TIMEOUT_S
    assert r["meta"]["kicad_cli_timeout_s"] == engines.timeouts["cli"] == S.KICAD_CLI_TIMEOUT_S


def test_pass_is_reachable_with_skipped_coverage(project):
    coverage = {
        "clearance": {"state": "checked", "reason": None},
        "width_consistency": {"state": "skipped", "reason": "opt_in"},
        "thermal_asymmetry": {"state": "unknown", "reason": "x", "blocking": False},
    }
    r = check(project[1], Engines({"coverage": coverage}))

    assert r["ok"] and r["verdict"] == "pass", r
    assert [c["check"] for c in r["engines"]["kct"]["not_run"]] == [
        "width_consistency",
        "thermal_asymmetry",
    ]


@pytest.mark.parametrize("name", META)
def test_a_failed_kct_sub_check_fails_with_no_error_finding(project, name):
    r = check(project[1], Engines({"verdict": "fail", "sub": {name: "FAILED"}}))
    assert r["verdict"] == "fail", r
    assert r["engines"]["kct"]["counts"]["errors"] == 0
    assert any(f"kct's {name} check failed" in reason for reason in r["reasons"])


@pytest.mark.parametrize(
    ("kct", "needle"),
    [
        ({"verdict": "incomplete"}, "verdict is incomplete"),
        ({"blocking": ["via_zone"]}, "via_zone"),
        ({"verdict": "incomplete", "sub": {"manifest": "NOT RUN"}}, "manifest check did not run"),
        ({"sub": {"erc": "NOT RUN"}}, "erc check did not run"),
    ],
)
def test_what_kct_could_not_check_is_incomplete(project, kct, needle):
    r = check(project[1], Engines(kct))
    assert r["ok"] and r["verdict"] == "incomplete", r
    assert any(needle in reason for reason in r["reasons"]), r["reasons"]


def test_fail_wins_over_incomplete_and_both_are_explained(project):
    kct = {"verdict": "fail", "sub": {"drc": "FAILED", "manifest": "NOT RUN"}}
    r = check(project[1], Engines(kct))
    assert r["verdict"] == "fail"
    assert "drc check failed" in r["reasons"][0]
    assert any("manifest check did not run" in reason for reason in r["reasons"])


def test_kct_verdict_fail_alone_fails(project):
    r = check(project[1], Engines({"verdict": "fail"}))
    assert r["verdict"] == "fail" and r["reasons"] == ["kct's verdict is fail."]


def test_unconnected_items_are_counted(project):
    cli = cli_report([cli_entry("warning")], [cli_entry("error", "unconnected_items")])
    r = check(project[1], Engines(cli=cli))

    engine = r["engines"]["kicad_cli"]
    assert r["verdict"] == "fail"
    assert engine["counts"]["errors"] == 1 and engine["counts"]["warnings"] == 1
    assert engine["counts"]["unconnected_items"] == 1
    assert engine["findings"][0]["section"] == "unconnected_items"


def test_warnings_alone_pass(project):
    r = check(project[1], Engines(cli=cli_report([cli_entry("warning")])))
    assert r["verdict"] == "pass"
    assert r["engines"]["kicad_cli"]["counts"]["warnings"] == 1


def test_findings_are_bounded_with_full_counts(project):
    cli = cli_report([cli_entry("warning")] * 150 + [cli_entry("error")] * 3)
    r = check(project[1], Engines(cli=cli))

    engine = r["engines"]["kicad_cli"]
    assert engine["truncated"] is True and len(engine["findings"]) == 100
    assert engine["counts"]["total"] == 153 and engine["counts"]["errors"] == 3
    assert [f["severity"] for f in engine["findings"][:3]] == ["error"] * 3


# -- how the engines are run ------------------------------------------------------


def test_neither_engine_is_told_to_write_the_board(project):
    d, ref = project
    engines = Engines()
    check(ref, engines, mfr="pcbway")

    cli = engines.argv["cli"]
    board = cli[-1]
    assert board != ref.path and Path(board).name == "demo.kicad_pcb"
    sheet = str(Path(board).with_suffix(".kicad_sch"))
    assert engines.argv["kct"] == [
        KCT,
        "check",
        board,
        "--format",
        "json",
        "--schematic",
        sheet,
        "--mfr=pcbway",
    ]
    assert cli[:4] == [CLI, "pcb", "drc", "--refill-zones"]
    assert "--save-board" not in cli
    assert Path(cli[cli.index("-o") + 1]).parent != d
    assert not Path(cli[cli.index("-o") + 1]).parent.exists()


def test_mfr_is_reported(project):
    r = check(project[1], Engines({"manufacturer": "pcbway"}), mfr="pcbway")
    assert r["manufacturer"] == {
        "used": "pcbway",
        "requested": "pcbway",
        "basis": "the mfr argument",
    }


# -- SES-04 first -------------------------------------------------------------------


def test_a_dirty_editor_is_refused_and_neither_engine_runs(project):
    d, ref = project
    fake = SyncFake(ref, editor=EDITED_TEXT)
    r = check(ref, never_runs, fake=fake)

    assert not r["ok"] and "verdict" not in r and "engines" not in r, r
    assert r["error"]["code"] in ("document_dirty", "dirty_state_unknown")
    assert "save_board" not in fake.calls
    assert Path(ref.path).read_text() == FILE_TEXT


def test_an_unknown_state_is_refused(project):
    fake = SyncFake(project[1], text_supported=False)
    r = check(project[1], never_runs, fake=fake)
    assert r["error"]["code"] == "dirty_state_unknown"
    assert "save_board" not in fake.calls


def test_allow_save_saves_first_and_checks_the_saved_board(project):
    d, ref = project
    r = check(ref, editor=EDITED_TEXT, allow_save=True)

    assert r["ok"], r
    assert r["editor"]["action"] == "saved"
    assert r["pcb_sha256"] == sha(EDITED_TEXT) == sha(Path(ref.path).read_text())


@pytest.mark.parametrize("target_editor", [FILE_TEXT, EDITED_TEXT], ids=["clean", "dirty"])
def test_save_permission_only_applies_to_the_checked_board(project, target_editor):
    d, target = project
    work_text = FILE_TEXT.replace("pcbnew", "work")
    work = board_on_disk(d, work_text, name="work")
    # The fake editor holds target_editor for both documents, so work is dirty.
    fake = SyncFake(target, editor=target_editor, open_boards=[[target, work]])

    r = check(target, fake=fake, allow_save=True)

    assert r["ok"] and r["board"]["path"] == target.path, r
    assert r["editor"]["action"] == ("none" if target_editor == FILE_TEXT else "saved")
    assert r["pcb_sha256"] == sha(target_editor)
    assert Path(work.path).read_bytes() == work_text.encode()


def test_an_unconfirmed_match_is_said(project):
    fake = SyncFake(project[1], text_supported=False)
    r = check(project[1], fake=fake, allow_save=True)
    assert r["ok"], r
    assert r["editor"]["editor_matches_file"] == "unknown"
    assert "could not confirm" in r["editor"]["note"]


@pytest.mark.parametrize("arguments", [{"mfr": 5}, {"allow_save": "yes"}], ids=str)
def test_bad_arguments_are_refused_before_kicad(project, arguments):
    fake = SyncFake(project[1])
    r = check(project[1], never_runs, fake=fake, **arguments)
    assert r["error"]["code"] == "invalid_argument", r
    assert fake.calls == []


@pytest.mark.parametrize("code", CODES)
def test_connection_errors(project, code):
    ref = project[1]
    _, config, script = next(c for c in connection_cases(ref) if c[0] == code)
    r = signoff_check(make_session(SyncFake(ref, **script), **config), runner=never_runs)
    assert r["error"]["code"] == code
    assert "verdict" not in r


# -- the board must not change -----------------------------------------------------


@pytest.mark.parametrize("during", ["kct", "cli"])
def test_a_board_changed_during_the_check_is_an_error(project, during):
    ref = project[1]

    def write(plan):
        def run(argv):
            Path(ref.path).write_text(EDITED_TEXT)
            return plan

        return run

    engines = Engines()
    if during == "kct":
        engines = Engines(kct=write(CommandResult(1, "", "boom")))
    else:
        engines = Engines(cli=write(cli_report()))
    r = check(ref, engines)

    assert not r["ok"] and "verdict" not in r, r
    assert r["error"]["code"] == "stale_input"
    assert r["error"]["details"]["sha256_before"] == sha(FILE_TEXT)


# -- engines that give no result ----------------------------------------------------

TIMED_OUT = CommandResult(None, "", "", timed_out=True)


def assert_engine_failed(r, name: str, code: str):
    assert not r["ok"], r
    assert r["error"]["code"] == code, r
    assert r["verdict"] == "incomplete"
    engine = r["engines"][name]
    assert engine["ran"] is False and engine["error"]["code"] == code
    assert engine["counts"] is None and "findings" not in engine
    other = "kicad_cli" if name == "kct" else "kct"
    assert r["engines"][other]["ran"] is True


@pytest.mark.parametrize(
    ("kct", "code"),
    [
        (CommandResult(1, "", "Error loading PCB"), "kicad_tools_failed"),
        (CommandResult(-11, "", ""), "kicad_tools_failed"),
        (TIMED_OUT, "timeout"),
        ("", "kicad_tools_failed"),
        ("not json", "kicad_tools_failed"),
        ("{}", "kicad_tools_failed"),
        ({"pcb_sha256": "0" * 64}, "kicad_tools_failed"),
        ({"findings": None}, "kicad_tools_failed"),
        ({"meta_checks": {}}, "kicad_tools_failed"),
        ({"summary": {"errors": 0, "warnings": 0}}, "kicad_tools_failed"),
        ({"summary": {"errors": 0, "coverage_blocking_unknown": "x"}}, "kicad_tools_failed"),
    ],
    ids=str,
)
def test_a_kct_failure_is_an_error_not_an_empty_success(project, kct, code):
    assert_engine_failed(check(project[1], Engines(kct=kct)), "kct", code)


@pytest.mark.parametrize(
    ("cli", "code"),
    [
        (CommandResult(3, "", "Failed to load board"), "kicad_cli_failed"),
        (CommandResult(-11, "", ""), "kicad_cli_failed"),
        (TIMED_OUT, "timeout"),
        (CommandResult(0, "", ""), "kicad_cli_failed"),  # wrote no report
        ("", "kicad_cli_failed"),
        ("not json", "kicad_cli_failed"),
        ("[]", "kicad_cli_failed"),
        ("{}", "kicad_cli_failed"),
        (cli_report(source="other.kicad_pcb"), "kicad_cli_failed"),
        ({"source": "demo.kicad_pcb", "violations": []}, "kicad_cli_failed"),
        ({**cli_report(), "violations": None}, "kicad_cli_failed"),
        (cli_report([{"severity": "error"}]), "kicad_cli_failed"),
        (cli_report([cli_entry("fatal")]), "kicad_cli_failed"),
    ],
    ids=str,
)
def test_a_kicad_cli_failure_is_an_error_not_an_empty_success(project, cli, code):
    assert_engine_failed(check(project[1], Engines(cli=cli)), "kicad_cli", code)


def test_a_kicad_cli_that_cannot_start_is_missing(project, tmp_path):
    ref = project[1]
    missing = str(tmp_path / "no-such-kicad-cli")

    def run(argv, timeout_s, cwd):
        if argv[1] == "pcb":
            return default_runner(argv, timeout_s, cwd)
        return Engines()(argv, timeout_s, cwd)

    r = check(ref, run, kicad_cli=missing)

    assert r["ok"] and r["verdict"] == "incomplete", r
    assert r["engines"]["kicad_cli"]["error"]["code"] == "kicad_cli_missing"


def test_a_kct_that_cannot_start(project, tmp_path):
    def run(argv, timeout_s, cwd):
        if argv[1] == "check":
            return default_runner(argv, timeout_s, cwd)
        return Engines()(argv, timeout_s, cwd)

    r = check(project[1], run, kct=str(tmp_path / "no-such-kct"))
    assert_engine_failed(r, "kct", "kicad_tools_failed")


def test_missing_kicad_cli_is_incomplete_and_not_an_error(project, monkeypatch):
    monkeypatch.setattr(S, "find_kicad_cli", lambda: None)
    r = check(project[1], kicad_cli=None)

    assert r["ok"] and r["verdict"] == "incomplete", r
    assert r["engines"]["kicad_cli"]["error"]["code"] == "kicad_cli_missing"
    assert r["reasons"] == ["kicad_cli did not run (kicad_cli_missing)."]


def test_missing_kicad_cli_does_not_hide_a_fail(project, monkeypatch):
    monkeypatch.setattr(S, "find_kicad_cli", lambda: None)
    r = check(project[1], Engines({"verdict": "fail", "errors": 2}), kicad_cli=None)
    assert r["verdict"] == "fail"


def test_missing_kct(project, monkeypatch):
    monkeypatch.setattr(S, "find_kct", lambda: None)
    assert_engine_failed(check(project[1], kct=None), "kct", "kicad_tools_failed")


def test_both_engines_failing_reports_both(project):
    r = check(project[1], Engines(_CRASH, _CRASH))
    assert not r["ok"] and r["verdict"] == "incomplete"
    assert r["error"]["code"] == "kicad_tools_failed"
    assert r["engines"]["kicad_cli"]["error"]["code"] == "kicad_cli_failed"


# -- the engines run on a private copy ----------------------------------------------


def seen_board(engines: Engines) -> tuple[Path, Path]:
    return Path(engines.argv["kct"][2]), Path(engines.argv["cli"][-1])


def test_both_engines_read_the_saved_bytes_when_the_source_changes_and_back(project):
    ref = project[1]
    read: list[str] = []

    def change_and_restore(argv):
        Path(ref.path).write_text(EDITED_TEXT)
        read.append(Path(argv[-1]).read_text())
        Path(ref.path).write_text(FILE_TEXT)
        return cli_report()

    r = check(ref, Engines(cli=change_and_restore))

    assert r["ok"], r
    assert read == [FILE_TEXT]


@pytest.mark.parametrize("result", [cli_report(), _CRASH, TIMED_OUT], ids=["ok", "crash", "slow"])
def test_engine_writes_stay_in_the_copy(project, result):
    d, ref = project
    (d / "demo.kicad_prl").write_text("the user's settings")
    neighbour = d.parent / "other"
    neighbour.mkdir()
    (neighbour / "other.kicad_pro").write_text("{}")

    def run(argv):
        Path(argv[-1]).with_suffix(".kicad_prl").write_text("rewritten by the engine")
        # A neighbouring project saves its settings during the check.
        (neighbour / "other.kicad_prl").write_text("saved meanwhile")
        return result

    check(ref, Engines(cli=run))

    assert (d / "demo.kicad_prl").read_text() == "the user's settings"
    assert (neighbour / "other.kicad_prl").read_text() == "saved meanwhile"


def test_the_copy_holds_the_project_and_is_removed(project):
    d, ref = project
    parent = d.parent
    (parent / "project.kct").write_text("project: {name: demo}")
    (parent / "schematics" / "sheets").mkdir(parents=True)
    (parent / "schematics" / "main.kicad_sch").write_text("sch")
    (parent / "manufacturing").mkdir()
    (parent / "manufacturing" / "gerbers.zip").write_bytes(b"zip")
    for name in ("demo.kicad_dru", "demo.net_class_map.json"):
        (d / name).write_text(name)
    found: set[str] = set()

    def look(argv):
        root = Path(argv[-1]).parent.parent
        found.update(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        return cli_report()

    engines = Engines(cli=look)
    check(ref, engines)

    assert {
        "project.kct",
        "schematics/main.kicad_sch",
        "manufacturing/gerbers.zip",
        "proj/demo.kicad_pcb",
        "proj/demo.kicad_dru",
        "proj/demo.net_class_map.json",
    } <= found
    kct_board, cli_board = seen_board(engines)
    assert kct_board == cli_board != Path(ref.path)
    assert not kct_board.exists()


def test_directory_alias_preserves_custom_rules_at_both_paths(tmp_path):
    pcb = tmp_path / "project" / "pcb"
    pcb.mkdir(parents=True)
    ref = board_on_disk(pcb)
    (pcb.parent / "project.kct").write_text(
        "project: {name: demo, artifacts: {pcb: pcb/demo.kicad_pcb}}"
    )
    (pcb.parent / "alias").symlink_to("pcb", target_is_directory=True)
    rules = pcb / "demo.kicad_dru"
    rules.write_text('(version 1)\n(rule "wide tracks" (constraint track_width (min 1mm)))\n')
    staging = tmp_path / "staging"
    staging.mkdir()

    copy = project_copy.ProjectCopy(ref.path, file_state(ref.path)["sha256"], str(staging))

    for staged in (Path(copy.board).with_suffix(".kicad_dru"), copy.root / "alias" / rules.name):
        assert staged.read_bytes() == rules.read_bytes()
        assert not staged.samefile(rules)
    assert copy.not_copied == []


def test_directory_cycle_prevents_a_passing_verdict(project):
    pcb, ref = project
    cycle = pcb / "back"
    cycle.symlink_to(".", target_is_directory=True)

    result = check(ref)

    assert result["verdict"] == "incomplete", result
    assert any(str(cycle) in reason for reason in result["reasons"])


def test_the_parent_is_not_copied_without_a_project_file(project):
    d, ref = project
    (d.parent / "elsewhere").mkdir()
    (d.parent / "elsewhere" / "x.kicad_sch").write_text("sch")
    found: list[bool] = []

    def look(argv):
        found.append((Path(argv[-1]).parent.parent / "elsewhere").exists())
        return cli_report()

    check(ref, Engines(cli=look))
    assert found == [False]


def test_a_sheet_beside_the_project_directory_is_copied(project):
    d, ref = project
    (d.parent / "shared").mkdir()
    (d.parent / "shared" / "psu.kicad_sch").write_text("(kicad_sch)")
    (d / "demo.kicad_sch").write_text(
        '(kicad_sch (sheet (property "Sheetfile" "../shared/psu.kicad_sch")))'
    )
    found: list[bool] = []

    def look(argv):
        found.append((Path(argv[-1]).parent.parent / "shared" / "psu.kicad_sch").is_file())
        return cli_report()

    r = check(ref, Engines(cli=look))
    assert found == [True] and r["verdict"] == "pass", r


def test_a_sheet_that_cannot_be_copied_is_never_a_pass(tmp_path):
    d = tmp_path / "a" / "proj"
    d.mkdir(parents=True)
    ref = board_on_disk(d, FILE_TEXT)
    (tmp_path / "far.kicad_sch").write_text("sheet")
    (d / "demo.kicad_sch").write_text(
        '(kicad_sch (sheet (property "Sheetfile" "../../far.kicad_sch")))'
    )

    r = check(ref)

    assert r["verdict"] == "incomplete", r
    assert r["error"]["details"]["path"] == str(tmp_path / "far.kicad_sch")
    assert not r["engines"]["kct"]["ran"]


def test_reported_paths_are_the_users(project):
    d, ref = project

    def run(argv):
        return kct_report(argv[2], project_rules=[argv[2]])

    def kct(argv, timeout_s, cwd):
        if argv[1] == "check":
            return CommandResult(0, json.dumps(run(argv)), "")
        return Engines()(argv, timeout_s, cwd)

    r = check(ref, kct)
    assert r["engines"]["kct"]["project_rules"] == [ref.path]


def test_a_project_too_large_to_copy_is_an_error(project, monkeypatch):
    monkeypatch.setattr(project_copy, "MAX_FILES", 0)
    r = check(project[1], never_runs)
    assert r["error"]["code"] == "kicad_tools_failed", r
    assert "verdict" not in r


def test_the_scope_note_claims_only_what_ran(project, monkeypatch):
    assert "refilled" in check(project[1])["scope_note"]
    assert "refilled" not in check(project[1], Engines(cli=TIMED_OUT))["scope_note"]
    monkeypatch.setattr(S, "find_kicad_cli", lambda: None)
    assert "refilled" not in check(project[1], kicad_cli=None)["scope_note"]


# -- the installed engines -----------------------------------------------------------


def real_kct(argv, timeout_s, cwd):
    """The installed ``kct``, with ``kicad-cli pcb drc`` stubbed."""
    if argv[1] == "check":
        return default_runner(argv, timeout_s, cwd)
    return Engines(cli=cli_report())(argv, timeout_s, cwd)


@pytest.fixture
def zones(tmp_path):
    d = tmp_path / "zones"
    d.mkdir()
    return d, board_on_disk(d, Path(ZONES_BOARD).read_text(encoding="utf-8"))


# Each sheet is valid. Only the declared root has a dangling label (one ERC error).
_SHEET = """(kicad_sch (version 20250114) (generator "eeschema")
  (uuid d7eea461-a682-4215-9876-aa418b31ed73) (paper "A4") (lib_symbols)
  {label}
  (sheet_instances (path "/" (page "1"))))
"""
_LABEL = """(label "DANGLING" (at 50 50 0) (effects (font (size 1.27 1.27)))
    (uuid df20b8cc-1cc0-4e58-805b-63c97bbde30e))"""


@pytest.fixture(params=["relative", "absolute"])
def declared_schematic(tmp_path, request):
    pcb = tmp_path / "pcb"
    pcb.mkdir()
    ref = board_on_disk(pcb, Path(FIXTURE_BOARD).read_text())
    (pcb / "demo.kicad_sch").write_text(_SHEET.format(label=""))
    # The relative declaration reaches outside the board directory. An absolute
    # declaration inside it still points outside a verbatim copy of project.kct.
    sheets = (tmp_path if request.param == "relative" else pcb) / "schematics"
    sheets.mkdir()
    sheet = sheets / "main.kicad_sch"
    sheet.write_text(_SHEET.format(label=_LABEL))
    sheet.with_suffix(".kicad_pro").write_text('{"meta": {"version": 1}}')
    declared = os.path.relpath(sheet, pcb) if request.param == "relative" else str(sheet)
    (pcb / "project.kct").write_text(
        f"project:\n  name: sign-off fixture\n  artifacts:\n    schematic: {json.dumps(declared)}\n"
    )
    return ref, sheet


def test_stages_the_declared_sheet_and_its_project(declared_schematic):
    ref, sheet = declared_schematic

    def inspect_copy(argv):
        staged = Path(argv[argv.index("--schematic") + 1])
        assert staged != sheet
        assert staged.read_bytes() == sheet.read_bytes()
        assert staged.with_suffix(".kicad_pro").is_file()
        return {}

    engines = Engines(kct=inspect_copy)
    r = check(ref, engines)

    assert r["ok"] and r["verdict"] == "pass", r
    argv = engines.argv["kct"]
    assert not Path(argv[argv.index("--schematic") + 1]).exists()
    assert r["schematic"]["read"] == {
        "path": os.path.relpath(sheet, Path(ref.path).parent),
        "source": "project.kct",
    }


def test_missing_declared_sheet_never_falls_back_to_the_sibling(declared_schematic):
    ref, sheet = declared_schematic
    sheet.unlink()
    engines = Engines()
    r = check(ref, engines)
    assert set(engines.argv) == {"cli"}
    assert r["error"]["code"] == "kicad_tools_failed"
    assert r["error"]["details"]["path"] == str(sheet)
    assert r["verdict"] == "incomplete"


@pytest.mark.parametrize(
    "reported",
    [
        {"path": "demo.kicad_sch", "source": "sibling"},
        {"path": "other/demo.kicad_sch", "source": "--schematic"},
    ],
)
def test_report_for_a_different_schematic_is_rejected(project, reported):
    ref = project[1]
    meta = kct_report(ref.path)["meta_checks"]
    meta["schematic"] = reported
    assert_engine_failed(check(ref, Engines({"meta_checks": meta})), "kct", "kicad_tools_failed")


def test_parent_declaration_for_a_different_board_preserves_sibling_discovery(project):
    d, ref = project
    (d.parent / "project.kct").write_text(
        "project: {name: other, artifacts: {pcb: other.kicad_pcb, schematic: other.kicad_sch}}"
    )
    (d.parent / "other.kicad_sch").write_text("(kicad_sch)")
    r = check(ref)
    assert r["ok"] and r["schematic"]["read"] == {"path": "demo.kicad_sch", "source": "sibling"}


def test_root_outside_the_copied_layout_stops_kct(tmp_path):
    board_dir = tmp_path / "project" / "pcb"
    board_dir.mkdir(parents=True)
    ref = board_on_disk(board_dir)
    external = tmp_path / "external.kicad_sch"
    external.write_text("(kicad_sch)")
    (board_dir / "project.kct").write_text(
        "project: {name: demo, artifacts: {schematic: ../../external.kicad_sch}}"
    )
    engines = Engines()
    r = check(ref, engines)
    assert set(engines.argv) == {"cli"}
    assert r["error"]["code"] == "kicad_tools_failed"
    assert r["error"]["details"]["path"] == str(external)
    assert r["verdict"] == "incomplete"


@pytest.mark.skipif(S.find_kicad_cli() is None, reason="kicad-cli is not installed")
def test_installed_engines_check_the_declared_sheet_in_private(declared_schematic, tmp_path):
    ref, sheet = declared_schematic

    def contents():
        return {
            path.relative_to(tmp_path): path.read_bytes()
            for path in tmp_path.rglob("*")
            if path.is_file()
        }

    before = contents()
    r = signoff_check(make_session(SyncFake(ref)))

    assert contents() == before
    assert r["ok"] and r["verdict"] == "fail", r
    assert r["engines"]["kicad_cli"]["ran"]
    sub = r["engines"]["kct"]["sub_checks"]
    assert sub["erc"]["status"] == "FAILED" and "1 error" in sub["erc"]["detail"]
    assert sub["lvs"]["status"] == "FAILED"
    assert r["schematic"]["read"] == {
        "path": os.path.relpath(sheet, Path(ref.path).parent),
        "source": "project.kct",
    }


def test_real_kct_without_schematic_or_bundle_is_never_a_pass(zones):
    d, ref = zones
    r = check(ref, real_kct, kct=None)

    assert r["ok"], r
    engine = r["engines"]["kct"]
    assert engine["ran"] is True
    assert {engine["sub_checks"][n]["status"] for n in ("erc", "lvs", "manifest")} == {"NOT RUN"}
    assert r["verdict"] in ("incomplete", "fail")
    assert any("manifest check did not run" in reason for reason in r["reasons"])
    assert r["pcb_sha256"] == sha(Path(ref.path).read_text(encoding="utf-8"))


def test_real_kct_unknown_profile_is_invalid_and_stops(zones):
    r = check(zones[1], real_kct, kct=None, mfr="acme")
    assert r["error"]["code"] == "invalid_argument", r
    assert "jlcpcb" in r["error"]["details"]["allowed"]
    assert "verdict" not in r


def test_real_kct_on_a_board_it_cannot_load(project):
    r = check(project[1], real_kct, kct=None, editor="garbage", allow_save=True)
    assert_engine_failed(r, "kct", "kicad_tools_failed")


@pytest.mark.skipif(S.find_kicad_cli() is None, reason="kicad-cli is not installed")
def test_both_installed_engines_leave_the_project_as_it_was(zones):
    d, ref = zones
    (d / "demo.kicad_pro").write_text('{"meta": {"version": 1, "filename": "demo.kicad_pro"}}\n')
    (d / "demo.kicad_prl").write_text('{"board": {"active_layer": 2}}\n')
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    r = signoff_check(make_session(SyncFake(ref)))

    assert r["ok"], r
    assert r["engines"]["kct"]["ran"] and r["engines"]["kicad_cli"]["ran"], r
    assert r["engines"]["kicad_cli"]["version"].startswith("10.")
    assert r["verdict"] in ("incomplete", "fail")
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before


# Exercise the live-test body with the same fake IPC backend as the tool tests.


def test_live_test_preserves_an_unverified_editor_edit(tmp_path, monkeypatch):
    data = Path(SELECTION_BOARD).read_text()
    ref = board_on_disk(tmp_path, data, name="selection")
    edited = data.replace("(title ", '(comment 1 "unsaved") (title ', 1)
    assert edited != data
    fake = SyncFake(ref, editor=edited)
    monkeypatch.setattr(live_signoff, "find_kicad_cli", lambda: CLI)
    session = make_session(fake)
    session.require_reachable()  # the live harness passes an already connected session
    with pytest.raises(pytest.skip.Exception, match="could not confirm"):
        live_signoff.test_live_signoff_check(session)
    assert Path(ref.path).read_text() == data and fake.editor == edited
    assert not {"save_board", "revert_board"}.intersection(fake.calls)


def test_live_test_preserves_a_save_during_the_check(tmp_path, monkeypatch):
    data = Path(SELECTION_BOARD).read_text()
    ref = board_on_disk(tmp_path, data, name="selection")
    fake = SyncFake(ref)
    edited = data + "\n"

    def concurrent_save(argv):
        fake.editor = edited
        Path(ref.path).write_text(edited)
        return cli_report(source="selection.kicad_pcb")

    def run(session, **kw):
        return signoff_check(
            session, runner=Engines(cli=concurrent_save), kct=KCT, kicad_cli=CLI, **kw
        )

    monkeypatch.setattr(live_signoff, "find_kicad_cli", lambda: CLI)
    monkeypatch.setattr(live_signoff, "signoff_check", run)
    session = make_session(fake)
    session.require_reachable()
    with pytest.raises(AssertionError, match="stale_input"):
        live_signoff.test_live_signoff_check(session)
    assert Path(ref.path).read_text() == fake.editor == edited
    assert not {"save_board", "revert_board"}.intersection(fake.calls)


# -- through MCP ---------------------------------------------------------------------


def test_refusal_through_mcp(project):
    async def go():
        server = build_server(make_session(SyncFake(project[1], editor=EDITED_TEXT)))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("signoff_check", {"mfr": None})

    result = anyio.run(go)
    assert result.isError
    assert result.structuredContent["error"]["code"] in ("document_dirty", "dirty_state_unknown")
    assert "engines" not in result.structuredContent


@pytest.mark.parametrize("spelling", ["absolute", "relative", "out_and_back"])
def test_installed_kct_still_matches_the_board_to_its_declaration(tmp_path, spelling):
    """A parent ``project.kct`` keeps describing the copied board."""
    d = tmp_path / "proj" / "pcb"
    d.mkdir(parents=True)
    ref = board_on_disk(d, Path(FIXTURE_BOARD).read_text())
    named = {
        "absolute": ref.path,
        "relative": "pcb/demo.kicad_pcb",
        "out_and_back": "../proj/pcb/demo.kicad_pcb",
    }[spelling]
    declaration = d.parent / "project.kct"
    declaration.write_text(
        "kct_version: '1.0'\n"
        f"project:\n  name: demo\n  artifacts:\n    pcb: '{named}'\n"
        "requirements:\n  manufacturing:\n    layers:\n      preferred: 4\n"
    )
    before = declaration.read_bytes()
    r = check(ref, real_kct, kct=None)

    assert r["verdict"] == "fail", r
    rules = [f["rule_id"] for f in r["engines"]["kct"]["findings"]]
    assert "spec_conformance_layers" in rules, r
    assert declaration.read_bytes() == before


def with_model(text: str, ref: str) -> str:
    """``text`` with its first footprint naming the 3D model ``ref``."""
    start = text.index("(footprint ")
    at = text.index("(layer ", start)
    return f'{text[:at]}(model "{ref}")\n\t\t{text[at:]}'


@pytest.mark.parametrize(
    ("ref", "where"),
    [
        ("${KIPRJMOD}/models/r.wrl", "pcb/models/r.wrl"),
        ("models/r.step", "pcb/models/r.step"),
        ("${KIPRJMOD}/../models/r.wrl", "models/r.wrl"),
    ],
)
def test_local_models_are_staged(tmp_path, ref, where):
    d = tmp_path / "proj" / "pcb"
    d.mkdir(parents=True)
    board = board_on_disk(d, with_model(Path(FIXTURE_BOARD).read_text(), ref))
    model = d.parent / where
    model.parent.mkdir(exist_ok=True)
    model.write_text("#VRML V2.0 utf8\n")
    (tmp_path / "copy").mkdir()

    copy = project_copy.ProjectCopy(board.path, file_state(board.path)["sha256"], tmp_path / "copy")

    assert (copy.root / where).read_bytes() == model.read_bytes()
    assert copy.not_copied == []


def test_a_model_that_cannot_be_staged_is_never_a_pass(tmp_path):
    d = tmp_path / "a" / "proj" / "pcb"
    d.mkdir(parents=True)
    (tmp_path / "a" / "r.wrl").write_text("#VRML V2.0 utf8\n")
    ref = board_on_disk(d, with_model(Path(FIXTURE_BOARD).read_text(), "${KIPRJMOD}/../../r.wrl"))

    r = check(ref, Engines(cli=cli_report(source=Path(ref.path).name)))

    assert r["verdict"] == "incomplete", r
    assert any("could not be copied" in x and "r.wrl" in x for x in r["reasons"]), r


def test_engine_temp_files_are_removed(project, monkeypatch):
    seen: list[Path] = []
    engines = Engines()

    def run(argv, timeout_s, cwd, env):
        scratch = Path(env["TMPDIR"])
        (scratch / "erc_left_behind.json").write_text("{}")
        seen.append(scratch)
        return engines(argv, timeout_s, cwd)

    monkeypatch.setattr(S, "default_runner", run)
    r = signoff_check(make_session(SyncFake(project[1])), kct=KCT, kicad_cli=CLI)

    assert r["verdict"] == "pass", r
    assert len(seen) == 2 and not any(path.exists() for path in seen)


@pytest.mark.parametrize("present", [True, False])
def test_installed_engines_see_the_same_models_and_leave_no_temp_files(
    tmp_path, monkeypatch, present
):
    d = tmp_path / "proj"
    (d / "models").mkdir(parents=True)
    if present:
        (d / "models" / "r.wrl").write_text("#VRML V2.0 utf8\n")
    text = with_model(Path(FIXTURE_BOARD).read_text(), "${KIPRJMOD}/models/r.wrl")
    ref = board_on_disk(d, text)
    (d / "demo.kicad_sch").write_text(
        '(kicad_sch (version 20250114) (generator "eeschema")'
        ' (uuid "00000000-0000-0000-0000-000000000001") (paper "A4") (lib_symbols))'
    )
    temp = tmp_path / "tmp"
    temp.mkdir()
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))

    def model_findings(findings):
        return sorted(f["message"] for f in findings if f["rule_id"] == "model_coverage")

    direct = default_runner([find_kct(), "check", ref.path, "--format", "json"], 300, str(d))
    expected = model_findings(json.loads(direct.stdout)["findings"])
    shutil.rmtree(temp)  # the direct run leaves its own ERC report
    temp.mkdir()

    r = signoff_check(make_session(SyncFake(ref)))

    assert model_findings(r["engines"]["kct"]["findings"]) == expected, r
    # KiCad itself keeps an (empty) runtime directory in the temp directory.
    assert [p for p in temp.rglob("*") if p.is_file()] == []
