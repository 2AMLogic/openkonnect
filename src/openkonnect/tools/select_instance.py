"""SES-03 ``select_instance``: choose which KiCad instance later calls talk to.

The candidates are the sockets discovery finds, which is one socket when
``OPENKONNECT_SOCKET`` or ``KICAD_API_SOCKET`` names one. Each is read with the
throwaway probe ``list_instances`` uses, so a failed selection changes nothing.
The selection itself is kept by :meth:`openkonnect.session.Session.select`.

A board-path selection with one readable match goes ahead even when another
instance could not be checked; that instance is named in
``unchecked_instances``. A crashed KiCad can leave a socket that never answers,
and refusing would then block every path selection.
"""

from __future__ import annotations

import os
import time
from typing import Any

from .. import errors as E
from ..errors import ErrorCode, OpenKonnectError
from ..host_discovery import default_socket, socket_pid
from ..session import Session, is_busy
from .common import DIRTY_UNKNOWN_NOTE, board_document, check_str, inferred_schematic
from .list_instances import InstanceProbe, probe_instance, unanswered_reason

DESCRIPTION = (
    "Choose which KiCad instance later calls talk to, when more than one is running. Pass "
    "exactly one of endpoint (as list_instances reports it) or board_path (the absolute "
    "path of a board that instance has open; a never-saved board has none, so use "
    "endpoint). Returns the instance, its KiCad version and open documents. Afterwards no "
    "other instance is ever used: if the selected one restarts or is replaced, every call "
    "fails with instance_changed until you select again. A failed selection keeps the "
    "earlier one. With board_path, an instance that could not be checked is named in "
    "unchecked_instances and a single readable match is still selected. Sockets are probed "
    "one after another, each bounded by the call timeout, then up to one more timeout is "
    "spent waiting for a running call: the worst case is (number of sockets + 1) times the "
    "call timeout for board_path, and twice the call timeout for endpoint."
)


def _reason(session: Session, probe: InstanceProbe) -> OpenKonnectError:
    """Why ``probe`` gave no board list, as a C-3 error."""
    if is_busy(probe.error):
        return E.kicad_busy(
            probe.busy_retries + 1, socket=probe.endpoint, kicad_message=str(probe.error)
        )
    return unanswered_reason(session, probe)


def _unchecked(session: Session, probes: list[InstanceProbe]) -> list[dict[str, Any]]:
    return [
        {"endpoint": p.endpoint, "reason": _reason(session, p).to_dict()}
        for p in probes
        if p.boards is None
    ]


def _same_board(path: str | None, wanted: str) -> bool:
    if path is None or not os.path.isabs(path):
        return False
    if os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(wanted)):
        return True
    try:
        return os.path.samefile(path, wanted)
    except OSError:
        return False


def _nobody_answered(session: Session, probes: list[InstanceProbe]) -> OpenKonnectError:
    """SES-07: a connection code when no candidate answered at all."""
    unchecked = _unchecked(session, probes)
    if session._process_probe() is False:
        return E.kicad_not_running(process_found=False, unchecked_instances=unchecked)
    if all(is_busy(p.error) for p in probes):
        return E.kicad_busy(max(p.busy_retries for p in probes) + 1, unchecked_instances=unchecked)
    return E.ipc_unreachable(
        "No KiCad instance answered, so nothing was selected. Check that KiCad is "
        "responsive, then call this tool again.",
        unchecked_instances=unchecked,
    )


def _match_board(
    session: Session, probes: list[InstanceProbe], board_path: str, listable: bool
) -> InstanceProbe:
    matches = [p for p in probes if any(_same_board(b.path, board_path) for b in p.boards or [])]
    if len(matches) == 1:
        return matches[0]
    unchecked = _unchecked(session, probes)
    if matches:
        raise E.ambiguous_reference(
            "More than one KiCad instance has that board open. Select one by endpoint.",
            board_path=board_path,
            endpoints=[p.endpoint for p in matches],
            unchecked_instances=unchecked,
        )
    message = "No KiCad instance has that board open. See list_instances."
    if unchecked:
        message += (
            " Some instances could not be checked (details.unchecked_instances); retry, or "
            "select by endpoint."
        )
    raise E.not_found(
        message,
        board_path=board_path,
        open_boards=[
            {"endpoint": p.endpoint, "board_path": b.path} for p in probes for b in p.boards or []
        ],
        unchecked_instances=unchecked,
        listable=listable,
    )


