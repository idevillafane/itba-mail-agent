import os
import tempfile
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("SHOP_TODAY", "2026-11-30")
os.environ.setdefault("POSTVENTA_RUNTIME_DIR", tempfile.mkdtemp())

from ai_agent_course.postventa_service import PostventaApplication  # noqa: E402
from ai_agent_course.postventa_tools import PostventaToolbox  # noqa: E402


def carrier_handler(request: httpx.Request) -> httpx.Response:
    code = request.url.path.rsplit("/", 1)[-1]
    if code == "CAR-1008":
        return httpx.Response(503, json={"detail": "caído"})
    if code == "CAR-9999":
        return httpx.Response(404, json={"detail": "no existe"})
    return httpx.Response(200, json={"tracking_code": code, "status": "in_transit",
                                     "last_event": "En centro de distribución"})


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SHOP_TODAY", "2026-11-30")
    monkeypatch.setenv("GEMINI_MIN_INTERVAL_S", "0")  # los tests no esperan por la cuota


@pytest.fixture
def http_client():
    return httpx.Client(transport=httpx.MockTransport(carrier_handler))


@pytest.fixture
def runtime(tmp_path):
    return tmp_path / "runtime"


@pytest.fixture
def toolbox(runtime, http_client):
    return PostventaToolbox(ROOT, runtime, http_client=http_client)


@pytest.fixture
def app(runtime, http_client):
    return PostventaApplication(ROOT, runtime, http_client=http_client)


def decision_payload(state, kind, **extra):
    a = state.pending_action
    return {"decision": kind, "actor": "supervisor", "action_id": a.action_id,
            "proposal_version": a.version, "args_hash": a.args_hash, **extra}
