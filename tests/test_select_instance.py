"""SES-03 ``select_instance`` against fake backends."""

from __future__ import annotations

import time

import anyio
import pytest
from kipy.errors import ApiError
from kipy.proto.common import ApiStatusCode
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.backend import BoardRef
from openkonnect.server import build_server
from openkonnect.tools.board_summary import board_summary
from openkonnect.tools.run_kct_handoff import run_kct_handoff
from openkonnect.tools.select_instance import select_instance
from openkonnect.tools.session_status import session_status

from .conftest import (
    CANNED_BOARD,
    FakeBackend,
    board_ref,
    busy,
    make_session,
    refused,
    token_mismatch,
)

A = "ipc:///tmp/kicad/api.sock"
B = "ipc:///tmp/kicad/api-4242.sock"
REF_A = board_ref("/proj/a", "alpha")
REF_B = board_ref("/proj/b", "beta")


class Host:
    """Fake instances by socket. Every connection to a socket shares its fake."""

    def __init__(self, **backends: FakeBackend) -> None:
        self.backends = {be.socket: be for be in backends.values()}
        self.sockets = list(self.backends)
        #: (socket, operation) for every board read, across all instances.
        self.reads: list[str] = []

    def session(self, **config):
        config.setdefault("running", True)
        return make_session(
            lambda sock, ms: self.backends[sock], sockets=lambda: list(self.sockets), **config
        )


def _fake(socket: str, ref: BoardRef, footprints: int, token: str, **script) -> FakeBackend:
    script.setdefault("open_boards", [[ref]])
    script.setdefault("board_data", [{**CANNED_BOARD, "footprints": footprints}])
    return FakeBackend(socket, token, **script)


def two(**b_script) -> Host:
    return Host(a=_fake(A, REF_A, 1, "tok-a"), b=_fake(B, REF_B, 2, "tok-b", **b_script))


def summary(session):
    return session.run_tool(board_summary)


def footprints(session) -> int:
    r = summary(session)
    assert r["ok"] is True, r
    return r["counts"]["footprints"]


def code(result) -> str:
    assert result["ok"] is False, result
    return result["error"]["code"]


@pytest.mark.parametrize(
    "args", [{"endpoint": B}, {"board_path": REF_B.path}], ids=["endpoint", "board_path"]
)
def test_selection_makes_board_summary_read_the_chosen_instance(args):
    s = two().session()
    assert footprints(s) == 1  # the default socket, before any selection
    r = select_instance(s, **args)
    assert r["ok"] is True, r
    assert footprints(s) == 2


def test_successful_selection_returns_identity_version_and_documents():
    r = select_instance(two().session(), endpoint=B)
    assert r["instance"] == {"socket": B, "pid": 4242, "token": "tok-b"}
    assert r["kicad_version"] == "10.0.7"
    assert r["project_dir"] == "/proj/b"
    assert [d["kind"] for d in r["documents"]] == ["board", "schematic"]
    assert r["documents"][0]["path"] == REF_B.path
    assert r["unchecked_instances"] == []
    assert r["meta"]["requests"] == 3


def test_same_board_in_two_instances_is_ambiguous():
    s = two(open_boards=[[REF_A]]).session()
    r = select_instance(s, board_path=REF_A.path)
    assert code(r) == "ambiguous_reference"
    assert r["error"]["details"]["endpoints"] == [A, B]


@pytest.mark.parametrize(
    "args",
    [{"endpoint": "ipc:///tmp/kicad/api-1.sock"}, {"board_path": "/proj/none.kicad_pcb"}],
    ids=["endpoint", "board_path"],
)
def test_unknown_target_is_not_found(args):
    assert code(select_instance(two().session(), **args)) == "not_found"


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"endpoint": "", "board_path": ""},
        {"endpoint": A, "board_path": REF_A.path},
        {"board_path": "alpha.kicad_pcb"},
    ],
    ids=["neither", "both-empty", "both", "relative"],
)
def test_bad_arguments_are_invalid(args):
    assert code(select_instance(two().session(), **args)) == "invalid_argument"


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"endpoint": "ipc:///tmp/kicad/api-1.sock"},
        {"board_path": "/proj/none.kicad_pcb"},
    ],
    ids=["invalid", "endpoint", "board_path"],
)
def test_failed_selection_keeps_the_earlier_one(args):
    s = two().session()
    assert select_instance(s, endpoint=B)["ok"] is True
    assert select_instance(s, **args)["ok"] is False
    assert footprints(s) == 2


