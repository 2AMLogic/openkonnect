"""LAY-18 ``render_board`` against a fake PCB editor.

The renders run the installed, locked ``kct``. ``kct board-view`` needs only
matplotlib. ``kct screenshot`` needs ``kicad-cli``, which CI does not have, so a
fake one on ``PATH`` records the board and options it is given and writes a small
SVG; where the real one is installed it is used too. After every call the
temporary directory, the renderer's scratch files included, must be gone.
"""

from __future__ import annotations

import base64
import contextlib
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import anyio
import kicad_tools.boardview.render as kct_view
import pytest
from kicad_tools.cli import main as kct_main
from kipy.proto.board.board_commands_pb2 import BoardOriginType
from kipy.proto.common.types import KiCadObjectType
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from openkonnect.backend import KipyBackend
from openkonnect.board_state import file_state
from openkonnect.kct import CommandResult, default_runner
from openkonnect.server import build_server
from openkonnect.tools import render_board as R
from openkonnect.tools import snapshot_board as S
from openkonnect.tools.render_board import render_board

from .conftest import SELECTION_BOARD, make_session
from .file_sync_fakes import CODES, SyncFake, board_on_disk, connection_cases
from .test_edge_outline import Board, footprint, rect, seg

# The module behind `kct screenshot`: under `mcp` in the locked release, moved
# to the top level on kicad-tools main (the kicad-tools-main CI job).
try:
    kct_screenshot = importlib.import_module("kicad_tools.screenshot")
except ModuleNotFoundError:
    kct_screenshot = importlib.import_module("kicad_tools.mcp.tools.screenshot")

SAVED = Path(SELECTION_BOARD).read_text(encoding="utf-8")
#: The editor's board: R1 moved and not saved.
EDITOR = SAVED.replace("(at 110 60)", "(at 112 58)", 1)
assert EDITOR != SAVED

LAYERS = ("F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask", "Edge.Cuts")
OUTLINE_NM = {"x0_nm": 100_000_000, "y0_nm": 50_000_000, "x1_nm": 140_000_000, "y1_nm": 75_000_000}
AREA = {"x0_mm": 105, "y0_mm": 52, "x1_mm": 125, "y1_mm": 68, "frame": "file"}

#: The only backend calls a render may make: nothing saves, reverts or selects.
READ_CALLS = {
    "ping",
    "open_boards",
    "board_text",
    "kicad_version",
    "layers_and_stackup",
    "outline_extents",
}

FAKE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="25mm" viewBox="0 0 40 25">'
    '<rect width="40" height="25" fill="red"/></svg>'
)

FAKE_CLI = f"""#!{sys.executable}
import json, os, sys, time

args = sys.argv[1:]
if args[:1] == ["version"]:
    print("10.0.8")
    sys.exit(0)
board = args[-1]
out = args[args.index("--output") + 1]
project = os.path.splitext(board)[0] + ".kicad_pro"
record = {{
    "layers": args[args.index("--layers") + 1].split(","),
    "board_path": board,
    "board": open(board, encoding="utf-8").read(),
    "project": open(project, encoding="utf-8").read() if os.path.exists(project) else None,
    "out": out,
    "pid": os.getpid(),
}}
with open(os.environ["FAKE_CLI_LOG"], "w") as f:
    json.dump(record, f)
mode = os.environ.get("FAKE_CLI_MODE", "ok")
if mode == "fail":
    sys.exit(3)
with open(out, "w") as f:
    f.write({FAKE_SVG!r})
if mode == "stall":
    time.sleep(60)
"""


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """Temporary render directories land here, and none may be left behind."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    yield d
    assert list(d.iterdir()) == []


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """A ``kicad-cli`` first on PATH. Returns a reader of what it was last given."""
    d = tmp_path / "bin"
    d.mkdir()
    cli = d / "kicad-cli"
    cli.write_text(FAKE_CLI)
    cli.chmod(0o755)
    log = tmp_path / "cli.json"
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    return lambda: json.loads(log.read_text())


class RenderFake(SyncFake):
    """``SyncFake`` that also serves the enabled layers and the outline."""

    def __init__(self, ref, editor: str = EDITOR, outline_nm=OUTLINE_NM, **script):
        script.setdefault("layers_and_stackup", {"layers": [{"name": n} for n in LAYERS]})
        script.setdefault("outline_extents", outline_nm)
        super().__init__(ref, editor=editor, **script)

    def layers_and_stackup(self, ref):
        return self._step("layers_and_stackup", ref)

    def outline_extents(self, ref):
        return self._step("outline_extents", ref)


class GeometryFake(RenderFake):
    """The extents are read by ``KipyBackend`` itself, over a board that records requests."""

    def __init__(self, ref, board: Board, **script):
        super().__init__(ref, **script)
        self.board = board

    def outline_extents(self, ref):
        self.calls.append("outline_extents")
        return KipyBackend.outline_extents(SimpleNamespace(_board=lambda _ref: self.board), ref)


@pytest.fixture
def project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    ref = board_on_disk(d, SAVED)
    (d / "demo.kicad_pro").write_text('{"meta": {"version": 3}}\n')
    return d, ref


def tree(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()}


@contextlib.contextmanager
def untouched(d: Path, fake: RenderFake):
    """The saved project and the editor are the same after the block as before."""
    before, editor = tree(d), fake.editor
    yield
    assert tree(d) == before
    assert fake.editor == editor
    assert set(fake.calls) <= READ_CALLS


class Recorder:
    """The real runner, keeping each argv and the board it was asked to render."""

    def __init__(self) -> None:
        self.argvs: list[list[str]] = []
        self.boards: list[str] = []
        self.projects: list[str] = []

    def __call__(self, argv, timeout_s, cwd):
        board = next(Path(a) for a in argv if a.endswith(".kicad_pcb"))
        self.argvs.append(argv)
        self.boards.append(board.read_text(encoding="utf-8"))
        self.projects.append(board.with_suffix(".kicad_pro").read_text())
        return default_runner(argv, timeout_s, cwd)


def kct_in_process(argv, timeout_s, cwd):
    """Run the locked ``kct`` here, so a test can take a dependency away from it."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = kct_main(argv[1:])
    return CommandResult(code, out.getvalue(), "")