def _select(
    session: Session, endpoint: Any, board_path: Any, probes: list[InstanceProbe]
) -> dict[str, Any]:
    endpoint = check_str("endpoint", endpoint)
    board_path = check_str("board_path", board_path)
    if (endpoint is None) == (board_path is None):
        raise E.invalid_argument(
            "Pass exactly one of endpoint or board_path.",
            endpoint=endpoint,
            board_path=board_path,
        )
    if board_path is not None and not os.path.isabs(board_path):
        raise E.invalid_argument("board_path must be an absolute path.", board_path=board_path)

    sockets = session._socket_finder(session.config.socket)
    listable = sockets is not None
    if sockets is None:  # this platform cannot list sockets
        sockets = [endpoint or default_socket()]
    elif not sockets:
        raise session.no_socket_error()
    if endpoint is not None:
        if endpoint not in sockets:
            raise E.not_found(
                "No KiCad instance has that endpoint. See list_instances. When "
                "OPENKONNECT_SOCKET or KICAD_API_SOCKET is set, only that socket is seen.",
                endpoint=endpoint,
                endpoints=sockets,
            )
        sockets = [endpoint]

    for socket in sockets:
        probes.append(probe_instance(session, socket, busy_retries=session.config.busy_retries))
    if not any(p.answered for p in probes):
        raise _nobody_answered(session, probes)

    if endpoint is not None:
        (chosen,) = probes
        if chosen.boards is None:
            raise _reason(session, chosen)
    else:
        assert board_path is not None
        chosen = _match_board(session, probes, board_path, listable)
    boards = chosen.boards or []
    if not chosen.token:
        raise OpenKonnectError(
            ErrorCode.INTERNAL,
            "KiCad's instance token could not be read, so a restart could not be detected "
            "and nothing was selected.",
            details={"socket": chosen.endpoint},
        )

    session.select(chosen.endpoint, chosen.token)

    documents = [board_document(ref) for ref in boards]
    schematic = inferred_schematic(boards[0]) if boards else None
    if schematic is not None:
        documents.append(schematic)
    out: dict[str, Any] = {
        "selected_by": "endpoint" if endpoint is not None else "board_path",
        "instance": {
            "socket": chosen.endpoint,
            "pid": socket_pid(chosen.endpoint),
            "token": chosen.token,
        },
        "kicad_version": chosen.version,
        "project_dir": boards[0].project_dir if boards else None,
        "documents": documents,
        "unchecked_instances": _unchecked(session, probes),
    }
    if boards:
        out["dirty_note"] = DIRTY_UNKNOWN_NOTE
    return out


def select_instance(
    session: Session, endpoint: str | None = None, board_path: str | None = None
) -> dict[str, Any]:
    """Returns a complete result envelope (not wrapped in ``run_tool``).

    ``run_tool`` bounds a whole call by ``timeout_s``; this tool bounds each
    socket by it instead, so it builds its own envelope.
    """
    started = time.monotonic()
    probes: list[InstanceProbe] = []
    try:
        out: dict[str, Any] = {"ok": True, **_select(session, endpoint, board_path, probes)}
    except OpenKonnectError as err:
        out = {"ok": False, "error": err.to_dict()}
    except Exception as exc:  # never leak a raw exception to the client
        err = OpenKonnectError(
            ErrorCode.INTERNAL,
            "openkonnect hit an unexpected error. Retry; if it persists, report it with "
            "these details.",
            details={"exception": type(exc).__name__, "exception_message": str(exc)},
        )
        out = {"ok": False, "error": err.to_dict()}
    out["meta"] = {
        **session.config.as_meta(),
        "busy_retries": sum(p.busy_retries for p in probes),
        "requests": sum(p.requests for p in probes),
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
    }
    return out
