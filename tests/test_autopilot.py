import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from ai_agent_course import postventa_api
from ai_agent_course.autopilot import Autopilot
from ai_agent_course.postventa_service import PostventaApplication
from conftest import ROOT


@pytest.fixture
def svc(runtime, http_client):
    return PostventaApplication(ROOT, runtime, http_client=http_client)


@pytest.fixture
def pilot(svc):
    return Autopilot(lambda: svc)


def statuses(svc):
    return {c["thread_id"]: (c["last_run"] or {}).get("status") for c in svc.cases()}


def test_draft_deja_todo_pendiente(pilot, svc):
    summary = pilot.run_once()
    assert summary["processed"] == 12 and summary["sent"] == 0 and summary["refunds"] == 0
    assert "completed" not in statuses(svc).values()
    assert pilot.run_once()["processed"] == 0  # no reprocesa lo ya procesado


def test_no_refund_envia_solo_respuestas(pilot, svc):
    pilot.configure({"approval": "no_refund"})
    summary = pilot.run_once()
    assert summary["sent"] > 0 and summary["refunds"] == 0
    assert statuses(svc)["T-001"] == "waiting_for_approval"  # reembolso: espera al supervisor


def test_all_ejecuta_reembolsos_revalidando_politica(pilot, svc):
    pilot.configure({"approval": "all"})
    summary = pilot.run_once()
    assert summary["refunds"] > 0 and summary["errors"] == []
    assert statuses(svc)["T-001"] == "completed"


def test_configuracion_invalida(pilot):
    with pytest.raises(ValueError):
        pilot.configure({"approval": "todo"})
    with pytest.raises(ValueError):
        pilot.configure({"at": "25:99"})


def test_scheduler_intervalo_y_diario(pilot):
    pilot.configure({"enabled": True, "schedule": "interval", "every_min": 10})
    t0 = datetime(2026, 12, 1, 8, 0)
    assert pilot.tick(t0) is None  # primera pasada: arma el reloj
    assert pilot.tick(datetime(2026, 12, 1, 8, 5)) is None
    assert pilot.tick(datetime(2026, 12, 1, 8, 10))["trigger"] == "interval"
    pilot.configure({"schedule": "daily", "at": "09:00"})
    assert pilot.tick(datetime(2026, 12, 1, 8, 59)) is None
    assert pilot.tick(datetime(2026, 12, 1, 9, 0))["trigger"] == "daily"
    assert pilot.tick(datetime(2026, 12, 1, 9, 30)) is None  # una vez por día


def test_apagado_no_corre(pilot):
    assert pilot.tick(datetime(2026, 12, 1, 9, 0)) is None


def test_arrival_corre_solo_si_hay_correo_nuevo(pilot):
    pilot.configure({"enabled": True, "schedule": "arrival"})
    assert pilot.tick(datetime(2026, 12, 1, 9, 0, 0))["processed"] == 12
    assert pilot.tick(datetime(2026, 12, 1, 9, 0, 30)) is None


def test_api_autopilot(runtime, http_client, monkeypatch):
    service = PostventaApplication(ROOT, runtime, http_client=http_client)
    monkeypatch.setattr(postventa_api, "service", service)
    client = TestClient(postventa_api.app)
    assert client.get("/autopilot").json()["enabled"] is False
    r = client.put("/autopilot", json={"approval": "no_refund", "schedule": "interval", "every_min": 5})
    assert r.status_code == 200 and r.json()["approval"] == "no_refund"
    assert client.put("/autopilot", json={"approval": "x"}).status_code == 422
    assert client.put("/autopilot", json={"at": "9am"}).status_code == 422
    assert client.post("/autopilot/run").status_code == 202
    for _ in range(100):
        status = client.get("/autopilot").json()
        if status["last"] and not status["running"]:
            break
        time.sleep(0.1)
    assert status["last"]["processed"] == 12
