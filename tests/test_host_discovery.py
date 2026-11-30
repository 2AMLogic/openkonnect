"""The black-box KiCad host probes are a standalone, kipy-free module (#186).

``openkonnect.host_discovery`` holds the socket, process and config probes
that ``Session`` injects as its defaults, so session-discovery work (SES-02,
SES-03) can use them without the IPC connection layer.
"""

from __future__ import annotations

import subprocess
import sys

from openkonnect import host_discovery, session

PUBLIC_HELPERS = (
    "api_enabled_in_config",
    "choose_socket",
    "default_socket",
    "find_sockets",
    "kicad_process_running",
    "socket_pid",
)


def test_discovery_imports_without_the_session_or_kipy() -> None:
    # The host probes live in their own module (#186): importing it must not
    # pull openkonnect.session (the IPC state machine) or kipy along.
    code = (
        "import sys; import openkonnect.host_discovery as D; "
        f"print(all(hasattr(D, n) for n in {PUBLIC_HELPERS!r}), "
        "'openkonnect.session' in sys.modules, 'kipy' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["True", "False", "False"], out.stdout + out.stderr


def test_session_defaults_to_the_discovery_helpers() -> None:
    kwdefaults = session.Session.__init__.__kwdefaults__
    assert kwdefaults["socket_finder"] is host_discovery.find_sockets
    assert kwdefaults["process_probe"] is host_discovery.kicad_process_running
    assert kwdefaults["config_probe"] is host_discovery.api_enabled_in_config
