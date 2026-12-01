import pytest
from fastapi.testclient import TestClient

from ai_agent_course import postventa_api
from ai_agent_course.postventa_service import PostventaApplication
from conftest import ROOT


@pytest.fixture
def client(runtime, http_client, monkeypatch):
    monkeypatch.setattr(postventa_api, "service", PostventaApplication(ROOT, runtime, http_client=http_client))
    return TestClient(postventa_api.app)


def decision(run, kind, **extra):
    a = run["pending_action"]
    return {"decision": kind, "actor": "supervisor", "action_id": a["action_id"],
            "proposal_version": a["version"], "args_hash": a["args_hash"], **extra}


def test_health(client):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json()["cases"] == 12


def test_recorrido_principal_por_http(client):
    run = client.post("/runs", json={"thread_id": "T-001"})
    assert run.status_code == 201
    run = run.json()
    assert run["status"] == "waiting_for_approval"
    r = client.post(f"/runs/{run['run_id']}/decisions", json=decision(run, "approve"))
    assert r.status_code == 200 and r.json()["status"] == "approved_pending_policy"
    done = client.post(f"/runs/{run['run_id']}/resume")
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert any(e["event"] == "refund_executed" for e in client.get(f"/runs/{run['run_id']}/events").json())
    assert client.get(f"/runs/{run['run_id']}/trace").json()
    assert "event: " in client.get(f"/runs/{run['run_id']}/events/stream").text


def test_codigos_de_error(client):
    assert client.get("/runs/run-inexistente").status_code == 404
    assert client.post("/runs", json={"thread_id": "T-999"}).status_code == 404
    assert client.post("/runs", json={}).status_code == 422
    run = client.post("/runs", json={"thread_id": "T-001"}).json()
    assert client.post(f"/runs/{run['run_id']}/decisions", json=decision(run, "maybe")).status_code == 422
    assert client.post(f"/runs/{run['run_id']}/resume").status_code == 409
    stale = decision(run, "approve")
    client.post(f"/runs/{run['run_id']}/decisions", json=decision(run, "edit", edited_args={"amount": 1000}))
    assert client.post(f"/runs/{run['run_id']}/decisions", json=stale).status_code == 409


def test_falla_del_proveedor_llm_devuelve_503_y_no_deja_acciones(runtime, http_client, monkeypatch):
    from ai_agent_course.errors import RateLimitError

    def sin_cuota(email, prompt, decls):
        def decide(message, observations):
            raise RateLimitError("429")
        return decide

    service = PostventaApplication(ROOT, runtime, http_client=http_client, decider_factory=sin_cuota)
    monkeypatch.setattr(postventa_api, "service", service)
    r = TestClient(postventa_api.app).post("/runs", json={"thread_id": "T-001"})
    assert r.status_code == 503 and "RateLimitError" in r.json()["detail"]
    assert service.toolbox.ledger.total_for_order("ORD-1001") == 0


def test_la_bandeja_muestra_el_cuerpo_y_el_estado_del_ultimo_run(client):
    inbox = {c["thread_id"]: c for c in client.get("/cases").json()}
    assert "ORD-1001" in inbox["T-001"]["body"] and inbox["T-001"]["last_run"] is None
    run = client.post("/runs", json={"thread_id": "T-001"}).json()
    inbox = {c["thread_id"]: c for c in client.get("/cases").json()}
    assert inbox["T-001"]["last_run"] == {"run_id": run["run_id"], "status": "waiting_for_approval"}
    assert inbox["T-002"]["last_run"] is None


def test_marcas_de_leido_e_importante(client):
    assert client.patch("/cases/T-999", json={"read": True}).status_code == 404
    assert client.patch("/cases/T-002", json={"read": True}).json() == {"thread_id": "T-002", "read": True, "important": False}
    client.patch("/cases/T-002", json={"important": True})
    inbox = {c["thread_id"]: c for c in client.get("/cases").json()}
    assert inbox["T-002"]["read"] and inbox["T-002"]["important"]
    assert not inbox["T-001"]["read"] and not inbox["T-001"]["important"]


def test_respuesta_manual_queda_registrada_sin_ia_ni_reembolso(client):
    assert client.post("/cases/T-001/reply", json={"body": "corto"}).status_code == 422
    r = client.post("/cases/T-001/reply", json={"body": "Hola Ana, recibimos tu consulta y te respondemos a la brevedad."})
    assert r.status_code == 201
    run = r.json()
    assert run["status"] == "completed" and run["result"]["action"] == "send_reply"
    assert run["context_capsule"]["manual"] is True and run["context_capsule"]["tools_used"] == []
    events = [e["event"] for e in run["events"]]
    assert "approval_requested" in events and "reply_saved" in events
    inbox = {c["thread_id"]: c for c in client.get("/cases").json()}
    assert inbox["T-001"]["last_run"]["status"] == "completed"
    assert postventa_api.service.toolbox.ledger.total_for_order("ORD-1001") == 0
