"""The black-box KiCad host probes are a standalone, kipy-free module (#186).

``openkonnect.host_discovery`` holds the socket, process and config probes
that ``Session`` injects as its defaults, so session-discovery work (SES-02,
SES-03) can use them without the IPC connection layer.

The behavioural tests below run the real probes (#189). Every environment
input is pinned: ``platform.system``, ``shutil.which``, ``subprocess.run`` and
``glob.glob`` are monkeypatched where the real thing would touch the host,
the KiCad config tree lives in ``tmp_path``, and ``~`` / ``HOME`` point at a
scratch directory. No KiCad, no process table and no host OS is assumed.
"""

from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from openkonnect import host_discovery, session

PUBLIC_HELPERS = (
    "api_enabled_in_config",
    "choose_socket",
    "default_socket",
    "find_sockets",
    "kicad_process_running",
    "socket_pid",
)

FLATPAK_TMP = ".var/app/org.kicad.KiCad/cache/tmp/kicad"
FLATPAK_CONFIG = ".var/app/org.kicad.KiCad/config/kicad"
TMP_SOCKETS = "/tmp/kicad"


# --- environment stand-ins ---------------------------------------------------


def pin_system(monkeypatch: pytest.MonkeyPatch, system: str) -> None:
    """Makes ``platform.system()`` report ``system`` whatever the host runs."""
    monkeypatch.setattr(platform, "system", lambda: system)


def set_env(monkeypatch: pytest.MonkeyPatch, name: str, value: str | None) -> None:
    """Sets ``name`` to ``value``, or unsets it when ``value`` is None."""
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


def which_lookup(*present: str):
    """A ``shutil.which`` that knows only the ``present`` executables."""
    return lambda name: f"/usr/bin/{name}" if name in present else None


class FakeRun:
    """A ``subprocess.run`` stand-in: records argv, then replies or raises."""

    def __init__(self, reply=None, raises: Exception | None = None) -> None:
        self.reply = reply
        self.raises = raises
        self.argvs: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.argvs.append(argv)
        if self.raises is not None:
            raise self.raises
        return self.reply


def pgrep(rc: int) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["pgrep"], rc, stdout=b"", stderr=b"")


def tasklist(rc: int, stdout: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["tasklist"], rc, stdout=stdout, stderr="")


class FakeGlob:
    """A ``glob.glob`` stand-in: answers from ``hits`` and records its patterns.

    ``hits`` maps a glob pattern to the bare file names it matches; like the
    real ``glob``, the names come back as full paths in no particular order.
    """

    def __init__(self, hits: dict[str, list[str]] | None = None) -> None:
        self.hits = hits or {}
        self.patterns: list[str] = []

    def __call__(self, pattern: str) -> list[str]:
        self.patterns.append(pattern)
        directory = os.path.dirname(pattern)
        return [os.path.join(directory, name) for name in self.hits.get(pattern, [])]


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Pins ``~`` (as the module expands it) to a scratch directory."""
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path))
    return tmp_path


@pytest.fixture
def config_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An empty ``KICAD_CONFIG_HOME`` in ``tmp_path``."""
    root = tmp_path / "kicad"
    root.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(root))
    return root


def common(enable_server: object) -> str:
    """``kicad_common.json`` text with ``api.enable_server`` set (docs/ipc-client.md)."""
    return json.dumps({"api": {"enable_server": enable_server}})


def write_common(root: Path, version: str, text: str) -> None:
    """Writes ``text`` as ``<root>/<version>/kicad_common.json``."""
    vdir = root / version
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "kicad_common.json").write_text(text, encoding="utf-8")


# --- module shape (the #186 relocation) --------------------------------------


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


# --- find_sockets ------------------------------------------------------------


def test_explicit_socket_beats_the_environment_and_skips_the_search(monkeypatch) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///from-env/api.sock")
    search = FakeGlob()
    monkeypatch.setattr(glob, "glob", search)
    assert host_discovery.find_sockets("ipc:///explicit/api.sock") == ["ipc:///explicit/api.sock"]
    assert search.patterns == []


