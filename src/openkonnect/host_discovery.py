"""Black-box discovery of KiCad on this machine: sockets, processes, config.

The host probes that :mod:`openkonnect.session` injects as its defaults and
that SES-02 ``list_instances`` shares:

* :func:`find_sockets`, the candidate API socket URLs (an explicit one,
  ``KICAD_API_SOCKET``, or the ``api*.sock`` files KiCad 10 leaves in its temp
  directory), or None where the platform cannot list them;
* :func:`default_socket` and :func:`choose_socket`, the default endpoint and
  the rule that prefers it over ``api-<pid>.sock``;
* :func:`socket_pid`, the process ID encoded in a socket URL, when it has one;
* :func:`kicad_process_running`, whether a KiCad GUI process is running;
* :func:`api_enabled_in_config`, the saved "Enable KiCad API" preference.

Everything here is stdlib-only and opens no IPC connection. This module imports
nothing from the connection layer or ``kipy``, so session discovery can use it
without a ``Session``. The observed facts behind the probes are recorded in
``docs/ipc-client.md``.
"""

from __future__ import annotations

import glob
import json
import os
import platform
import re
import shutil
import subprocess

#: Executable names of KiCad GUI processes that can host the API server.
KICAD_PROCESS_NAMES = ("kicad", "pcbnew", "eeschema")


def find_sockets(explicit: str | None = None) -> list[str] | None:
    """Candidate KiCad API socket URLs, or None when they cannot be listed.

    KiCad 10 listens on ``api.sock`` in its temp directory, and appends the
    process ID (``api-<pid>.sock``) when that name is taken. On Windows the
    socket cannot be checked for on the filesystem, so None is returned and
    the caller has to try the default.
    """
    if explicit:
        return [explicit]
    env = os.environ.get("KICAD_API_SOCKET")
    if env:
        return [env]
    if platform.system() == "Windows":
        return None
    found: list[str] = []
    home = os.environ.get("HOME")
    dirs = ["/tmp/kicad"]
    if home:
        dirs.insert(0, f"{home}/.var/app/org.kicad.KiCad/cache/tmp/kicad")
    for d in dirs:
        found.extend(sorted(glob.glob(os.path.join(d, "api*.sock"))))
    return [f"ipc://{p}" for p in found]


def default_socket() -> str:
    if platform.system() == "Windows":
        import tempfile

        return f"ipc://{tempfile.gettempdir()}\\kicad\\api.sock"
    return "ipc:///tmp/kicad/api.sock"


def socket_pid(socket: str) -> int | None:
    m = re.search(r"api-(\d+)\.sock$", socket)
    return int(m.group(1)) if m else None


def choose_socket(sockets: list[str]) -> str:
    """Prefer the default ``api.sock``; otherwise the first one found."""
    for s in sockets:
        if s.endswith("/api.sock"):
            return s
    return sockets[0]


def kicad_process_running() -> bool | None:
    """True/False if a KiCad GUI process is (not) running; None if unknown."""
    try:
        if platform.system() == "Windows":
            if not shutil.which("tasklist"):
                return None
            result = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if result.returncode != 0:
                return None
            return any(f'"{n}.exe"' in result.stdout.lower() for n in KICAD_PROCESS_NAMES)
        if not shutil.which("pgrep"):
            return None
        rc = subprocess.run(
            ["pgrep", "-x", "|".join(KICAD_PROCESS_NAMES)],
            capture_output=True,
            timeout=2,
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return None
    if rc == 0:
        return True
    if rc == 1:
        return False
    return None


def _kicad_config_roots() -> list[str]:
    env = os.environ.get("KICAD_CONFIG_HOME")
    if env:
        return [env]
    system = platform.system()
    home = os.path.expanduser("~")
    if system == "Darwin":
        return [os.path.join(home, "Library", "Preferences", "kicad")]
    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        return [os.path.join(appdata, "kicad")] if appdata else []
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return [
        os.path.join(xdg, "kicad"),
        os.path.join(home, ".var", "app", "org.kicad.KiCad", "config", "kicad"),
    ]


def api_enabled_in_config() -> bool | None:
    """The saved state of KiCad 10's "Enable KiCad API" preference, if readable.

    Observed black-box: KiCad 10 stores it as ``api.enable_server`` in
    ``<config>/10.0/kicad_common.json``. It is a hint only: the running KiCad
    may not have applied a change yet.
    """
    for root in _kicad_config_roots():
        for vdir in sorted(glob.glob(os.path.join(root, "10.*")), reverse=True):
            path = os.path.join(vdir, "kicad_common.json")
            try:
                with open(path, encoding="utf-8") as f:
                    value = json.load(f).get("api", {}).get("enable_server")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(value, bool):
                return value
    return None