def render(ref, *args, **kw):
    fake = kw.pop("fake", None) or RenderFake(ref)
    return render_board(make_session(fake), *args, **kw)


def png_size(data: bytes) -> tuple[int, int]:
    """The size of a PNG that decodes completely."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        assert image.format == "PNG"
        return image.size


def call_over_mcp(session, arguments):
    async def go():
        server = build_server(session)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool("render_board", arguments)

    return anyio.run(go)


# -- what is rendered ---------------------------------------------------------


def test_default_render_over_mcp_is_an_image_of_the_captured_board(project, fake_cli):
    d, ref = project
    fake = RenderFake(ref)
    with untouched(d, fake):
        result = call_over_mcp(make_session(fake), {})

    assert result.isError is False
    text, image = result.content
    payload = result.structuredContent
    assert json.loads(text.text) == payload
    assert image.type == "image" and image.mimeType == "image/png"
    data = base64.b64decode(image.data)
    assert png_size(data) == (payload["image"]["width_px"], payload["image"]["height_px"])

    given = fake_cli()
    assert given["board"] == EDITOR
    assert given["project"] == (d / "demo.kicad_pro").read_text()
    assert payload["source"] == "snapshot"
    assert payload["snapshot"]["id"] in Path(given["board_path"]).name
    assert payload["snapshot"]["sha256"] != payload["saved_file"]["sha256"]
    assert payload["saved_file"]["sha256"] == file_state(ref.path)["sha256"]
    assert payload["differs"] is True
    assert payload["render"]["renderer"] == "kct screenshot"
    assert payload["render"]["layers"] == given["layers"]
    assert "F.Cu" in given["layers"] and "Edge.Cuts" in given["layers"]
    assert payload["project_files"]["copied"] == [str(d / "demo.kicad_pro")]


def test_layer_filtered_render_plots_only_the_layers_asked_for(project, fake_cli):
    d, ref = project
    r, data = render(ref, ["F.Cu", "Edge.Cuts", "F.Cu"])

    assert r["ok"], r
    assert fake_cli()["layers"] == ["F.Cu", "Edge.Cuts"]
    assert r["render"]["layers"] == ["F.Cu", "Edge.Cuts"]
    assert png_size(data)


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="kicad-cli is not installed")
def test_layer_selection_changes_the_real_plot(project):
    d, ref = project
    front, front_png = render(ref, ["F.Cu", "Edge.Cuts"])
    edge, edge_png = render(ref, ["Edge.Cuts"])

    assert front["ok"] and edge["ok"], (front, edge)
    assert png_size(front_png) and png_size(edge_png)
    assert front_png != edge_png


def test_crop_with_a_highlighted_net(project):
    d, ref = project
    fake = RenderFake(ref)
    runner = Recorder()
    with untouched(d, fake):
        r, data = render(ref, None, ["GND"], AREA, fake=fake, runner=runner)
        plain, plain_png = render(ref, None, None, AREA, fake=fake)

    assert r["ok"] and plain["ok"], (r, plain)
    assert runner.boards == [EDITOR]
    assert runner.projects == [(d / "demo.kicad_pro").read_text()]
    (argv,) = runner.argvs
    assert argv[1:3] == ["board-view", "crop"] and "--net=GND" in argv
    assert r["render"]["renderer"] == "kct board-view"
    assert r["render"]["highlighted_net"] == "GND"
    assert plain["render"]["highlighted_net"] is None
    window = {"x0_mm": 105, "y0_mm": 52, "x1_mm": 125, "y1_mm": 68, "frame": "file"}
    assert r["render"]["window"] == window
    assert (r["frame_offset"]["x_mm"], r["frame_offset"]["y_mm"]) == (100, 50)
    assert png_size(data) == (r["image"]["width_px"], r["image"]["height_px"])
    assert data != plain_png


def test_board_frame_area_is_converted_to_the_file_frame(project):
    d, ref = project
    area = {"x0_mm": 25, "y0_mm": 18, "x1_mm": 5, "y1_mm": 2, "frame": "board"}
    r, data = render(ref, area=area)

    assert r["ok"], r
    window = {"x0_mm": 105, "y0_mm": 52, "x1_mm": 125, "y1_mm": 68, "frame": "file"}
    assert r["render"]["window"] == window
    assert png_size(data)


def test_highlight_without_an_area_draws_the_whole_board(project):
    d, ref = project
    runner = Recorder()
    r, data = render(ref, highlight_nets="VIN", runner=runner)

    assert r["ok"], r
    assert [a[2] for a in runner.argvs] == ["overview", "crop"]
    assert runner.boards == [EDITOR, EDITOR]
    window = r["render"]["window"]
    assert window["x0_mm"] <= 100 and window["y0_mm"] <= 50
    assert window["x1_mm"] >= 140 and window["y1_mm"] >= 75
    assert r["render"]["highlighted_net"] == "VIN"
    assert png_size(data)


def footprint_edge_board() -> Board:
    """Edge.Cuts whose extents are ``OUTLINE_NM`` only with the footprint's shape."""
    owned = footprint("6f1d1a3e-0001-4000-8000-000000000001", seg(100, 50, 140, 75))
    return Board(rect(110, 55, 130, 70), footprints=[owned])