def test_environment_socket_beats_the_search(monkeypatch) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///from-env/api.sock")
    search = FakeGlob({f"{TMP_SOCKETS}/api*.sock": ["api.sock"]})
    monkeypatch.setattr(glob, "glob", search)
    assert host_discovery.find_sockets() == ["ipc:///from-env/api.sock"]
    assert search.patterns == []


@pytest.mark.parametrize("explicit", [None, ""])
def test_empty_explicit_socket_falls_through_to_the_environment(monkeypatch, explicit) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///from-env/api.sock")
    assert host_discovery.find_sockets(explicit) == ["ipc:///from-env/api.sock"]


def test_environment_socket_still_wins_on_windows(monkeypatch) -> None:
    pin_system(monkeypatch, "Windows")
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///from-env/api.sock")
    assert host_discovery.find_sockets() == ["ipc:///from-env/api.sock"]


def test_sockets_are_unlistable_on_windows(monkeypatch) -> None:
    # None, not []: the caller has to try the default (see default_socket).
    pin_system(monkeypatch, "Windows")
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    monkeypatch.setenv("HOME", "/home/nobody")
    search = FakeGlob()
    monkeypatch.setattr(glob, "glob", search)
    assert host_discovery.find_sockets() is None
    assert search.patterns == []


def test_socket_search_covers_the_flatpak_dir_before_tmp_and_sorts_each(monkeypatch) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    home_dir = "/home/nobody"
    monkeypatch.setenv("HOME", home_dir)
    flatpak = f"{home_dir}/{FLATPAK_TMP}/api*.sock"
    tmp = f"{TMP_SOCKETS}/api*.sock"
    search = FakeGlob({tmp: ["api.sock", "api-4242.sock"], flatpak: ["api-7.sock"]})
    monkeypatch.setattr(glob, "glob", search)
    assert host_discovery.find_sockets() == [
        f"ipc://{home_dir}/{FLATPAK_TMP}/api-7.sock",
        f"ipc://{TMP_SOCKETS}/api-4242.sock",
        f"ipc://{TMP_SOCKETS}/api.sock",
    ]
    assert search.patterns == [flatpak, tmp]


def test_socket_search_drops_the_flatpak_dir_without_home(monkeypatch) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    monkeypatch.delenv("HOME", raising=False)
    search = FakeGlob()
    monkeypatch.setattr(glob, "glob", search)
    # No socket anywhere is an empty list, distinct from Windows' None.
    assert host_discovery.find_sockets() == []
    assert search.patterns == [f"{TMP_SOCKETS}/api*.sock"]


def test_socket_search_pattern_matches_kicad_socket_files_on_disk(monkeypatch, tmp_path) -> None:
    # Real glob over a real directory, so the api*.sock pattern is checked
    # against the filesystem and not only against the stand-in above.
    pin_system(monkeypatch, "Linux")
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    home_dir = tmp_path / "home"
    sockets = home_dir / FLATPAK_TMP
    sockets.mkdir(parents=True)
    for name in ("api.sock", "api-4242.sock", "api.sock.bak", "fp-info-cache", "kicad.conf"):
        (sockets / name).touch()
    monkeypatch.setenv("HOME", str(home_dir))
    real_glob = glob.glob

    def scratch_only(pattern: str) -> list[str]:
        # /tmp/kicad is not touched: a host running KiCad has real sockets there.
        return real_glob(pattern) if pattern.startswith(str(home_dir)) else []

    monkeypatch.setattr(glob, "glob", scratch_only)
    assert host_discovery.find_sockets() == [
        f"ipc://{sockets}/api-4242.sock",
        f"ipc://{sockets}/api.sock",
    ]


# --- default_socket, socket_pid, choose_socket --------------------------------


@pytest.mark.parametrize("system", ["Linux", "Darwin", "FreeBSD"])
def test_default_socket_is_the_tmp_dir_socket_off_windows(monkeypatch, system) -> None:
    pin_system(monkeypatch, system)
    assert host_discovery.default_socket() == f"ipc://{TMP_SOCKETS}/api.sock"


