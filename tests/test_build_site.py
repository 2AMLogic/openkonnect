"""Tests for the deterministic static site generator (``scripts/build_site.py``)."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import anyio
from mcp.shared.memory import create_connected_server_and_client_session

from openkonnect.errors import IPC_PREFERENCE
from openkonnect.server import build_server

from .conftest import make_session

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build_site.py"
SPEC = ROOT / "spec" / "capabilities.md"


def _load_builder():
    spec = importlib.util.spec_from_file_location("openkonnect_build_site", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _registered_mcp_tool_names() -> set[str]:
    async def go():
        server = build_server(make_session(sockets=[], running=False))
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return await client.list_tools()

    return {t.name for t in anyio.run(go).tools}


def test_build_site_includes_every_registered_mcp_tool_and_spec_entry(tmp_path: Path):
    builder = _load_builder()
    dist = tmp_path / "dist"
    summary = builder.build_site(dist)

    for rel in (
        "index.html",
        "404.html",
        "assets/styles.css",
        "assets/workbench.js",
        "assets/workbench-data.json",
        "assets/brand/2am.webp",
        "assets/brand/owl-hero.webp",
        "assets/brand/owl-hero-blink.webp",
    ):
        assert (dist / rel).is_file(), f"missing generated file: {rel}"

    data = json.loads((dist / "assets" / "workbench-data.json").read_text(encoding="utf-8"))
    index_html = (dist / "index.html").read_text(encoding="utf-8")

    # Every registered Phase 0 MCP tool must appear in live_tools, capabilities, traces & HTML.
    registered = _registered_mcp_tool_names()
    assert summary["live_tools"] == len(registered)
    introspected_names = {t["name"] for t in data["live_tools"]}
    assert introspected_names == registered

    live_cap_tools = {
        tool
        for cap in data["capabilities"]
        if cap["status"] == "live" and cap["status_label"] == "Live in Phase 0"
        for tool in cap["tools"]
    }
    assert live_cap_tools == registered

    trace_tools = {step["tool"] for trace in data["traces"] for step in trace["steps"]}
    assert registered <= trace_tools, (
        f"registered tools missing from interactive simulator traces: {registered - trace_tools}"
    )

    for tool_name in registered:
        assert tool_name in index_html, f"{tool_name} missing from generated index.html"

    # Every spec heading in spec/capabilities.md must be parsed with ipc-live / file-level class.
    expected_spec_ids = set(
        re.findall(r"^### ([A-Z]{3}-\d{2}) ", SPEC.read_text(encoding="utf-8"), flags=re.M)
    )
    parsed_ids = {c["id"] for c in data["capabilities"]}
    assert parsed_ids == expected_spec_ids
    assert {c["domain"] for c in data["capabilities"]} == {
        "SES",
        "SCH",
        "LAY",
        "PLC",
        "RTE",
        "REV",
        "MFG",
    }
    assert {c["boundary"] for c in data["capabilities"]} == {"ipc-live", "file-level"}


def test_traces_carry_authentic_openkonnect_envelopes(tmp_path: Path):
    builder = _load_builder()
    dist = tmp_path / "dist"
    builder.build_site(dist)
    data = json.loads((dist / "assets" / "workbench-data.json").read_text(encoding="utf-8"))

    assert len(data["traces"]) == 5
    seen_codes: set[str] = set()
    seen_ipc_disabled_probe = False
    seen_clean_handoff = False

    for trace in data["traces"]:
        assert trace["steps"], f"trace {trace['id']} has no steps"
        for step in trace["steps"]:
            resp = step["response"]
            assert isinstance(resp.get("ok"), bool)
            assert "timeout_s" in resp.get("meta", {})
            if not resp["ok"]:
                err = resp["error"]
                seen_codes.add(err["code"])
                assert isinstance(err["message"], str) and err["message"]
                assert isinstance(err["retryable"], bool)
            if step["tool"] == "session_status" and resp.get("state") == "ipc_disabled":
                seen_ipc_disabled_probe = True
                assert resp["reason"]["details"]["preference"] == IPC_PREFERENCE
            if (
                step["tool"] == "run_kct_handoff"
                and resp["ok"]
                and resp.get("final_state", {}).get("reloaded") is True
            ):
                seen_clean_handoff = True
                assert [s["step"] for s in resp["steps"]] == [1, 2, 3, 4, 5, 6, 7]

    assert {"kicad_not_running", "dirty_state_unknown", "document_dirty"} <= seen_codes
    assert seen_ipc_disabled_probe, "expected an ipc_disabled diagnostic trace step"
    assert seen_clean_handoff, "expected a clean 7-step run_kct_handoff reload trace step"


def test_build_site_is_byte_for_byte_deterministic(tmp_path: Path):
    dist_a = tmp_path / "a"
    dist_b = tmp_path / "b"
    r1 = subprocess.run(
        [sys.executable, str(SCRIPT), "--output", str(dist_a)],
        capture_output=True,
        text=True,
        check=False,
    )
    r2 = subprocess.run(
        [sys.executable, str(SCRIPT), "--output", str(dist_b)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr

    files_a = sorted(p.relative_to(dist_a) for p in dist_a.rglob("*") if p.is_file())
    files_b = sorted(p.relative_to(dist_b) for p in dist_b.rglob("*") if p.is_file())
    assert files_a == files_b
    for rel in files_a:
        assert (dist_a / rel).read_bytes() == (dist_b / rel).read_bytes(), (
            f"non-deterministic build output in {rel}"
        )


def test_brand_palette_cleanroom_notice_and_gitignore(tmp_path: Path):
    builder = _load_builder()
    dist = tmp_path / "dist"
    builder.build_site(dist)

    index_html = (dist / "index.html").read_text(encoding="utf-8")
    not_found_html = (dist / "404.html").read_text(encoding="utf-8")
    styles_css = (dist / "assets" / "styles.css").read_text(encoding="utf-8").lower()
    workbench_js = (dist / "assets" / "workbench.js").read_text(encoding="utf-8")

    for token in (
        "#0b0e13",
        "#10141b",
        "#161b24",
        "#232a36",
        "#8d97a5",
        "#c6cdd6",
        "#ffa028",
        "#cc7d1a",
        "#3ee0e8",
        "#2aa8b0",
        "#ff4d4d",
    ):
        assert token in styles_css, f"missing 2AM Logic palette token {token}"

    for url in (
        "https://2amlogic.com",
        "https://github.com/2AMLogic/openkonnect",
    ):
        assert url in index_html, f"missing required link {url}"

    for text_blob in (index_html, not_found_html, styles_css, workbench_js):
        assert "\u2014" not in text_blob, "forbidden em-dash in site output"

    for off_palette in ("#556173", "#d08728", "#ffffff"):
        assert off_palette not in workbench_js.lower(), (
            f"off-palette hex {off_palette} in workbench.js"
        )

    assert "not affiliated with, endorsed by, or derived from Konnect" in index_html
    assert "NO LATENCY" not in index_html.upper()
    assert "NO LATENCY" not in styles_css.upper()

    gitignore_text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "site/dist/" in gitignore_text