@pytest.mark.parametrize(
    "arguments",
    [
        {"area": AREA},
        {"area": {"x0_mm": 5, "y0_mm": 2, "x1_mm": 25, "y1_mm": 18, "frame": "board"}},
        {"highlight_nets": ["GND"]},
    ],
    ids=["file-frame", "board-frame", "net-only"],
)
def test_a_board_view_reads_the_extents_and_no_origins(project, arguments):
    d, ref = project
    board = footprint_edge_board()
    fake = GeometryFake(ref, board)
    with untouched(d, fake):
        result = call_over_mcp(make_session(fake), arguments)
    r = result.structuredContent

    assert result.isError is False, r
    assert fake.calls.count("outline_extents") == 1
    assert board.requested == [[KiCadObjectType.KOT_PCB_SHAPE]]
    assert board.origins_asked == []
    assert (r["frame_offset"]["x_mm"], r["frame_offset"]["y_mm"]) == (100, 50)
    window = r["render"]["window"]
    if "area" in arguments:
        assert window == {"x0_mm": 105, "y0_mm": 52, "x1_mm": 125, "y1_mm": 68, "frame": "file"}
    else:
        assert window["x0_mm"] <= 100 and window["y0_mm"] <= 50
        assert window["x1_mm"] >= 140 and window["y1_mm"] >= 75
    assert png_size(base64.b64decode(result.content[1].data))


def test_the_full_outline_read_has_the_same_extents_and_still_reads_the_origins():
    board = footprint_edge_board()
    backend = SimpleNamespace(_board=lambda _ref: board)
    data = KipyBackend.outline(backend, None)

    assert data["outline_nm"] == OUTLINE_NM == KipyBackend.outline_extents(backend, None)
    assert len(data["loops"]) == 1 and len(data["open_chains"]) == 1
    assert board.origins_asked == [BoardOriginType.BOT_GRID, BoardOriginType.BOT_DRILL]
    assert data["grid_origin_nm"] is not None and data["drill_origin_nm"] is not None


