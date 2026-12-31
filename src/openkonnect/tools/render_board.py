"""LAY-18 ``render_board``: a PNG of the open board, unsaved changes included.

openkonnect captures the board and kicad-tools draws it. The SES-11 capture and
:func:`~openkonnect.tools.snapshot_board.write_snapshot` put the editor's text
and the project files into a temporary directory, and ``kct`` renders that
snapshot outside the session lock. The image is returned inline and the whole
directory, the renderer's scratch files included (``TMPDIR`` points into it), is
removed on every path. Nothing here saves, reverts or selects in the editor.

kicad-tools 0.29.0 has two renderers, and they do not combine:

* ``kct screenshot`` plots chosen layers through ``kicad-cli`` (and CairoSVG).
* ``kct board-view`` draws a window of the board, with one net highlighted, using
  matplotlib. It always draws every copper layer and takes no layer selection.

So ``layers`` goes to the first, ``area`` and ``highlight_nets`` to the second,
and a request for both is refused. ``kct screenshot`` reports success for a
layer name ``kicad-cli`` does not know, so layers are checked against the
board's enabled layers before anything is rendered.
"""

from __future__ import annotations

import functools
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Any

from .. import errors as E
from ..board_state import read_bytes, sha256_bytes
from ..errors import ErrorCode, OpenKonnectError
from ..kct import CommandResult, Runner, default_runner, find_kct
from ..session import Session
from .common import (
    frame_offset,
    mm,
    open_boards_or_fail,
    parse_box,
    require_box_frame,
    str_list,
)
from .snapshot_board import BoardCapture, Snapshot, capture_board, write_snapshot

DESCRIPTION = (
    "Return a PNG image of the board open in KiCad, unsaved changes included, with the ID of "
    "the snapshot it was rendered from. Nothing is saved and no file is kept. Two renderers "
    "that do not combine: (1) the default, or layers: a plot of the layers given by canonical "
    "name (each must be enabled on the board; default F.Cu, B.Cu, Edge.Cuts, both silkscreens "
    "and both masks), needs kicad-cli; (2) area and/or highlight_nets: a drawing of every "
    "copper layer, pads, outline and reference designators (no silkscreen or mask), so layers "
    "cannot be given with them. highlight_nets takes exactly one net name. area is "
    "{x0_mm, y0_mm, x1_mm, y1_mm, frame: 'file'|'board'}, at least 0.5 mm on each side; "
    "without it highlight_nets draws the whole board. format: 'png' only. The render is "
    "bounded by meta.render_timeout_s."
)

#: Bound on all the ``kct`` runs of one call together, in seconds. Reported in ``meta``.
RENDER_TIMEOUT_S = 90.0

FORMATS = ("png",)
#: The smallest window side ``kct board-view`` draws.
MIN_AREA_SIDE_MM = 0.5
#: Larger than any KiCad page, and small enough to stay a plain decimal in argv.
MAX_COORD_MM = 10_000.0

_AREA_KEYS = frozenset({"x0_mm", "y0_mm", "x1_mm", "y1_mm", "frame"})
_OUTPUT_TAIL = 4000
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_PNG_TRAILER = b"\x00\x00\x00\x00IEND\xaeB`\x82"

#: What ``kct`` prints when a renderer cannot run for want of ``kicad-cli``.
_NO_KICAD_CLI = "kicad-cli not found"
#: What ``kct board-view`` prints for a net it cannot highlight.
_NO_SUCH_NET = "has no pads or copper"
#: What ``kct board-view`` prints for a window it cannot draw.
_BAD_WINDOW = ("Window is smaller than", "cannot be drawn in", "leaves too little room")

_VIEW_NOTE = (
    "Drawn by kct board-view: every copper layer, pads, vias, board outline, reference "
    "designators, missing connections and zone fills as stored in the board (stale until "
    "refilled). No silkscreen, mask or other layers."
)


@dataclass
class RenderRequest:
    """The arguments of one call, validated as far as they can be without KiCad."""

    layers: list[str] | None
    net: str | None
    area: dict[str, Any] | None

    @property
    def board_view(self) -> bool:
        return self.area is not None or self.net is not None


@dataclass
class _Captured:
    board: BoardCapture
    #: Edge.Cuts extents; read only for a board-view render.
    outline_nm: dict[str, int] | None


def _names(value: Any, argument: str, what: str) -> list[str] | None:
    """A list of names, deduped; None, ``""`` and ``[]`` all mean it was not given."""
    if value is None or value == "":
        return None
    message = f"{argument} must be a list of {what}."
    items = str_list(value, message=message, argument=argument)
    if any(not item or "\x00" in item for item in items):
        raise E.invalid_argument(message, argument=argument, **{argument: items})
    return list(dict.fromkeys(items)) or None


