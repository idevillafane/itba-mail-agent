"""Servidor MCP del transportista.

Expone el seguimiento de envíos como una tool MCP. Por detrás consulta la API
HTTP del transportista (``carrier.main``). El agente lo consume como cliente MCP.
"""
import os

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError


def build_server(carrier_url: str, http: httpx.Client | None = None) -> MCPServer:
    carrier_url = carrier_url.rstrip("/")
    client = http or httpx.Client(timeout=1.5)
    server = MCPServer("carrier-tracking")

    @server.tool()
    def get_tracking(tracking_code: str) -> dict:
        """Devuelve el estado de un envío (status, last_event, date, eta) dado su código de seguimiento."""
        code = tracking_code.strip()
        if not code:
            raise ToolError("invalid_input: tracking_code no puede estar vacío")
        try:
            resp = client.get(f"{carrier_url}/tracking/{code}")
        except httpx.HTTPError as exc:
            raise ToolError(f"carrier_unavailable: {type(exc).__name__}") from exc
        if resp.status_code == 404:
            raise ToolError("not_found: el transportista no conoce ese código de seguimiento")
        if resp.status_code >= 500:
            raise ToolError(f"carrier_unavailable: el transportista respondió {resp.status_code}")
        return resp.json()

    return server


if __name__ == "__main__":
    app = build_server(os.getenv("CARRIER_URL", "http://127.0.0.1:8001"))
    app.run(transport="streamable-http", host=os.getenv("MCP_HOST", "127.0.0.1"), port=int(os.getenv("MCP_PORT", "8002")))