def test_empty_values_mean_not_given(project, fake_cli):
    d, ref = project
    r, _ = render(ref, [], "", None, "png")

    assert r["ok"], r
    assert r["render"]["renderer"] == "kct screenshot"


# -- invalid_argument ---------------------------------------------------------


@pytest.mark.parametrize(
    "arguments, argument",
    [
        ({"format": "svg"}, "format"),
        ({"layers": 3}, "layers"),
        ({"layers": [""]}, "layers"),
        ({"highlight_nets": ["GND", "VIN"]}, "highlight_nets"),
        ({"highlight_nets": {"net": "GND"}}, "highlight_nets"),
        ({"layers": ["F.Cu"], "area": AREA}, "layers"),
        ({"layers": ["F.Cu"], "highlight_nets": ["GND"]}, "layers"),
        ({"area": "all"}, "area"),
        ({"area": {k: v for k, v in AREA.items() if k != "frame"}}, "area.frame"),
        ({"area": {**AREA, "x0_mm": "1"}}, "area.x0_mm"),
        ({"area": {**AREA, "margin_mm": 2}}, "area"),
        ({"area": {**AREA, "x1_mm": 105.2}}, "area"),
        ({"area": {**AREA, "x1_mm": 1e30}}, "area"),
    ],
)
def test_bad_arguments_are_refused_before_kicad_is_contacted(project, arguments, argument):
    d, ref = project
    fake = RenderFake(ref)
    result = call_over_mcp(make_session(fake), arguments)

    assert result.isError is True
    assert len(result.content) == 1
    error = result.structuredContent["error"]
    assert error["code"] == "invalid_argument"
    assert argument in error["message"]
    assert fake.calls == []


@pytest.mark.parametrize("layer", ["Bogus.Layer", "In1.Cu", "f.cu"])
def test_a_layer_the_board_does_not_have_is_refused(project, layer):
    d, ref = project

    def never_runs(argv, timeout_s, cwd):
        raise AssertionError("kct ran")

    r, data = render(ref, ["F.Cu", layer], runner=never_runs)

    assert data is None
    assert r["error"]["code"] == "invalid_argument"
    assert layer in r["error"]["message"]
    assert r["error"]["details"]["argument"] == "layers"
    assert r["error"]["details"]["unknown"] == [layer]


def test_board_frame_area_without_an_outline_is_refused(project):
    d, ref = project
    fake = RenderFake(ref, outline_nm=None)
    r, data = render(ref, area={**AREA, "frame": "board"}, fake=fake)

    assert data is None
    assert r["error"]["code"] == "invalid_argument"
    assert r["error"]["message"].startswith("area.frame 'board'")


def test_a_net_the_board_does_not_have_is_refused(project):
    d, ref = project
    fake = RenderFake(ref)
    with untouched(d, fake):
        r, data = render(ref, highlight_nets=["NOPE"], area=AREA, fake=fake)

    assert data is None
    assert r["error"]["code"] == "invalid_argument"
    assert "NOPE" in r["error"]["message"]
    assert r["error"]["details"]["argument"] == "highlight_nets"


# -- failures -----------------------------------------------------------------


def failure(ref, d, *args, **kw):
    """The error of a render that must fail and leave the project and editor alone."""
    fake = RenderFake(ref)
    with untouched(d, fake):
        r, data = render(ref, *args, fake=fake, **kw)
    assert data is None and r["ok"] is False, r
    assert r["meta"]["render_timeout_s"] == R.RENDER_TIMEOUT_S
    return r["error"]


@pytest.mark.parametrize("args", [(), (None, None, AREA)], ids=["screenshot", "board-view"])
def test_a_partly_written_snapshot_is_an_internal_error(
    project, monkeypatch, private_tempdir, args
):
    d, ref = project
    attempted: list[Path] = []

    def disk_full(path, mode="r", *rest, **kw):
        if mode == "xb" and path.endswith(".kicad_pro"):
            board = Path(path).with_suffix(".kicad_pcb")
            assert board.read_text(encoding="utf-8") == EDITOR
            attempted.append(board)
            raise OSError("disk full")
        return open(path, mode, *rest, **kw)

    def never(*a):
        raise AssertionError("kct was run without a complete snapshot")

    monkeypatch.setattr(S, "open", disk_full, raising=False)
    error = failure(ref, d, *args, runner=never)

    assert len(attempted) == 1
    assert error["code"] == "internal_error"
    assert error["message"] == (
        "The snapshot could not be written to a temporary directory. See details."
    )
    assert error["details"] == {"exception": "disk full"}
    assert list(private_tempdir.iterdir()) == []