def _parse_area(area: Any) -> dict[str, Any] | None:
    box = parse_box(area, "area")
    if box is None:
        return None
    unknown = sorted(str(k) for k in set(area) - _AREA_KEYS)
    if unknown:
        raise E.invalid_argument(
            f"area has unknown key(s): {', '.join(unknown)}.",
            argument="area",
            unknown=unknown,
            allowed=sorted(_AREA_KEYS),
        )
    corners = [box[k] for k in ("x0_mm", "y0_mm", "x1_mm", "y1_mm")]
    if not all(math.isfinite(v) and abs(v) <= MAX_COORD_MM for v in corners):
        raise E.invalid_argument(
            f"area coordinates must be finite and within {MAX_COORD_MM:g} mm of zero.",
            argument="area",
        )
    if min(box["x1_mm"] - box["x0_mm"], box["y1_mm"] - box["y0_mm"]) < MIN_AREA_SIDE_MM:
        raise E.invalid_argument(
            f"area must be at least {MIN_AREA_SIDE_MM:g} mm on each side.",
            argument="area",
            area=box,
        )
    return box


def parse_request(
    layers: Any = None, highlight_nets: Any = None, area: Any = None, image_format: Any = None
) -> RenderRequest:
    """Validate the arguments and their combination. Touches nothing."""
    if image_format not in (None, "", *FORMATS):
        raise E.invalid_argument(
            f"format {image_format!r} is not supported: the renderers write PNG only.",
            argument="format",
            format=image_format,
            allowed=list(FORMATS),
        )
    wanted_layers = _names(layers, "layers", "canonical layer names")
    nets = _names(highlight_nets, "highlight_nets", "net names")
    box = _parse_area(area)
    if nets is not None and len(nets) > 1:
        raise E.invalid_argument(
            "highlight_nets takes one net: kct board-view highlights one net per image. "
            "Call once per net.",
            argument="highlight_nets",
            highlight_nets=nets,
        )
    if wanted_layers is not None and (nets is not None or box is not None):
        raise E.invalid_argument(
            "layers cannot be combined with area or highlight_nets: the renderer that draws a "
            "window or highlights a net draws every copper layer and takes no layer "
            "selection. Leave out layers, or leave out area and highlight_nets.",
            argument="layers",
            layers=wanted_layers,
        )
    return RenderRequest(layers=wanted_layers, net=nets[0] if nets else None, area=box)


def _capture(session: Session, request: RenderRequest) -> _Captured:
    """The SES-11 capture, with what the request must be checked against."""
    ref = open_boards_or_fail(session)[0]
    capture = capture_board(session, ref)
    if request.layers is not None:
        data = session.call(lambda b: b.layers_and_stackup(ref))
        enabled = [row["name"] for row in data["layers"]]
        unknown = [name for name in request.layers if name not in enabled]
        if unknown:
            raise E.invalid_argument(
                f"layers names {', '.join(unknown)}, which the open board does not have. Use "
                "canonical names of enabled layers.",
                argument="layers",
                unknown=unknown,
                enabled=enabled,
            )
    outline_nm = None
    if request.board_view:
        outline_nm = session.call(lambda b: b.outline(ref))["outline_nm"]
        require_box_frame(request.area, outline_nm, "area")
    return _Captured(capture, outline_nm)


def _timed_out() -> OpenKonnectError:
    return OpenKonnectError(
        ErrorCode.TIMEOUT,
        f"The renderer did not finish within {RENDER_TIMEOUT_S:g} s, so it was stopped and no "
        "image was produced. Retry, or render a smaller area or fewer layers.",
        details={"timeout_s": RENDER_TIMEOUT_S, "step": "render"},
    )


def _render_error(
    res: CommandResult, document: dict[str, Any], request: RenderRequest
) -> OpenKonnectError:
    """The C-3 error for a ``kct`` run that did not succeed."""
    reported = str(document.get("error") or "")
    if _NO_KICAD_CLI in reported:
        return OpenKonnectError(
            ErrorCode.KICAD_CLI_MISSING,
            "This render needs kicad-cli, which kicad-tools could not find or run. Install "
            "KiCad 10 or put kicad-cli on the server's PATH. area and highlight_nets use a "
            "renderer that does not need it.",
            details={"kct_error": reported},
        )
    if request.net is not None and _NO_SUCH_NET in reported:
        return E.invalid_argument(
            f"highlight_nets: {reported}", argument="highlight_nets", highlight_nets=[request.net]
        )
    if request.area is not None and any(mark in reported for mark in _BAD_WINDOW):
        return E.invalid_argument(f"area: {reported}", argument="area", area=request.area)
    why = reported or res.stderr.strip()[-500:] or "it gave no readable report"
    return E.kicad_tools_failed(
        f"kicad-tools could not render the board: {why}",
        exit_code=res.returncode,
        stdout_tail=res.stdout[-_OUTPUT_TAIL:],
        stderr_tail=res.stderr[-_OUTPUT_TAIL:],
    )


