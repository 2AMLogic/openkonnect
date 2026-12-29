"""REV-02 ``signoff_check`` against a fake PCB editor.

A stub runner plays both engines for the verdict rules and their failures. Some
tests run the installed ``kct check`` with ``kicad-cli`` stubbed, and one runs
both real engines when ``kicad-cli`` is installed (it is not in CI).
"""

from __future__ import annotations

import json
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.board_state import file_state
from openkonnect.kct import CommandResult, default_runner
from openkonnect.server import build_server
from openkonnect.tools import signoff_check as S
from openkonnect.tools.signoff_check import signoff_check

from .conftest import ZONES_BOARD, make_session
from .file_sync_fakes import (
    CODES,
    EDITED_TEXT,
    FILE_TEXT,
    SyncFake,
    board_on_disk,
    connection_cases,
    sha,
)

KCT = "/opt/bin/kct"
CLI = "/opt/bin/kicad-cli"
META = ("drc", "erc", "lvs", "manifest")


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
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
        "meta_checks": {**meta, "schematic": {"path": "demo.kicad_sch", "source": "sibling"}},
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
            out = plan if isinstance(plan, str) else json.dumps(kct_report(argv[2], **plan))
            return CommandResult(0, out, "")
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

    assert engines.argv["kct"] == [KCT, "check", ref.path, "--format", "json", "--mfr=pcbway"]
    cli = engines.argv["cli"]
    assert cli[:4] == [CLI, "pcb", "drc", "--refill-zones"] and cli[-1] == ref.path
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


# -- the .kicad_prl the engines write ----------------------------------------------


def writes_prl(d: Path, result):
    def run(argv):
        (d / "demo.kicad_prl").write_text("rewritten by the engine")
        return result

    return run


@pytest.mark.parametrize("result", [cli_report(), _CRASH, TIMED_OUT], ids=["ok", "crash", "slow"])
def test_an_existing_prl_is_put_back(project, result):
    d, ref = project
    (d / "demo.kicad_prl").write_text("the user's settings")
    before = file_state(str(d / "demo.kicad_prl"))
    r = check(ref, Engines(cli=writes_prl(d, result)))

    assert file_state(str(d / "demo.kicad_prl")) == before
    assert r["local_settings"]["restored"] == [str(d / "demo.kicad_prl")]


def test_a_new_prl_is_removed(project):
    d, ref = project
    r = check(ref, Engines(cli=writes_prl(d, cli_report())))
    assert not (d / "demo.kicad_prl").exists()
    assert r["local_settings"] == {
        "restored": [],
        "removed": [str(d / "demo.kicad_prl")],
        "not_restored": [],
    }


def test_a_prl_of_no_project_is_left_alone(project):
    d, ref = project

    def run(argv):
        (d / "other.kicad_prl").write_text("someone else's")
        return cli_report()

    check(ref, Engines(cli=run))
    assert (d / "other.kicad_prl").exists()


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