def test_missing_kicad_cli(project, monkeypatch):
    d, ref = project
    monkeypatch.setattr(kct_screenshot, "find_kicad_cli", lambda: None)
    error = failure(ref, d, runner=kct_in_process)

    assert error["code"] == "kicad_cli_missing"
    assert error["retryable"] is False
    assert "kicad-cli" in error["message"]


@pytest.mark.parametrize(
    "module, name, args, needle",
    [
        (kct_screenshot, "_check_cairosvg", (), "cairosvg"),
        (kct_view, "matplotlib_available", (None, None, AREA), "matplotlib"),
    ],
)
def test_missing_renderer_dependency(project, fake_cli, monkeypatch, module, name, args, needle):
    d, ref = project
    monkeypatch.setattr(kct_screenshot, "find_kicad_cli", lambda: Path("kicad-cli"))
    monkeypatch.setattr(module, name, lambda: False)
    error = failure(ref, d, *args, runner=kct_in_process)

    assert error["code"] == "kicad_tools_failed"
    assert needle in error["message"]


def test_missing_kct(project, monkeypatch, tmp_path):
    d, ref = project
    monkeypatch.setattr(R, "find_kct", lambda: None)
    assert failure(ref, d)["code"] == "kicad_tools_failed"

    error = failure(ref, d, kct=str(tmp_path / "no-such-kct"))
    assert error["code"] == "kicad_tools_failed"
    assert "FileNotFoundError" in error["details"]["exception"]


def test_failed_render(project, fake_cli, monkeypatch):
    d, ref = project
    monkeypatch.setenv("FAKE_CLI_MODE", "fail")
    error = failure(ref, d)

    assert error["code"] == "kicad_tools_failed"
    assert error["details"]["exit_code"] == 1
    assert "SVG export failed" in error["message"]


@pytest.mark.parametrize(
    "image, needle",
    [
        (None, "no image"),
        (b"", "not a complete PNG"),
        (b"not a png", "not a complete PNG"),
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\x00\x00\x00\x01", "not a complete PNG"),
    ],
)
def test_missing_or_unusable_image(project, image, needle):
    d, ref = project

    def runner(argv, timeout_s, cwd):
        if image is not None:
            Path(argv[argv.index("-o") + 1]).write_bytes(image)
        return CommandResult(0, '{"success": true}', "")

    error = failure(ref, d, runner=runner)

    assert error["code"] == "kicad_tools_failed"
    assert needle in error["message"]


def test_unreadable_report(project):
    d, ref = project
    error = failure(ref, d, runner=lambda *a: CommandResult(0, "Traceback", "it broke"))

    assert error["code"] == "kicad_tools_failed"
    assert "it broke" in error["message"]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_stalled_render_times_out_and_leaves_nothing(
    project, fake_cli, private_tempdir, monkeypatch
):
    d, ref = project
    monkeypatch.setenv("FAKE_CLI_MODE", "stall")
    monkeypatch.setattr(R, "RENDER_TIMEOUT_S", 10.0)
    started = time.monotonic()
    error = failure(ref, d)

    assert time.monotonic() - started < 40
    assert error["code"] == "timeout"
    assert error["retryable"] is True
    assert error["details"] == {"timeout_s": 10.0, "step": "render"}
    # The renderer was stalled in its export, with its scratch files in ours.
    given = fake_cli()
    assert Path(given["out"]).is_relative_to(private_tempdir)
    assert not Path(given["out"]).exists()
    # ...and it was killed with kct, not left running.
    deadline = time.monotonic() + 5
    while _alive(given["pid"]) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(given["pid"])


@pytest.mark.parametrize("name, session_kwargs, backend_kwargs", connection_cases(None))
def test_connection_errors(project, name, session_kwargs, backend_kwargs):
    d, ref = project
    session_kwargs = dict(session_kwargs)
    backend_kwargs = {"open_boards": [[ref]], **backend_kwargs}
    backend = RenderFake(ref, **backend_kwargs)
    r, data = render_board(make_session(backend, **session_kwargs))

    assert data is None
    assert r["error"]["code"] in CODES
    assert r["error"]["code"] == name