class _Kct:
    """Runs ``kct`` in the render's directory, all runs under one deadline."""

    def __init__(
        self, request: RenderRequest, directory: str, runner: Runner | None, kct: str | None
    ) -> None:
        self.request = request
        self.directory = directory
        self.path = kct or find_kct()
        if self.path is None:
            raise E.kicad_tools_failed(
                "The kct executable (kicad-tools) was not found. Install openkonnect with its "
                "dependencies."
            )
        if runner is None:
            scratch = os.path.join(directory, "scratch")
            os.mkdir(scratch)
            env = {name: scratch for name in ("TMPDIR", "TEMP", "TMP")}
            runner = functools.partial(default_runner, env=env)
        self.runner = runner
        self.deadline = time.monotonic() + RENDER_TIMEOUT_S

    def __call__(self, *args: str) -> dict[str, Any]:
        """Run one ``kct`` render command and return its JSON report of success."""
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _timed_out()
        argv = [self.path, *args, "--format", "json"]
        try:
            res = self.runner(argv, remaining, self.directory)
        except Exception as e:  # noqa: BLE001 - reported as a kct failure
            raise E.kicad_tools_failed(
                "kct could not be run.", exception=f"{type(e).__name__}: {e}"
            ) from None
        if res.timed_out:
            raise _timed_out()
        try:
            document = json.loads(res.stdout)
        except ValueError:
            document = None
        if not isinstance(document, dict):
            document = {}
        if res.returncode != 0 or document.get("success") is not True:
            raise _render_error(res, document, self.request)
        return document


def _read_png(path: str) -> tuple[bytes, int, int]:
    """The image and its size, or ``kicad_tools_failed`` if it is absent or unusable."""
    try:
        data = read_bytes(path)
    except OSError as e:
        raise E.kicad_tools_failed(
            "The rendered image could not be read.", exception=str(e)
        ) from None
    if data is None:
        raise E.kicad_tools_failed("kct reported success but wrote no image.")
    width = height = 0
    if data.startswith(_PNG_HEADER) and data[12:16] == b"IHDR" and data.endswith(_PNG_TRAILER):
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
    if not width or not height:
        raise E.kicad_tools_failed(
            "kct wrote a file that is not a complete PNG image.", size=len(data)
        )
    return data, width, height


def _file_window(area: dict[str, Any], outline_nm: dict[str, int] | None) -> list[float]:
    """``area`` as ``[x0, y0, x1, y1]`` in the ``file`` frame."""
    dx = dy = 0.0
    if area["frame"] == "board":
        assert outline_nm is not None  # require_box_frame
        dx, dy = mm(outline_nm["x0_nm"]), mm(outline_nm["y0_nm"])
    return [area["x0_mm"] + dx, area["y0_mm"] + dy, area["x1_mm"] + dx, area["y1_mm"] + dy]


def _draw_view(run: _Kct, captured: _Captured, snapshot: Snapshot, image: str) -> dict[str, Any]:
    """``kct board-view`` of a window. Returns the ``render`` record."""
    request = run.request
    if request.area is not None:
        window = _file_window(request.area, captured.outline_nm)
    else:
        # The whole board: kct says which window its overview draws, and the
        # crop of that window is the view that takes a net to highlight.
        overview = os.path.join(run.directory, "overview.png")
        report = run("board-view", "overview", snapshot.path, "--absolute", "-o", overview)
        window = _window(report)
    extra = [] if request.net is None else [f"--net={request.net}"]
    report = run(
        "board-view",
        "crop",
        snapshot.path,
        *(f"{v:.6f}" for v in window),
        "--absolute",
        "--zones",
        "-o",
        image,
        *extra,
    )
    drawn = _window(report)
    if report.get("net") != request.net:
        raise E.kicad_tools_failed(
            "kct did not highlight the net it was asked to.",
            requested=request.net,
            reported=report.get("net"),
        )
    return {
        "renderer": "kct board-view",
        "layers": None,
        "highlighted_net": request.net,
        "window": dict(zip(("x0_mm", "y0_mm", "x1_mm", "y1_mm"), drawn, strict=True))
        | {"frame": "file"},
        "note": _VIEW_NOTE,
    }


