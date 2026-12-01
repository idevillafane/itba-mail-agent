"""Cliente MCP del transportista.

Llama a la tool ``get_tracking`` del servidor MCP y traduce sus fallas a
excepciones propias, que el toolbox convierte en ``RetryableToolError`` (transitorias)
o en un resultado ``not_found``.
"""
from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

from mcp import Client


class CarrierNotFound(Exception):
    pass


class CarrierUnavailable(Exception):
    pass


async def _call(target: Any, code: str, timeout_s: float) -> dict:
    async with Client(target) as client:
        result = await asyncio.wait_for(client.call_tool("get_tracking", {"tracking_code": code}), timeout_s)
    text = result.content[0].text if result.content else ""
    if result.is_error:
        if "not_found" in text:
            raise CarrierNotFound(text)
        raise CarrierUnavailable(text)
    return json.loads(text)


def fetch_tracking(target: Any, code: str, timeout_s: float = 5.0) -> dict:
    """``target``: URL del servidor MCP (streamable-http) o instancia del servidor (tests)."""
    outcome: dict[str, Any] = {}

    def runner() -> None:
        try:
            outcome["value"] = asyncio.run(_call(target, code, timeout_s))
        except BaseException as exc:  # incluye ExceptionGroup de la conexión y TimeoutError
            outcome["error"] = exc

    # Hilo propio: funciona igual haya o no un event loop corriendo en el llamador.
    thread = threading.Thread(target=runner)
    thread.start()
    thread.join()
    if "error" in outcome:
        exc = outcome["error"]
        if isinstance(exc, (CarrierNotFound, CarrierUnavailable)):
            raise exc
        raise CarrierUnavailable(f"{type(exc).__name__}: {exc}") from exc
    return outcome["value"]
