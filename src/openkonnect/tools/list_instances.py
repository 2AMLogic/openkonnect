"""SES-02 ``list_instances``: every reachable KiCad instance on this machine.

An empty list is a valid answer, not an error. A socket that exists but does
not answer is listed with ``answered: false`` and an ``ipc_unreachable`` reason.
When the platform cannot list sockets (Windows) the result says so with
``listable: false`` instead of returning an empty list.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from .. import errors as E
from ..backend import BoardRef
from ..host_discovery import socket_pid
from ..session import Session, is_busy

T = TypeVar("T")

DESCRIPTION = (
    "List every KiCad instance whose IPC API socket can be found: endpoint, process id "
    "(when the socket name has one), whether it answered, its KiCad version and open board "
    "path, and why not if it did not answer. An empty list means no sockets were found. "
    "'listable: false' means this platform cannot list sockets. Sockets are probed one "
    "after another, each bounded by the call timeout, so the worst case is the number of "
    "sockets times that timeout."
)


@dataclass
class InstanceProbe:
    """What one socket said, read with a throwaway backend (SES-02, SES-03)."""

    endpoint: str
    answered: bool = False
    version: str | None = None
    token: str | None = None
    #: None when the board list could not be read; ``error`` then says why.
    boards: list[BoardRef] | None = None
    #: Why the instance did not answer, or why its board list could not be read.
    error: Exception | None = None
    timed_out: bool = False
    requests: int = 0
    busy_retries: int = 0


def probe_instance(session: Session, endpoint: str, *, busy_retries: int = 0) -> InstanceProbe:
    """Read one socket with a throwaway backend, bounded by ``timeout_s``.

    It does not touch the session's own connection, identity or selection.
    """
    cfg = session.config
    probe = InstanceProbe(endpoint)
    box: dict[str, Any] = {}

    def ask(op: Callable[[], T]) -> T:
        for attempt in range(busy_retries + 1):
            probe.requests += 1
            try:
                return op()
            except Exception as e:
                if attempt == busy_retries or not is_busy(e):
                    raise
                probe.busy_retries += 1
                session._sleep(cfg.busy_backoff_s)
        raise AssertionError("unreachable")  # pragma: no cover

    def work() -> None:
        backend = None
        try:
            ms = max(1, int(cfg.request_timeout_s * 1000))
            backend = session._backend_factory(endpoint, ms)
            ask(backend.ping)
            box["version"] = ask(backend.kicad_version)
            try:
                box["boards"] = ask(backend.open_boards)
            except Exception as e:  # the board list is best effort
                box["error"] = e
            box["token"] = backend.instance_token()
            box["answered"] = True
        except Exception as e:
            box["error"] = e
        finally:
            if backend is not None:
                with contextlib.suppress(Exception):
                    backend.close()

    t = threading.Thread(target=work, name="openkonnect-list-instances", daemon=True)
    t.start()
    t.join(cfg.timeout_s)
    if t.is_alive():
        probe.timed_out = True
        return probe
    for key, value in box.items():
        setattr(probe, key, value)
    return probe


def unanswered_reason(session: Session, probe: InstanceProbe) -> E.OpenKonnectError:
    """Why ``probe``'s socket did not answer."""
    if probe.timed_out:
        return E.ipc_unreachable(
            "The socket exists but did not answer in time.",
            socket=probe.endpoint,
            timeout_s=session.config.timeout_s,
        )
    err = probe.error
    return E.ipc_unreachable(
        socket=probe.endpoint,
        client_message=str(err) if err else "no answer",
        exception=type(err).__name__ if err else None,
    )


def _probe_one(session: Session, endpoint: str) -> dict[str, Any]:
    probe = probe_instance(session, endpoint)
    return {
        "endpoint": endpoint,
        "pid": socket_pid(endpoint),
        "answered": probe.answered,
        "kicad_version": probe.version if probe.answered else None,
        "board_path": probe.boards[0].path if probe.answered and probe.boards else None,
        "reason": None if probe.answered else unanswered_reason(session, probe).to_dict(),
    }


def list_instances(session: Session, socket: str | None = None) -> dict[str, Any]:
    """Returns a complete result envelope (not wrapped in ``run_tool``).

    ``run_tool`` bounds a whole call by ``timeout_s``; this tool bounds each
    socket by it instead, so it builds its own envelope.
    """
    started = time.monotonic()
    sockets = session._socket_finder(socket or session.config.socket)
    out: dict[str, Any] = {"ok": True}
    if sockets is None:
        out["listable"] = False
        out["instances"] = []
        out["listable_note"] = (
            "This platform cannot list KiCad API sockets. Pass an explicit socket, or use "
            "session_status, which tries the default."
        )
    else:
        out["listable"] = True
        out["instances"] = [_probe_one(session, s) for s in sockets]
    out["meta"] = {
        **session.config.as_meta(),
        "busy_retries": 0,
        "requests": len(out["instances"]),
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
    }
    return out