def test_changed_token_fails_every_call_until_reselected():
    host = two()
    s = host.session()
    assert select_instance(s, endpoint=B)["ok"] is True
    assert footprints(s) == 2
    host.backends[B].token = "tok-new"
    host.backends[B].calls.clear()
    host.backends[A].calls.clear()
    for _ in range(2):  # the second call must not adopt the new instance
        r = summary(s)
        assert code(r) == "instance_changed"
        assert r["error"]["retryable"] is False
        assert "select_instance" in r["error"]["message"]
        assert "session_status" not in r["error"]["message"]
    assert code(s.run_tool(session_status)) == "instance_changed"
    assert "board_data" not in host.backends[B].calls
    assert host.backends[A].calls == []


def test_token_mismatch_fails_every_call_until_reselected():
    # The token the fake reports does not change: only the latch can fail call two.
    host = two()
    s = host.session()
    assert select_instance(s, endpoint=B)["ok"] is True
    assert footprints(s) == 2
    host.backends[B].script["ping"] = [token_mismatch(), None]
    for _ in range(2):
        r = summary(s)
        assert code(r) == "instance_changed"
        assert "select_instance" in r["error"]["message"]


def test_token_mismatch_in_the_middle_of_a_tool_is_latched():
    host = two()
    s = host.session()
    assert select_instance(s, endpoint=B)["ok"] is True
    host.backends[B].script["board_data"] = [token_mismatch(), CANNED_BOARD]
    assert code(summary(s)) == "instance_changed"
    assert code(summary(s)) == "instance_changed"


def test_reselecting_clears_instance_changed():
    host = two()
    s = host.session()
    assert select_instance(s, endpoint=B)["ok"] is True
    host.backends[B].token = "tok-new"
    assert code(summary(s)) == "instance_changed"
    r = select_instance(s, endpoint=B)
    assert r["instance"]["token"] == "tok-new"
    assert footprints(s) == 2


def test_selection_replaces_the_identity_seen_before_it():
    s = two().session()
    assert footprints(s) == 1
    assert select_instance(s, endpoint=B)["ok"] is True
    assert footprints(s) == 2  # no instance_changed for a deliberate switch


def test_missing_selected_socket_does_not_fall_back():
    host = two()
    s = host.session()
    assert select_instance(s, endpoint=B)["ok"] is True
    host.sockets.remove(B)
    host.backends[A].calls.clear()
    r = summary(s)
    assert code(r) == "ipc_unreachable"
    assert r["error"]["details"]["socket"] == B
    assert "select_instance" in r["error"]["message"]
    status = s.run_tool(session_status)
    assert status["ipc_reachable"] is False
    assert host.backends[A].calls == []


def test_unanswering_selected_socket_does_not_fall_back():
    host = two()
    s = host.session()
    assert select_instance(s, endpoint=B)["ok"] is True
    host.backends[B].script["ping"] = [refused()]
    host.backends[A].calls.clear()
    assert code(summary(s)) == "ipc_unreachable"
    assert host.backends[A].calls == []


def test_selection_survives_a_hard_timeout():
    host = two()
    s = host.session(timeout_s=0.2)
    assert select_instance(s, endpoint=B)["ok"] is True
    host.backends[B].script["board_data"] = [
        lambda ref: time.sleep(0.4),
        {**CANNED_BOARD, "footprints": 2},
    ]
    assert code(summary(s)) == "timeout"
    time.sleep(0.4)  # let the abandoned worker release the session
    assert footprints(s) == 2


@pytest.mark.parametrize(
    ("b_script", "reason"),
    [
        (dict(ping=refused()), "ipc_unreachable"),
        (dict(open_boards=[busy()]), "kicad_busy"),
        (dict(open_boards=[ApiError("x", code=ApiStatusCode.AS_NOT_READY)]), "kicad_busy"),
    ],
    ids=["no-answer", "busy", "not-ready"],
)
def test_path_selection_names_instances_it_could_not_check(b_script, reason):
    s = two(**b_script).session()
    ok = select_instance(s, board_path=REF_A.path)
    assert ok["ok"] is True, ok
    (unchecked,) = ok["unchecked_instances"]
    assert unchecked["endpoint"] == B
    assert unchecked["reason"]["code"] == reason
    missing = select_instance(s, board_path=REF_B.path)
    assert code(missing) == "not_found"
    (unchecked,) = missing["error"]["details"]["unchecked_instances"]
    assert unchecked["endpoint"] == B


