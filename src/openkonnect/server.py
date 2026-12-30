"""The MCP server.

Read-only: ``session_status`` (SES-01), ``list_instances`` (SES-02) and ``board_summary`` (LAY-01).
``select_instance`` (SES-03) changes only which instance the server talks to.
File sync (#4): ``save_before_external_write`` (SES-04), ``sync_from_disk``
(SES-05) and ``run_kct_handoff`` (SES-06).
Selection and findings (#5): ``get_selection`` (SES-08, read-only) and
``show_findings`` (SES-09, changes only the editor selection).
``list_nets`` (LAY-04), ``list_copper`` (LAY-05), ``list_zones`` (LAY-06),
``layers_and_stackup`` (LAY-07), ``footprint_pads`` (LAY-03),
``board_outline`` (LAY-08) and ``view_state`` (SES-16, read half), read-only.
``design_rules`` (LAY-09), read-only, from the saved project files.
``snapshot_board`` (SES-11) writes new files only: the editor and the saved
board are untouched. ``compare_with_disk`` (SES-12) and ``render_board``
(LAY-18) are read-only and remove their temporary files. On a temporary
snapshot of the open board, ``quick_check`` (REV-01) reports design-rule
findings, ``placement_report`` (PLC-01) checks placement conflicts and bypass
capacitor distances, ``mistake_scan`` (REV-04) finds common design mistakes,
and ``fab_cost_estimate`` (MFG-04, partly built) estimates fabrication cost.
``signoff_check`` (REV-02) applies SES-04 to the first open board, then checks
its saved bytes with ``kct`` and ``kicad-cli`` in a private project copy.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BeforeValidator, WithJsonSchema

from . import __version__
from .session import Session
from .tools import board_outline as board_outline_mod
from .tools import board_summary as board_summary_mod
from .tools import compare_with_disk as compare_mod
from .tools import design_rules as design_rules_mod
from .tools import fab_cost_estimate as cost_mod
from .tools import footprint_pads as footprint_pads_mod
from .tools import get_selection as get_selection_mod
from .tools import layers_and_stackup as layers_and_stackup_mod
from .tools import list_copper as list_copper_mod
from .tools import list_footprints as list_footprints_mod
from .tools import list_instances as list_instances_mod
from .tools import list_nets as list_nets_mod
from .tools import list_zones as list_zones_mod
from .tools import mistake_scan as mistake_scan_mod
from .tools import placement_report as placement_mod
from .tools import quick_check as quick_check_mod
from .tools import render_board as render_mod
from .tools import run_kct_handoff as handoff_mod
from .tools import save_before_external_write as save_mod
from .tools import select_instance as select_instance_mod
from .tools import session_status as session_status_mod
from .tools import show_findings as show_findings_mod
from .tools import signoff_check as signoff_mod
from .tools import snapshot_board as snapshot_mod
from .tools import sync_from_disk as sync_mod
from .tools import view_state as view_state_mod

INSTRUCTIONS = (
    "openkonnect drives a running KiCad 10 through its IPC API. Call session_status "
    "first to see whether KiCad is reachable and what is open. Failures are "
    "structured: error.code, error.message (what to do), error.retryable, "
    "error.details. Every call is time-bounded; see meta.timeout_s."
)

_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
#: Saving writes the board file but never loses editor state.
_SAVES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
#: Changes only the editor selection: no document change, nothing lost.
_SELECTS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
#: Changes only which instance the server talks to: nothing in KiCad changes.
_CHOOSES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
#: Writes new files and nothing else: no document change, nothing overwritten.
_SNAPSHOTS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
#: Changes nothing; with online_pricing, kct may contact LCSC.
_ESTIMATES = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
#: Reloading can discard unsaved editor state (only with discard_unsaved).
_RELOADS = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


#: ``compare_with_disk``'s ``kinds``. The schema advertises the list; any value is
#: let through so that a malformed one is ``invalid_argument`` (SES-12).
_DiffKinds = Annotated[
    Any,
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "array", "items": {"type": "string", "enum": list(compare_mod.KINDS)}},
                {"type": "null"},
            ]
        }
    ),
]


#: ``render_board``'s arguments. As for ``_DiffKinds``, the schema says what is
#: accepted and any value is let through, to be refused as ``invalid_argument``.
_RenderNames = Annotated[
    Any,
    WithJsonSchema({"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]}),
]
_RenderArea = Annotated[
    Any,
    WithJsonSchema(
        {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {
                        "x0_mm": {"type": "number"},
                        "y0_mm": {"type": "number"},
                        "x1_mm": {"type": "number"},
                        "y1_mm": {"type": "number"},
                        "frame": {"type": "string", "enum": ["file", "board"]},
                    },
                    "required": ["x0_mm", "y0_mm", "x1_mm", "y1_mm", "frame"],
                    "additionalProperties": False,
                },
                {"type": "null"},
            ]
        }
    ),
]
_RenderFormat = Annotated[
    Any, WithJsonSchema({"type": "string", "enum": list(render_mod.FORMATS), "default": "png"})
]


_PlacementScope = Annotated[
    Any,
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string", "enum": ["board", "selection"]},
                {"type": "array", "items": {"type": "string"}},
            ]
        }
    ),
]


#: ``quick_check``'s ``only`` and ``mistake_scan``'s ``categories``, passed through
#: for the same reason.
_CheckNames = Annotated[
    Any,
    WithJsonSchema({"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]}),
]

#: ``quick_check``'s and ``signoff_check``'s ``mfr``. FastMCP JSON-decodes a
#: string argument unless its type is exactly ``str``, which would turn the
#: profile name "null" into "no profile". JSON null becomes "", which the tool
#: reads as absent.
_ProfileName = Annotated[
    str,
    BeforeValidator(lambda v: "" if v is None else v),
    WithJsonSchema({"anyOf": [{"type": "string"}, {"type": "null"}]}),
]


#: ``fab_cost_estimate``'s arguments, for the schema only: the tool gets them as
#: sent, see ``_Server``.
_Quantity = Annotated[
    Any,
    WithJsonSchema({"type": "integer", "minimum": 1, "default": cost_mod.DEFAULT_QUANTITY}),
]
_Manufacturer = Annotated[
    Any,
    WithJsonSchema(
        {"type": "string", "enum": list(cost_mod.MANUFACTURERS), "default": cost_mod.DEFAULT_MFR}
    ),
]
_OnlinePricing = Annotated[Any, WithJsonSchema({"type": "boolean", "default": False})]


class _Server(FastMCP):
    """FastMCP, except that a tool in ``as_sent`` gets its arguments exactly as sent.

    FastMCP drops arguments a tool does not declare and converts the declared
    ones, so such a tool could not refuse either.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.as_sent: dict[str, Callable[[dict[str, Any]], Awaitable[CallToolResult]]] = {}
        super().__init__(*args, **kwargs)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        handler = self.as_sent.get(name)
        if handler is None:
            return await super().call_tool(name, arguments)
        return await handler(arguments)


