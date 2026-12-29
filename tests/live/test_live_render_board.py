"""LAY-18 live: ``render_board`` of ``tests/fixtures/selection.kicad_pcb`` open in KiCad.

Never runs in CI. Setup as for ``test_live_selection.py``: KiCad 10 with 'Enable
KiCad API' on and the fixture open, and ``kicad-cli`` on PATH. Run ``uv run
pytest --live -m live_kicad -rs``. Both renderers are called over MCP, the saved
fixture must be the same before and after, and the temporary directory the
renders used must be gone.
"""

from __future__ import annotations

import base64
import io
import tempfile

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from openkonnect.board_state import file_state
from openkonnect.server import build_server

pytestmark = pytest.mark.live_kicad


def test_live_render_board(opened, tmp_path, monkeypatch):
    board = opened.run_tool(lambda s: {"path": s.call(lambda b: b.open_boards())[0].path})
    path = board["path"]
    before = file_state(path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    async def go():
        server = build_server(opened)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            return (
                await client.call_tool("render_board", {}),
                await client.call_tool("render_board", {"highlight_nets": ["GND"]}),
            )

    results = anyio.run(go)

    assert file_state(path) == before
    assert list(tmp_path.iterdir()) == []
    for result in results:
        payload = result.structuredContent
        assert payload["ok"], payload
        assert payload["source"] == "snapshot"
        assert payload["snapshot"]["id"]
        assert payload["saved_file"]["sha256"] == before["sha256"]
        _, image = result.content
        with Image.open(io.BytesIO(base64.b64decode(image.data))) as png:
            png.load()
            assert png.size == (payload["image"]["width_px"], payload["image"]["height_px"])