def test_busy_board_list_is_retried():
    s = two(open_boards=[busy(), busy(), [REF_B]]).session()
    r = select_instance(s, board_path=REF_B.path)
    assert r["ok"] is True, r
    assert r["meta"]["busy_retries"] == 2


def test_endpoint_selection_needs_the_board_list():
    s = two(open_boards=[busy()]).session()
    assert code(select_instance(s, endpoint=B)) == "kicad_busy"
    assert footprints(s) == 1  # nothing was selected


def test_board_path_matches_through_a_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "demo.kicad_pcb").write_text("(kicad_pcb)")
    (tmp_path / "link").symlink_to(real)
    s = two(open_boards=[[board_ref(str(real), "demo")]]).session()
    r = select_instance(s, board_path=str(tmp_path / "link" / "demo.kicad_pcb"))
    assert r["instance"]["socket"] == B


def test_no_sockets_is_a_connection_code():
    s = make_session(sockets=[], running=False)
    assert code(select_instance(s, endpoint=A)) == "kicad_not_running"


@pytest.mark.parametrize(
    ("running", "ping", "expected"),
    [
        (True, refused(), "ipc_unreachable"),
        (False, refused(), "kicad_not_running"),
        (True, busy(), "kicad_busy"),
    ],
)
def test_nothing_answering_is_a_connection_code(running, ping, expected):
    s = make_session(FakeBackend(ping=ping), sockets=[A], running=running, busy_retries=1)
    assert code(select_instance(s, board_path=REF_A.path)) == expected


def test_instance_without_a_token_is_not_selected():
    s = make_session(FakeBackend(token=None), sockets=[A])
    assert code(select_instance(s, endpoint=A)) == "internal_error"


def test_unlistable_platform_selects_an_explicit_endpoint():
    host = two()
    s = make_session(lambda sock, ms: host.backends[sock], sockets=None)
    assert select_instance(s, endpoint=B)["ok"] is True
    assert footprints(s) == 2


def test_hanging_probe_is_bounded_per_socket():
    host = two(ping=lambda: time.sleep(5))
    s = host.session(timeout_s=0.2)
    start = time.monotonic()
    r = select_instance(s, board_path=REF_A.path)
    assert time.monotonic() - start < 1.5
    assert r["ok"] is True, r
    assert r["unchecked_instances"][0]["endpoint"] == B


@pytest.mark.parametrize("switch_after_save", [True, False], ids=["switched", "same"])
def test_handoff_does_not_reload_an_instance_selected_while_kct_ran(tmp_path, switch_after_save):
    from .file_sync_fakes import SyncFake, board_on_disk

    ref = board_on_disk(tmp_path)
    first = SyncFake(ref)
    second = SyncFake(ref)
    second.socket, second.token = B, "tok-b"
    s = Host(a=first, b=second).session()
    assert select_instance(s, endpoint=A)["ok"] is True

    class Result:
        returncode, stdout, stderr, timed_out = 0, "", "", False

    def runner(argv, timeout_s, cwd):
        assert select_instance(s, endpoint=B if switch_after_save else A)["ok"] is True
        with open(ref.path, "a") as f:
            f.write("\n")
        return Result()

    r = run_kct_handoff(
        s,
        ["route", "{board}", "-o", "{board}", "--timeout", "0"],
        allow_save=True,
        runner=runner,
        kct="/bin/kct",
    )
    assert "revert_board" not in second.calls
    if switch_after_save:
        assert code(r) == "instance_changed"
        assert r["failed_step"] == "sync_from_disk"
        assert "revert_board" not in first.calls
    else:
        assert r["ok"] is True, r
        assert "revert_board" in first.calls


def test_registered_as_server_tool():
    async def go():
        server = build_server(two().session())
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            selected = await client.call_tool("select_instance", {"endpoint": B})
            return selected, await client.call_tool("board_summary", {})

    selected, after = anyio.run(go)
    assert selected.isError is False
    assert selected.structuredContent["instance"]["socket"] == B
    assert after.structuredContent["counts"]["footprints"] == 2