def test_default_socket_follows_the_temp_dir_on_windows(monkeypatch) -> None:
    pin_system(monkeypatch, "Windows")
    expected = f"ipc://{tempfile.gettempdir()}\\kicad\\api.sock"
    assert host_discovery.default_socket() == expected


@pytest.mark.parametrize(
    ("socket", "pid"),
    [
        ("ipc:///tmp/kicad/api-4242.sock", 4242),
        ("/tmp/kicad/api-7.sock", 7),
        ("ipc:///tmp/kicad/api.sock", None),
        ("ipc:///tmp/kicad/api-4242.sock.bak", None),
        ("ipc:///tmp/kicad/api-pid.sock", None),
        ("ipc://", None),
    ],
)
def test_socket_pid_reads_the_pid_suffix(socket, pid) -> None:
    assert host_discovery.socket_pid(socket) == pid


def test_choose_socket_prefers_the_default_over_a_pid_socket() -> None:
    sockets = ["ipc:///tmp/kicad/api-7.sock", "ipc:///tmp/kicad/api.sock"]
    assert host_discovery.choose_socket(sockets) == "ipc:///tmp/kicad/api.sock"


def test_choose_socket_takes_the_first_found_when_there_is_no_default() -> None:
    # First found, as the docstring promises; not the lowest pid.
    sockets = ["ipc:///tmp/kicad/api-9.sock", "ipc:///tmp/kicad/api-1.sock"]
    assert host_discovery.choose_socket(sockets) == "ipc:///tmp/kicad/api-9.sock"


def test_choose_socket_does_not_mistake_a_look_alike_for_the_default() -> None:
    sockets = ["ipc:///tmp/kicad/notapi.sock", "ipc:///tmp/kicad/api.sock.bak"]
    assert host_discovery.choose_socket(sockets) == "ipc:///tmp/kicad/notapi.sock"


@pytest.mark.parametrize("socket", ["ipc:///tmp/kicad/api.sock", "ipc:///x/api-7.sock"])
def test_choose_socket_returns_a_lone_candidate(socket) -> None:
    assert host_discovery.choose_socket([socket]) == socket


# --- kicad_process_running ----------------------------------------------------


@pytest.mark.parametrize(("rc", "expected"), [(0, True), (1, False), (2, None), (127, None)])
def test_process_probe_maps_pgrep_exit_status(monkeypatch, rc, expected) -> None:
    pin_system(monkeypatch, "Linux")
    run = FakeRun(reply=pgrep(rc))
    monkeypatch.setattr(shutil, "which", which_lookup("pgrep"))
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is expected
    assert run.argvs == [["pgrep", "-x", "kicad|pcbnew|eeschema"]]


def test_process_probe_is_unknown_without_pgrep(monkeypatch) -> None:
    pin_system(monkeypatch, "Linux")
    run = FakeRun(reply=pgrep(0))
    monkeypatch.setattr(shutil, "which", which_lookup())
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is None
    assert run.argvs == []  # nothing is executed when the tool is missing


@pytest.mark.parametrize("name", ["kicad", "pcbnew", "eeschema"])
def test_process_probe_matches_each_gui_process_in_tasklist_csv(monkeypatch, name) -> None:
    pin_system(monkeypatch, "Windows")
    out = (
        '"kicad-cli.exe","5100","Console","1","200,000 K"\n'
        f'"{name}.exe","4242","Console","1","1,000 K"\n'
    )
    run = FakeRun(reply=tasklist(0, out))
    monkeypatch.setattr(shutil, "which", which_lookup("tasklist"))
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is True
    assert run.argvs == [["tasklist", "/FO", "CSV", "/NH"]]


def test_process_probe_ignores_case_in_tasklist_csv(monkeypatch) -> None:
    pin_system(monkeypatch, "Windows")
    run = FakeRun(reply=tasklist(0, '"KICAD.EXE","4242","Console","1","1,000 K"\n'))
    monkeypatch.setattr(shutil, "which", which_lookup("tasklist"))
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is True