def _window(report: dict[str, Any]) -> list[float]:
    window = report.get("window_mm")
    if (
        not isinstance(window, list)
        or len(window) != 4
        or not all(isinstance(v, (int, float)) for v in window)
    ):
        raise E.kicad_tools_failed("kct did not report the window it drew.", window_mm=window)
    return window


def _render(
    captured: _Captured, request: RenderRequest, runner: Runner | None, kct: str | None
) -> tuple[dict[str, Any], bytes]:
    """Snapshot, render and read the image back, leaving no file behind."""
    with tempfile.TemporaryDirectory(prefix="openkonnect-render-") as directory:
        try:
            snapshot = write_snapshot(captured.board, directory)
        except OpenKonnectError as err:
            if err.code is not ErrorCode.INVALID_ARGUMENT:
                raise
            # write_snapshot blames output_dir, which is not an argument here.
            raise OpenKonnectError(
                ErrorCode.INTERNAL,
                "The snapshot could not be written to a temporary directory. See details.",
                details={"exception": err.details.get("exception")},
            ) from None
        run = _Kct(request, directory, runner, kct)
        image = os.path.join(directory, "render.png")
        if request.board_view:
            render = _draw_view(run, captured, snapshot, image)
        else:
            extra = [] if request.layers is None else [f"--layers={','.join(request.layers)}"]
            report = run("screenshot", snapshot.path, "-o", image, *extra)
            render = {
                "renderer": "kct screenshot",
                "layers": report.get("layers_rendered"),
                "highlighted_net": None,
                "window": None,
            }
        data, width, height = _read_png(image)

    record: dict[str, Any] = {
        "source": "snapshot",
        "snapshot": {
            "id": snapshot.id,
            "time": captured.board.time.isoformat(timespec="milliseconds"),
            "sha256": snapshot.sha256,
            "size": snapshot.size,
        },
        "image": {
            "mime_type": "image/png",
            "width_px": width,
            "height_px": height,
            "size": len(data),
            "sha256": sha256_bytes(data),
        },
        "render": render,
        "project_files": {
            "copied": [c["source"] for c in snapshot.copied],
            "missing": snapshot.missing,
        },
    }
    if request.board_view:
        record["frame_offset"] = frame_offset(captured.outline_nm)
    return record, data


def render_board(
    session: Session,
    layers: Any = None,
    highlight_nets: Any = None,
    area: Any = None,
    image_format: Any = None,
    *,
    runner: Runner | None = None,
    kct: str | None = None,
) -> tuple[dict[str, Any], bytes | None]:
    """Run LAY-18. Returns the result envelope and, on success, the PNG.

    ``runner`` replaces the real subprocess runner, which also keeps the
    renderer's scratch files inside the temporary directory.
    """
    started = time.monotonic()
    ipc_meta: dict[str, Any] = session.config.as_meta()
    record: dict[str, Any] = {}

    def done(error: dict[str, Any] | None = None) -> dict[str, Any]:
        head = {"ok": True} if error is None else {"ok": False, "error": error}
        meta = {
            **ipc_meta,
            "render_timeout_s": RENDER_TIMEOUT_S,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }
        return {**head, **record, "meta": meta}

    try:
        # Refuse a bad argument before touching KiCad.
        request = parse_request(layers, highlight_nets, area, image_format)
        r = session.run_tool(lambda s: {"captured": _capture(s, request)})
        ipc_meta = r["meta"]
        if not r["ok"]:
            return done(r["error"]), None
        captured: _Captured = r["captured"]
        board = captured.board
        record.update(
            board={"path": board.board_path, "project_dir": board.project_dir},
            saved_file={
                "path": board.board_path,
                "exists": board.saved_sha256 is not None,
                "sha256": board.saved_sha256,
            },
            differs=board.differs,
            comparison=board.comparison,
            differs_note=board.differs_note,
        )
        rendered, data = _render(captured, request, runner, kct)
        record.update(rendered)
    except OpenKonnectError as err:
        return done(err.to_dict()), None
    except Exception as exc:  # never leak a raw exception to the client
        return (
            done(
                OpenKonnectError(
                    ErrorCode.INTERNAL,
                    "openkonnect hit an unexpected error. Retry; if it persists, report it "
                    "with these details.",
                    details={"exception": type(exc).__name__, "exception_message": str(exc)},
                ).to_dict()
            ),
            None,
        )
    return done(), data
