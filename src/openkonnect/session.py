"""The shared session/connection layer: spec C-3, C-4 and SES-07.

One :class:`Session` per server holds at most one IPC connection to one KiCad
instance (KiCad answers requests on its UI thread and asks clients to keep a
single connection). It provides:

* :meth:`Session.probe`, which classifies the connection state as *data*:
  not running, API disabled, unreachable, or reachable (used by SES-01);
* :meth:`Session.require_reachable`, the SES-07 fail-fast check every other
  tool runs first;
* :meth:`Session.call`, which runs one backend operation with bounded
  ``kicad_busy`` retries and maps client exceptions onto C-3 codes;
* :meth:`Session.run_tool`, which runs a whole tool body on a worker thread
  under a hard wall-clock bound (C-4) and wraps the result in the common
  envelope (``ok``, ``error``, ``meta``);
* :meth:`Session.select`, which binds later calls to one instance (SES-03).

The SES-01 dirty-state tri-state and file fingerprints that the file-sync
tools (#4) share are in :mod:`openkonnect.board_state`, which takes a
:class:`Session` to reach the editor. This module does not import it.

The black-box host probes that :class:`Session` uses as its defaults (socket
discovery, the KiCad process check and the saved API preference) are in
:mod:`openkonnect.host_discovery`, which imports nothing from this module.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from . import errors as E
from .backend import IpcBackend, KipyBackend
from .errors import ErrorCode, OpenKonnectError
from .host_discovery import (
    api_enabled_in_config,
    choose_socket,
    default_socket,
    find_sockets,
    kicad_process_running,
    socket_pid,
)

T = TypeVar("T")

DEFAULT_TIMEOUT_S = 5.0
DEFAULT_REQUEST_TIMEOUT_S = 2.0
DEFAULT_BUSY_RETRIES = 3
DEFAULT_BUSY_BACKOFF_S = 0.25


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise ValueError(f"{name} must be a number, got {raw!r}") from e


@dataclass
class SessionConfig:
    """Connection settings. All of them are reported in every result's ``meta``."""

    #: Hard bound on one tool call, in seconds (C-4).
    timeout_s: float = DEFAULT_TIMEOUT_S
    #: Bound on a single IPC request, in seconds. Never above ``timeout_s``.
    request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S
    #: How many times a ``busy`` answer is retried before ``kicad_busy``.
    busy_retries: int = DEFAULT_BUSY_RETRIES
    #: Pause between busy retries, in seconds.
    busy_backoff_s: float = DEFAULT_BUSY_BACKOFF_S
    #: Explicit socket URL (``ipc:///tmp/kicad/api.sock``). None means discover.
    socket: str | None = None

    def __post_init__(self) -> None:
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if self.busy_retries < 0:
            raise ValueError("busy_retries must be >= 0")
        self.request_timeout_s = min(self.request_timeout_s, self.timeout_s)

    @classmethod
    def from_env(cls, **overrides: Any) -> SessionConfig:
        values: dict[str, Any] = {
            "timeout_s": _env_float("OPENKONNECT_TIMEOUT", DEFAULT_TIMEOUT_S),
            "request_timeout_s": _env_float(
                "OPENKONNECT_REQUEST_TIMEOUT", DEFAULT_REQUEST_TIMEOUT_S
            ),
            "busy_retries": int(_env_float("OPENKONNECT_BUSY_RETRIES", DEFAULT_BUSY_RETRIES)),
            "socket": os.environ.get("OPENKONNECT_SOCKET") or None,
        }
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    def as_meta(self) -> dict[str, Any]:
        return {
            "timeout_s": self.timeout_s,
            "request_timeout_s": self.request_timeout_s,
            "busy_retries_max": self.busy_retries,
        }


# -- probe result -------------------------------------------------------------


@dataclass
class Probe:
    """The connection state, as data (SES-01 never raises for these)."""

    kicad_running: bool | str  # True, False or "unknown"
    ipc_reachable: bool
    state: str  # "reachable" or an SES-07 connection code
    reason: OpenKonnectError | None = None
    socket: str | None = None
    sockets_found: int = 0
    api_enabled_in_config: bool | None = None