@pytest.mark.parametrize(
    "out",
    [
        '"kicad-cli.exe","5100","Console","1","200,000 K"\n',
        '"explorer.exe","900","Console","1","80,000 K"\n',
        "",
    ],
)
def test_process_probe_is_false_without_a_gui_process_in_tasklist_csv(monkeypatch, out) -> None:
    # kicad-cli shares the prefix but is not a GUI process and hosts no API server.
    pin_system(monkeypatch, "Windows")
    run = FakeRun(reply=tasklist(0, out))
    monkeypatch.setattr(shutil, "which", which_lookup("tasklist"))
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is False


@pytest.mark.parametrize("rc", [1, 2])
@pytest.mark.parametrize(
    "out",
    [
        '"kicad.exe","4242","Console","1","1,000 K"\n',
        '"explorer.exe","900","Console","1","80,000 K"\n',
        "",
    ],
)
def test_process_probe_is_unknown_when_tasklist_exits_nonzero(monkeypatch, rc, out) -> None:
    pin_system(monkeypatch, "Windows")
    run = FakeRun(reply=tasklist(rc, out))
    monkeypatch.setattr(shutil, "which", which_lookup("tasklist"))
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is None
    assert run.argvs == [["tasklist", "/FO", "CSV", "/NH"]]


def test_process_probe_is_unknown_without_tasklist(monkeypatch) -> None:
    pin_system(monkeypatch, "Windows")
    run = FakeRun(reply=tasklist(0, '"kicad.exe","4242","Console","1","1,000 K"\n'))
    monkeypatch.setattr(shutil, "which", which_lookup())
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is None
    assert run.argvs == []


@pytest.mark.parametrize("system", ["Linux", "Windows"])
@pytest.mark.parametrize(
    "raises", [OSError("No such file or directory"), subprocess.TimeoutExpired("probe", 2)]
)
def test_process_probe_is_unknown_when_the_tool_cannot_run(monkeypatch, system, raises) -> None:
    pin_system(monkeypatch, system)
    run = FakeRun(raises=raises)
    monkeypatch.setattr(shutil, "which", which_lookup("pgrep", "tasklist"))
    monkeypatch.setattr(subprocess, "run", run)
    assert host_discovery.kicad_process_running() is None
    assert len(run.argvs) == 1


# --- _kicad_config_roots ------------------------------------------------------


@pytest.mark.parametrize("system", ["Linux", "Darwin", "Windows"])
def test_config_home_overrides_the_platform_roots(monkeypatch, tmp_path, system) -> None:
    pin_system(monkeypatch, system)
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "override"))
    assert host_discovery._kicad_config_roots() == [str(tmp_path / "override")]


def test_config_roots_on_macos(monkeypatch, home) -> None:
    pin_system(monkeypatch, "Darwin")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    assert host_discovery._kicad_config_roots() == [str(home / "Library" / "Preferences" / "kicad")]


@pytest.mark.parametrize("appdata", [None, "C:/Users/nobody/AppData/Roaming"])
def test_config_roots_on_windows(monkeypatch, appdata) -> None:
    pin_system(monkeypatch, "Windows")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    set_env(monkeypatch, "APPDATA", appdata)
    expected = [os.path.join(appdata, "kicad")] if appdata else []
    assert host_discovery._kicad_config_roots() == expected


@pytest.mark.parametrize("system", ["Linux", "FreeBSD"])
def test_config_roots_on_linux_with_xdg(monkeypatch, home, system) -> None:
    pin_system(monkeypatch, system)
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    xdg = home / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    flatpak = home / FLATPAK_CONFIG
    assert host_discovery._kicad_config_roots() == [str(xdg / "kicad"), str(flatpak)]


@pytest.mark.parametrize("xdg", [None, ""])
def test_config_roots_fall_back_to_dot_config_without_xdg(monkeypatch, home, xdg) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    set_env(monkeypatch, "XDG_CONFIG_HOME", xdg)
    flatpak = home / FLATPAK_CONFIG
    expected = [str(home / ".config" / "kicad"), str(flatpak)]
    assert host_discovery._kicad_config_roots() == expected


# --- api_enabled_in_config ----------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
def test_config_probe_reads_the_saved_preference(config_home, enabled) -> None:
    write_common(config_home, "10.0", common(enabled))
    assert host_discovery.api_enabled_in_config() is enabled