def _to_result(payload: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, indent=2, default=str))],
        structuredContent=payload,
        isError=not payload.get("ok", False),
    )


def build_server(session: Session | None = None) -> FastMCP:
    session = session or Session()
    mcp = _Server("openkonnect", instructions=INSTRUCTIONS)
    mcp._mcp_server.version = __version__

    async def run(body: Callable[[Session], dict[str, Any]]) -> CallToolResult:
        payload = await anyio.to_thread.run_sync(
            lambda: session.run_tool(body), abandon_on_cancel=True
        )
        return _to_result(payload)

    def tool(
        description: str, annotations: ToolAnnotations
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return mcp.tool(description=description, annotations=annotations, structured_output=False)

    @tool(session_status_mod.DESCRIPTION, _READ_ONLY)
    async def session_status() -> CallToolResult:
        return await run(session_status_mod.session_status)

    @tool(list_instances_mod.DESCRIPTION, _READ_ONLY)
    async def list_instances(socket: str | None = None) -> CallToolResult:
        # Not wrapped in run_tool: each socket is bounded by timeout_s on its own.
        payload = await anyio.to_thread.run_sync(
            lambda: list_instances_mod.list_instances(session, socket),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(select_instance_mod.DESCRIPTION, _CHOOSES)
    async def select_instance(
        endpoint: str | None = None,
        board_path: str | None = None,
    ) -> CallToolResult:
        # Not wrapped in run_tool: each socket is bounded by timeout_s on its own.
        payload = await anyio.to_thread.run_sync(
            lambda: select_instance_mod.select_instance(session, endpoint, board_path),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(board_summary_mod.DESCRIPTION, _READ_ONLY)
    async def board_summary() -> CallToolResult:
        return await run(board_summary_mod.board_summary)

    @tool(list_footprints_mod.DESCRIPTION, _READ_ONLY)
    async def list_footprints(
        refs: list[str] | Literal[""] | None = None,
        side: str | None = None,
        box: dict[str, Any] | None = None,
        selected_only: bool = False,
    ) -> CallToolResult:
        return await run(
            lambda s: list_footprints_mod.list_footprints(s, refs, side, box, selected_only)
        )

    @tool(footprint_pads_mod.DESCRIPTION, _READ_ONLY)
    async def footprint_pads(refs: list[str]) -> CallToolResult:
        return await run(lambda s: footprint_pads_mod.footprint_pads(s, refs))

    @tool(get_selection_mod.DESCRIPTION, _READ_ONLY)
    async def get_selection(
        kinds: list[str] | None = None,
        include_geometry: bool = False,
    ) -> CallToolResult:
        return await run(lambda s: get_selection_mod.get_selection(s, kinds, include_geometry))

    @tool(list_nets_mod.DESCRIPTION, _READ_ONLY)
    async def list_nets(
        pattern: str | None = None,
        net_class: str | None = None,
        include_items: bool = False,
    ) -> CallToolResult:
        return await run(lambda s: list_nets_mod.list_nets(s, pattern, net_class, include_items))

    @tool(board_outline_mod.DESCRIPTION, _READ_ONLY)
    async def board_outline() -> CallToolResult:
        return await run(board_outline_mod.board_outline)

    @tool(list_copper_mod.DESCRIPTION, _READ_ONLY)
    async def list_copper(
        net: str | None = None,
        layer: str | None = None,
        box: dict[str, Any] | None = None,
        locked_only: bool = False,
    ) -> CallToolResult:
        return await run(lambda s: list_copper_mod.list_copper(s, net, layer, box, locked_only))

    @tool(list_zones_mod.DESCRIPTION, _READ_ONLY)
    async def list_zones(
        net: str | None = None,
        layer: str | None = None,
    ) -> CallToolResult:
        return await run(lambda s: list_zones_mod.list_zones(s, net, layer))

    @tool(layers_and_stackup_mod.DESCRIPTION, _READ_ONLY)
    async def layers_and_stackup() -> CallToolResult:
        return await run(lambda s: layers_and_stackup_mod.layers_and_stackup(s))

    @tool(view_state_mod.DESCRIPTION, _READ_ONLY)
    async def view_state() -> CallToolResult:
        return await run(view_state_mod.view_state)

    @tool(design_rules_mod.DESCRIPTION, _READ_ONLY)
    async def design_rules(
        net_class: str | None = None,
        rule: str | None = None,
    ) -> CallToolResult:
        return await run(lambda s: design_rules_mod.design_rules(s, net_class, rule))

    @tool(show_findings_mod.DESCRIPTION, _SELECTS)
    async def show_findings(
        findings: list[Any] | dict[str, Any] | str,
        mode: str = "select",
        focus: int | str = "all",
        zoom: bool = False,
    ) -> CallToolResult:
        return await run(lambda s: show_findings_mod.show_findings(s, findings, mode, focus, zoom))

    @tool(save_mod.DESCRIPTION, _SAVES)
    async def save_before_external_write(
        documents: str | list[str] | None = None,
        allow_save: bool = False,
        schematic_unverified_ok: bool = False,
    ) -> CallToolResult:
        return await run(
            lambda s: save_mod.save_before_external_write(
                s, documents, allow_save, schematic_unverified_ok
            )
        )

    @tool(sync_mod.DESCRIPTION, _RELOADS)
    async def sync_from_disk(
        documents: str | list[str] | None = None,
        discard_unsaved: bool = False,
        expected_hash: str | None = None,
        editor_hash: str | None = None,
    ) -> CallToolResult:
        return await run(
            lambda s: sync_mod.sync_from_disk(
                s, documents, discard_unsaved, expected_hash, editor_hash
            )
        )

    @tool(snapshot_mod.DESCRIPTION, _SNAPSHOTS)
    async def snapshot_board(output_dir: str | None = None) -> CallToolResult:
        # Not wrapped in run_tool: the capture is bounded by it inside, and the
        # kct load check by its own timeout with the session lock free.
        payload = await anyio.to_thread.run_sync(
            lambda: snapshot_mod.snapshot_board(session, output_dir),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(compare_mod.DESCRIPTION, _READ_ONLY)
    async def compare_with_disk(kinds: _DiffKinds = None) -> CallToolResult:
        # Not wrapped in run_tool: the capture is bounded by it inside, and
        # kct pcb diff by its own timeout with the session lock free.
        payload = await anyio.to_thread.run_sync(
            lambda: compare_mod.compare_with_disk(session, kinds),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(placement_mod.DESCRIPTION, _READ_ONLY)
    async def placement_report(
        scope: _PlacementScope = "board",
    ) -> CallToolResult:
        payload = await anyio.to_thread.run_sync(
            lambda: placement_mod.placement_report(session, scope), abandon_on_cancel=True
        )
        return _to_result(payload)

    @tool(quick_check_mod.DESCRIPTION, _READ_ONLY)
    async def quick_check(mfr: _ProfileName = "", only: _CheckNames = None) -> CallToolResult:
        # Not wrapped in run_tool: the capture is bounded by it inside, and
        # kct check by its own timeout with the session lock free.
        payload = await anyio.to_thread.run_sync(
            lambda: quick_check_mod.quick_check(session, mfr, only),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(signoff_mod.DESCRIPTION, _SAVES)
    async def signoff_check(mfr: _ProfileName = "", allow_save: bool = False) -> CallToolResult:
        # Not wrapped in run_tool: the save is bounded by it inside, and each
        # engine by its own timeout with the session lock free.
        payload = await anyio.to_thread.run_sync(
            lambda: signoff_mod.signoff_check(session, mfr, allow_save),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(mistake_scan_mod.DESCRIPTION, _READ_ONLY)
    async def mistake_scan(categories: _CheckNames = None) -> CallToolResult:
        # Not wrapped in run_tool: the capture is bounded by it inside, and
        # kct detect-mistakes by its own timeout with the session lock free.
        payload = await anyio.to_thread.run_sync(
            lambda: mistake_scan_mod.mistake_scan(session, categories),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    async def estimate(arguments: dict[str, Any]) -> CallToolResult:
        # Not wrapped in run_tool: the capture is bounded by it inside, and
        # kct estimate cost by its own timeout with the session lock free.
        payload = await anyio.to_thread.run_sync(
            lambda: cost_mod.fab_cost_estimate(session, arguments),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    @tool(cost_mod.DESCRIPTION, _ESTIMATES)
    async def fab_cost_estimate(
        quantity: _Quantity = cost_mod.DEFAULT_QUANTITY,
        mfr: _Manufacturer = cost_mod.DEFAULT_MFR,
        online_pricing: _OnlinePricing = False,
    ) -> CallToolResult:
        return await estimate({"quantity": quantity, "mfr": mfr, "online_pricing": online_pricing})

    mcp.as_sent["fab_cost_estimate"] = estimate

    @tool(render_mod.DESCRIPTION, _READ_ONLY)
    async def render_board(
        layers: _RenderNames = None,
        highlight_nets: _RenderNames = None,
        area: _RenderArea = None,
        format: _RenderFormat = "png",
    ) -> CallToolResult:
        # Not wrapped in run_tool: the capture is bounded by it inside, and the
        # renderer by its own timeout with the session lock free.
        payload, png = await anyio.to_thread.run_sync(
            lambda: render_mod.render_board(session, layers, highlight_nets, area, format),
            abandon_on_cancel=True,
        )
        result = _to_result(payload)
        if png is not None:
            data = base64.b64encode(png).decode("ascii")
            result.content.append(ImageContent(type="image", data=data, mimeType="image/png"))
        return result

    @tool(handoff_mod.DESCRIPTION, _RELOADS)
    async def run_kct_handoff(
        command: list[str],
        documents: str | list[str] | None = None,
        allow_save: bool = False,
        discard_unsaved: bool = False,
        timeout_s: float = handoff_mod.DEFAULT_COMMAND_TIMEOUT_S,
    ) -> CallToolResult:
        # Not wrapped in run_tool: each IPC step is bounded on its own, the
        # command by timeout_s, and the session lock is free while kct runs.
        payload = await anyio.to_thread.run_sync(
            lambda: handoff_mod.run_kct_handoff(
                session, command, documents, allow_save, discard_unsaved, timeout_s
            ),
            abandon_on_cancel=True,
        )
        return _to_result(payload)

    return mcp