@dataclass
class Selection:
    """The instance the agent chose (SES-03). It outlives the connection."""

    socket: str
    token: str
    #: Set once a different instance has answered. Only a new selection clears it.
    lost: bool = False


@dataclass
class CallMeta:
    busy_retries: int = 0
    requests: int = 0
    started: float = field(default_factory=time.monotonic)


# -- the session ---------------------------------------------------------------


def is_busy(exc: BaseException | None) -> bool:
    """True for the KiCad answers that are retried and end in ``kicad_busy``."""
    from kipy.errors import ApiError
    from kipy.proto.common import ApiStatusCode

    return isinstance(exc, ApiError) and exc.code in (
        ApiStatusCode.AS_BUSY,
        ApiStatusCode.AS_NOT_READY,
    )


def _is_timeout(exc: BaseException) -> bool:
    ctx = exc.__context__ or exc.__cause__
    if ctx is not None and type(ctx).__name__ == "Timeout":
        return True
    return "timed out" in str(exc).lower()


class Session:
    """Holds the single IPC connection and enforces C-3/C-4/SES-07."""

    def __init__(
        self,
        config: SessionConfig | None = None,
        *,
        backend_factory: Callable[[str, int], IpcBackend] | None = None,
        socket_finder: Callable[[str | None], list[str] | None] = find_sockets,
        process_probe: Callable[[], bool | None] = kicad_process_running,
        config_probe: Callable[[], bool | None] = api_enabled_in_config,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or SessionConfig()
        self._backend_factory = backend_factory or (
            lambda sock, ms: KipyBackend(sock, timeout_ms=ms)
        )
        self._socket_finder = socket_finder
        self._process_probe = process_probe
        self._config_probe = config_probe
        self._sleep = sleep
        self._backend: IpcBackend | None = None
        self._identity: tuple[str, str | None] | None = None
        self._selection: Selection | None = None
        self._lock = threading.Lock()
        self._local = threading.local()

    # -- per-call bookkeeping ------------------------------------------------

    @property
    def meta(self) -> CallMeta:
        m = getattr(self._local, "meta", None)
        if m is None:
            m = self._local.meta = CallMeta()
        return m

    def _remaining(self) -> float:
        return self.config.timeout_s - (time.monotonic() - self.meta.started)

    # -- connection ----------------------------------------------------------

    def _connect(self, socket: str) -> IpcBackend:
        if self._backend is not None and self._backend.socket == socket:
            return self._backend
        self.reset()
        ms = max(1, int(self.config.request_timeout_s * 1000))
        self._backend = self._backend_factory(socket, ms)
        return self._backend

    def reset(self) -> None:
        """Drop the connection; the next call reconnects."""
        backend, self._backend = self._backend, None
        if backend is not None:
            with contextlib.suppress(Exception):
                backend.close()

    @property
    def identity(self) -> dict[str, Any] | None:
        if self._identity is None:
            return None
        socket, token = self._identity
        return {"socket": socket, "pid": socket_pid(socket), "token": token}

    def select(self, socket: str, token: str) -> None:
        """Bind every later call to the instance at ``socket`` holding ``token``.

        Waits for a running call to finish, for at most ``timeout_s``; if it
        does not, raises ``timeout`` and leaves the earlier selection in place.
        """
        if not self._lock.acquire(timeout=self.config.timeout_s):
            raise E.timeout(
                self.config.timeout_s, reason="a previous request to KiCad is still pending"
            )
        try:
            self.reset()
            self._selection = Selection(socket, token)
            self._identity = (socket, token)
        finally:
            self._lock.release()

    def _selection_lost(self, **details: Any) -> OpenKonnectError:
        """Mark the selection lost and return the error every later call gets."""
        assert self._selection is not None
        self._selection.lost = True
        self.reset()
        return E.selected_instance_changed(
            selected={"socket": self._selection.socket, "token": self._selection.token},
            **details,
        )

    def _check_identity(self, backend: IpcBackend) -> None:
        current = (backend.socket, backend.instance_token())
        if self._selection is not None:
            if current != (self._selection.socket, self._selection.token):
                raise self._selection_lost(current={"socket": current[0], "token": current[1]})
            return
        previous = self._identity
        self._identity = current
        if previous is None:
            return
        if previous[0] != current[0] or (previous[1] and current[1] and previous[1] != current[1]):
            raise E.instance_changed(
                previous={"socket": previous[0], "token": previous[1]},
                current={"socket": current[0], "token": current[1]},
            )

    # -- one operation, bounded retries ----------------------------------------

    def call(self, op: Callable[[IpcBackend], T], *, backend: IpcBackend | None = None) -> T:
        """Run ``op`` on the backend, retrying ``busy`` a bounded number of times."""
        from kipy.errors import ApiError
        from kipy.errors import ConnectionError as KipyConnectionError
        from kipy.proto.common import ApiStatusCode

        backend = backend or self._backend
        if backend is None:
            raise E.ipc_unreachable("Not connected to KiCad. Call session_status first.")
        attempts = 0
        while True:
            attempts += 1
            self.meta.requests += 1
            try:
                return op(backend)
            except ApiError as e:
                if is_busy(e):
                    pause = self.config.busy_backoff_s
                    if attempts > self.config.busy_retries or self._remaining() <= pause:
                        raise E.kicad_busy(
                            attempts, retries=self.meta.busy_retries, kicad_message=str(e)
                        ) from None
                    self.meta.busy_retries += 1
                    self._sleep(pause)
                    continue
                if e.code == ApiStatusCode.AS_TOKEN_MISMATCH:
                    if self._selection is not None:
                        raise self._selection_lost(kicad_message=str(e)) from None
                    old = self._identity
                    self._identity = None
                    self.reset()
                    raise E.instance_changed(
                        previous={"socket": old[0], "token": old[1]} if old else None,
                        kicad_message=str(e),
                    ) from None
                if e.code == ApiStatusCode.AS_TIMEOUT:
                    raise E.timeout(self.config.request_timeout_s, kicad_message=str(e)) from None
                if e.code == ApiStatusCode.AS_UNIMPLEMENTED:
                    raise OpenKonnectError(
                        ErrorCode.UNSUPPORTED_ON_THIS_KICAD,
                        "This KiCad does not implement the API request needed here.",
                        details={"kicad_message": str(e)},
                    ) from None
                raise OpenKonnectError(
                    ErrorCode.INTERNAL,
                    "KiCad rejected the request. See details.kicad_message.",
                    details={"kicad_status": int(e.code), "kicad_message": str(e)},
                ) from None
            except KipyConnectionError as e:
                self.reset()
                if _is_timeout(e):
                    raise E.timeout(
                        self.config.request_timeout_s, socket=backend.socket, client_message=str(e)
                    ) from None
                raise E.ipc_unreachable(socket=backend.socket, client_message=str(e)) from None

    # -- classification ----------------------------------------------------------

    def _host_hints(
        self, sockets: list[str] | None, include_config: bool
    ) -> tuple[bool | str, bool | None]:
        running = self._process_probe()
        need_config = include_config or (not sockets and running is True)
        cfg = self._config_probe() if need_config else None
        return "unknown" if running is None else running, cfg

    @staticmethod
    def _no_socket_reason(running: bool | str, cfg: bool | None) -> OpenKonnectError:
        if running is False:
            return E.kicad_not_running(process_found=False, socket_found=False)
        if running is True:
            if cfg is True:
                return E.ipc_unreachable(
                    "KiCad is running and its API preference is saved as on, but no "
                    "API socket exists. Restart KiCad so the setting takes effect.",
                    process_found=True,
                    socket_found=False,
                    api_enabled_in_config=True,
                )
            return E.ipc_disabled(process_found=True, socket_found=False, api_enabled_in_config=cfg)
        return E.ipc_unreachable(
            "No KiCad API socket was found, and openkonnect could not tell whether "
            "KiCad is not running or is running with its API disabled. Start KiCad "
            f"and turn on '{E.IPC_PREFERENCE}'.",
            process_found="unknown",
            socket_found=False,
            ambiguous_between=["kicad_not_running", "ipc_disabled"],
        )

    def no_socket_error(self) -> OpenKonnectError:
        """The SES-07 code for a host on which no API socket was found."""
        return self._no_socket_reason(*self._host_hints([], False))

    def probe(self, *, include_config: bool = True) -> Probe:
        """Classify the connection. Not-running / disabled / unreachable are data.

        With include_config=False, read the saved preference only to classify a failure.
        Raises only ``kicad_busy``, ``timeout`` and ``instance_changed``.

        With a selection (SES-03), only the selected socket is tried.
        """
        selection = self._selection
        if selection is not None and selection.lost:
            raise self._selection_lost()
        sockets = self._socket_finder(self.config.socket)

        def down(reason: OpenKonnectError, socket: str | None = None) -> Probe:
            self.reset()
            return Probe(
                kicad_running=running,
                ipc_reachable=False,
                state=reason.code.value,
                reason=reason,
                socket=socket,
                sockets_found=len(sockets or []),
                api_enabled_in_config=cfg,
            )

        if sockets is not None and not sockets:
            running, cfg = self._host_hints(sockets, include_config)
            return down(self._no_socket_reason(running, cfg))

        if selection is None:
            socket = choose_socket(sockets) if sockets else (self.config.socket or default_socket())
        else:
            socket = selection.socket
            if sockets is not None and socket not in sockets:
                running, cfg = self._host_hints(sockets, include_config)
                return down(
                    E.ipc_unreachable(
                        "The selected KiCad instance's API socket is gone, so nothing was "
                        "done. Call select_instance to choose another instance.",
                        socket=socket,
                        selected=True,
                    ),
                    socket,
                )
        backend = self._connect(socket)
        try:
            self.call(lambda b: b.ping(), backend=backend)
        except OpenKonnectError as err:
            if err.code is not ErrorCode.IPC_UNREACHABLE:
                raise
            running, cfg = self._host_hints(sockets, include_config)
            if running is False:
                return down(E.kicad_not_running(process_found=False, stale_socket=socket), socket)
            if sockets is None and running is True and cfg is False:
                return down(E.ipc_disabled(process_found=True, api_enabled_in_config=False))
            err.details.setdefault("process_found", running)
            return down(err, socket)

        self._check_identity(backend)
        return Probe(
            kicad_running=True,
            ipc_reachable=True,
            state="reachable",
            socket=socket,
            sockets_found=len(sockets) if sockets is not None else 1,
            api_enabled_in_config=self._config_probe() if include_config else None,
        )

    def require_reachable(self) -> Probe:
        """SES-07: fail fast with a connection code unless KiCad answers."""
        p = self.probe(include_config=False)
        if not p.ipc_reachable:
            assert p.reason is not None
            raise p.reason
        return p

    # -- tool envelope, hard time bound ------------------------------------------

    def run_tool(self, body: Callable[[Session], dict[str, Any]]) -> dict[str, Any]:
        """Run a tool body under the C-4 bound and wrap it in the result envelope."""
        started = time.monotonic()
        box: dict[str, Any] = {}

        def worker() -> None:
            self._local.meta = CallMeta(started=started)
            got = self._lock.acquire(timeout=max(0.0, self.config.timeout_s))
            if not got:
                box["error"] = E.timeout(
                    self.config.timeout_s, reason="a previous request to KiCad is still pending"
                )
                box["meta"] = self.meta
                return
            try:
                box["data"] = body(self)
            except OpenKonnectError as err:
                box["error"] = err
            except Exception as exc:  # never leak a raw exception to the client
                box["error"] = OpenKonnectError(
                    ErrorCode.INTERNAL,
                    "openkonnect hit an unexpected error. Retry; if it persists, report it "
                    "with these details.",
                    details={"exception": type(exc).__name__, "exception_message": str(exc)},
                )
            finally:
                box["meta"] = self.meta
                self._lock.release()

        t = threading.Thread(target=worker, name="openkonnect-call", daemon=True)
        t.start()
        t.join(self.config.timeout_s)
        if t.is_alive():
            # The worker is stuck in a request. Abandon it and its connection.
            self._backend = None
            box = {"error": E.timeout(self.config.timeout_s, reason="tool call exceeded bound")}

        meta: CallMeta | None = box.get("meta")
        envelope_meta = {
            **self.config.as_meta(),
            "busy_retries": meta.busy_retries if meta else 0,
            "requests": meta.requests if meta else 0,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        if "error" in box:
            return {"ok": False, "error": box["error"].to_dict(), "meta": envelope_meta}
        return {"ok": True, **box["data"], "meta": envelope_meta}
