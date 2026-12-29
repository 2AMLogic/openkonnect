"""MCP level: the server lists its tools and answers over the protocol."""

from __future__ import annotations

import json

import anyio
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.server import build_server

from .conftest import EditorFake, FakeBackend, board_ref, make_session


def _call(session, tool: str):
    async def go():
        server = build_server(session)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool(tool, {})
            return tools, result

    return anyio.run(go)


def test_tool_list():
    tools, _ = _call(make_session(sockets=[], running=False), "session_status")
    by_name = {t.name: t for t in tools.tools}
    assert sorted(by_name) == [
        "board_outline",
        "board_summary",
        "compare_with_disk",
        "design_rules",
        "fab_cost_estimate",
        "footprint_pads",
        "get_selection",
        "layers_and_stackup",
        "list_copper",
        "list_footprints",
        "list_instances",
        "list_nets",
        "list_zones",
        "mistake_scan",
        "placement_report",
        "quick_check",
        "render_board",
        "run_kct_handoff",
        "save_before_external_write",
        "select_instance",
        "session_status",
        "show_findings",
        "signoff_check",
        "snapshot_board",
        "sync_from_disk",
        "view_state",
    ]
    for name in (
        "board_outline",
        "board_summary",
        "session_status",
        "compare_with_disk",
        "design_rules",
        "fab_cost_estimate",
        "footprint_pads",
        "get_selection",
        "layers_and_stackup",
        "list_copper",
        "list_footprints",
        "list_instances",
        "list_nets",
        "list_zones",
        "mistake_scan",
        "placement_report",
        "quick_check",
        "render_board",
        "view_state",
    ):
        assert by_name[name].annotations.readOnlyHint is True
    # show_findings changes only the editor selection: not read-only, not destructive.
    assert by_name["show_findings"].annotations.readOnlyHint is False
    assert by_name["show_findings"].annotations.destructiveHint is False
    assert by_name["select_instance"].annotations.readOnlyHint is False
    assert by_name["select_instance"].annotations.destructiveHint is False
    for name in ("save_before_external_write", "sync_from_disk", "run_kct_handoff"):
        assert by_name[name].annotations.readOnlyHint is False
    # signoff_check saves the board first, as save_before_external_write does.
    assert by_name["signoff_check"].annotations.readOnlyHint is False
    assert by_name["signoff_check"].annotations.destructiveHint is False
    # snapshot_board writes new files: not read-only, not destructive.
    assert by_name["snapshot_board"].annotations.readOnlyHint is False
    assert by_name["snapshot_board"].annotations.destructiveHint is False
    assert by_name["sync_from_disk"].annotations.destructiveHint is True
    for t in tools.tools:
        assert t.description


def test_session_status_over_mcp_when_kicad_absent():
    _, result = _call(make_session(sockets=[], running=False), "session_status")
    assert result.isError is False
    payload = result.structuredContent
    assert payload["ok"] is True
    assert payload["kicad_running"] is False
    assert json.loads(result.content[0].text) == payload


def test_board_summary_over_mcp():
    backend = FakeBackend(open_boards=[[board_ref()]])
    _, result = _call(make_session(backend), "board_summary")
    assert result.isError is False
    assert result.structuredContent["counts"]["footprints"] == 3


def test_board_summary_error_over_mcp():
    _, result = _call(make_session(sockets=[], running=True, api_cfg=False), "board_summary")
    assert result.isError is True
    assert result.structuredContent["error"]["code"] == "ipc_disabled"


def test_layers_and_stackup_over_mcp():
    # called with {} args: the tool takes no inputs (LAY-07)
    _, result = _call(make_session(EditorFake()), "layers_and_stackup")
    assert result.isError is False
    payload = result.structuredContent
    assert payload["ok"] is True
    assert payload["copper_layers"] == 2
    assert payload["total_thickness_mm"] == 1.58


def test_layers_and_stackup_schema_has_no_inputs():
    server = build_server(make_session(EditorFake()))

    async def go():
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            tools = await client.list_tools()
            return {t.name: t for t in tools.tools}

    by_name = anyio.run(go)
    schema = by_name["layers_and_stackup"].inputSchema
    assert not schema.get("properties") and not schema.get("required")


def test_view_state_over_mcp():
    tools, result = _call(make_session(EditorFake()), "view_state")
    schema = next(t for t in tools.tools if t.name == "view_state").inputSchema
    assert not schema.get("properties") and not schema.get("required")
    assert result.isError is False
    assert result.structuredContent["active_layer"] == {"name": "F.Cu", "user_name": "F.Cu"}


def test_show_findings_over_mcp_accepts_a_kct_json_object():
    from kicad_tools.findings import Finding

    from .conftest import EditorFake

    f = Finding(rule_id="courtyard_missing", severity="warning", message="", refs=["R2"])
    payload = {
        "schema_version": f.to_dict()["schema_version"],
        "findings": [f.to_dict()],
        # a real payload carries the command's legacy keys alongside findings
        "violations": [{"deliberately": "not a finding"}],
    }
    fake = EditorFake()

    async def go():
        server = build_server(make_session(fake))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool(
                "show_findings", {"findings": payload, "mode": "both", "focus": 0}
            )

    result = anyio.run(go)
    assert result.isError is False, result.content
    payload = result.structuredContent
    assert payload["selection"]["footprints"] == ["R2"]
    assert [u["part"] for u in payload["unsupported"]] == ["highlight"]


def test_list_footprints_over_mcp():
    from .conftest import EditorFake

    _, result = _call(make_session(EditorFake()), "list_footprints")
    assert result.isError is False
    assert [f["ref"] for f in result.structuredContent["footprints"]] == ["R1", "R2", "R3"]


def _call_with(session, tool: str, arguments: dict):
    async def go():
        server = build_server(session)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.call_tool(tool, arguments)

    return anyio.run(go)


def test_list_footprints_over_mcp_treats_empty_refs_as_omitted():
    omitted = _call_with(make_session(EditorFake()), "list_footprints", {})
    assert omitted.isError is False
    assert omitted.structuredContent["count"] == 3
    assert "refs_not_on_board" not in omitted.structuredContent
    for arguments in ({"refs": None}, {"refs": []}, {"refs": ""}):
        result = _call_with(make_session(EditorFake()), "list_footprints", arguments)
        assert result.isError is False, (arguments, result.content)
        # meta carries per-call timing, so compare the rest of the payload
        got = {k: v for k, v in result.structuredContent.items() if k != "meta"}
        want = {k: v for k, v in omitted.structuredContent.items() if k != "meta"}
        assert got == want, arguments
        assert result.structuredContent["filters"]["refs"] is None


def test_list_footprints_over_mcp_keeps_explicit_refs_and_validation():
    result = _call_with(make_session(EditorFake()), "list_footprints", {"refs": ["U9"]})
    assert result.isError is False
    assert result.structuredContent["count"] == 0
    assert result.structuredContent["refs_not_on_board"] == ["U9"]
    # the schema admits the empty string only, not other scalar strings or malformed input
    for bad in ("R1", 7, [1]):
        result = _call_with(make_session(EditorFake()), "list_footprints", {"refs": bad})
        assert result.isError is True, bad