@pytest.mark.parametrize(
    "text",
    [
        "{ not json",
        json.dumps(["not", "an", "object"]),
        json.dumps({}),
        json.dumps({"api": None}),
        json.dumps({"api": "on"}),
        json.dumps({"api": {}}),
        json.dumps({"api": {"enable_server": "true"}}),
        json.dumps({"api": {"enable_server": 1}}),
    ],
)
def test_config_probe_skips_a_config_without_a_boolean_preference(config_home, text) -> None:
    write_common(config_home, "10.0", text)
    assert host_discovery.api_enabled_in_config() is None


def test_config_probe_walks_version_dirs_newest_first(config_home) -> None:
    write_common(config_home, "10.0", common(True))
    write_common(config_home, "10.1", common(False))
    assert host_discovery.api_enabled_in_config() is False


def test_config_probe_ignores_other_major_versions(config_home) -> None:
    write_common(config_home, "9.0", common(False))
    write_common(config_home, "11.0", common(False))
    write_common(config_home, "10.0", common(True))
    assert host_discovery.api_enabled_in_config() is True


@pytest.mark.parametrize("newest", ["{ not json", common("yes")])
def test_config_probe_falls_back_past_an_unusable_newest_dir(config_home, newest) -> None:
    write_common(config_home, "10.0", common(True))
    write_common(config_home, "10.1", newest)
    assert host_discovery.api_enabled_in_config() is True


def test_config_probe_skips_an_unreadable_config(config_home) -> None:
    # A directory where the file should be: open() raises IsADirectoryError.
    (config_home / "10.1" / "kicad_common.json").mkdir(parents=True)
    write_common(config_home, "10.0", common(True))
    assert host_discovery.api_enabled_in_config() is True


def test_config_probe_skips_a_config_that_is_not_utf8(config_home) -> None:
    vdir = config_home / "10.1"
    vdir.mkdir()
    (vdir / "kicad_common.json").write_bytes(b"\xff\xfe\x00api")
    write_common(config_home, "10.0", common(False))
    assert host_discovery.api_enabled_in_config() is False


@pytest.mark.parametrize("dirs", [[], ["10.0"], ["9.0"]])
def test_config_probe_is_unknown_without_a_10_x_config(config_home, dirs) -> None:
    for name in dirs:
        (config_home / name).mkdir()
    assert host_discovery.api_enabled_in_config() is None


def test_config_probe_is_unknown_when_the_config_root_is_missing(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "absent"))
    assert host_discovery.api_enabled_in_config() is None


def test_config_home_beats_the_platform_roots(monkeypatch, home) -> None:
    pin_system(monkeypatch, "Linux")
    xdg = home / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    write_common(xdg / "kicad", "10.0", common(False))
    override = home / "override"
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(override))
    write_common(override, "10.0", common(True))
    assert host_discovery.api_enabled_in_config() is True


def test_config_probe_reads_the_macos_preferences(monkeypatch, home) -> None:
    pin_system(monkeypatch, "Darwin")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    prefs = home / "Library" / "Preferences" / "kicad"
    write_common(prefs, "10.0", common(False))
    assert host_discovery.api_enabled_in_config() is False


def test_config_probe_reads_the_roaming_config_on_windows(monkeypatch, tmp_path) -> None:
    pin_system(monkeypatch, "Windows")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    appdata = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    write_common(appdata / "kicad", "10.0", common(True))
    assert host_discovery.api_enabled_in_config() is True


def test_config_probe_is_unknown_on_windows_without_appdata(monkeypatch) -> None:
    pin_system(monkeypatch, "Windows")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    assert host_discovery.api_enabled_in_config() is None


def test_config_probe_falls_back_to_the_flatpak_config_on_linux(monkeypatch, home) -> None:
    pin_system(monkeypatch, "Linux")
    monkeypatch.delenv("KICAD_CONFIG_HOME", raising=False)
    xdg = home / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    (xdg / "kicad" / "10.0").mkdir(parents=True)
    write_common(home / FLATPAK_CONFIG, "10.0", common(True))
    assert host_discovery.api_enabled_in_config() is True
