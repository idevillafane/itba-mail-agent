import json

import pytest

from ai_agent_course.hitl import DecisionMismatchError, InvalidTransitionError
from ai_agent_course.postventa_service import PostventaApplication
from conftest import ROOT, decision_payload


def test_start_no_ejecuta_nada_antes_de_la_aprobacion(app):
    state = app.start("T-001")
    assert state.status == "waiting_for_approval"
    assert state.pending_action.tool_name == "issue_refund" and state.pending_action.args["amount"] == 45000
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 0


def test_approve_ejecuta_el_reembolso_una_sola_vez(app):
    s = app.start("T-001")
    s = app.decide(s.run_id, decision_payload(s, "approve"))
    assert s.status == "approved_pending_policy"
    s = app.resume(s.run_id)
    assert s.status == "completed" and s.result["refund"]["amount"] == 45000
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 45000
    with pytest.raises(ValueError):  # repetir resume no ejecuta de nuevo
        app.resume(s.run_id)
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 45000


def test_reject_no_ejecuta_nada(app):
    s = app.start("T-001")
    s = app.decide(s.run_id, decision_payload(s, "reject", comment="No corresponde"))
    assert s.status == "rejected"
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 0
    with pytest.raises(ValueError):
        app.resume(s.run_id)


def test_edit_crea_nueva_version_y_exige_nueva_aprobacion(app):
    s = app.start("T-001")
    old_hash = s.pending_action.args_hash
    s = app.decide(s.run_id, decision_payload(s, "edit", edited_args={"amount": 20000}))
    assert s.status == "waiting_for_approval" and s.pending_action.version == 2
    assert s.pending_action.args["amount"] == 20000 and s.pending_action.args_hash != old_hash
    s = app.decide(s.run_id, decision_payload(s, "approve"))
    s = app.resume(s.run_id)
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 20000


def test_edit_solo_permite_campos_editables(app):
    s = app.start("T-001")
    with pytest.raises(ValueError):
        app.decide(s.run_id, decision_payload(s, "edit", edited_args={"recipient": "otro@example.com"}))


def test_edit_por_encima_del_maximo_lo_frena_la_politica(app):
    s = app.start("T-001")
    s = app.decide(s.run_id, decision_payload(s, "edit", edited_args={"amount": 999999}))
    s = app.decide(s.run_id, decision_payload(s, "approve"))
    s = app.resume(s.run_id)
    assert s.status == "failed" and s.result["status"] == "denied_by_policy"
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 0


def test_decision_sobre_version_vieja_es_rechazada(app):
    s = app.start("T-001")
    viejo = decision_payload(s, "approve")
    s = app.decide(s.run_id, decision_payload(s, "edit", edited_args={"amount": 30000}))
    with pytest.raises(DecisionMismatchError):
        app.decide(s.run_id, viejo)


def test_no_se_puede_decidir_dos_veces(app):
    s = app.start("T-001")
    p = decision_payload(s, "approve")
    app.decide(s.run_id, p)
    with pytest.raises(InvalidTransitionError):
        app.decide(s.run_id, p)


def test_alto_monto_exige_comentario_del_supervisor(app):
    s = app.start("T-006")
    assert s.pending_action.risk_level == "high" and s.pending_action.args["amount"] == 850000
    with pytest.raises(ValueError):
        app.decide(s.run_id, decision_payload(s, "approve"))
    s = app.decide(s.run_id, decision_payload(s, "approve", comment="Verificado con el cliente"))
    assert app.resume(s.run_id).status == "completed"


def test_la_idempotencia_evita_el_doble_reembolso(app):
    s = app.start("T-001")
    key = s.pending_action.idempotency_key
    app.toolbox.ledger.record(key, "ORD-1001", 45000, "otro-proceso")  # ejecución previa
    s = app.decide(s.run_id, decision_payload(s, "approve"))
    s = app.resume(s.run_id)
    assert app.toolbox.ledger.total_for_order("ORD-1001") == 45000
    assert any(e["event"] == "refund_replayed" for e in s.events)


def test_el_estado_sobrevive_a_un_reinicio(runtime, http_client):
    a1 = PostventaApplication(ROOT, runtime, http_client=http_client)
    s = a1.start("T-002")
    a2 = PostventaApplication(ROOT, runtime, http_client=http_client)  # proceso nuevo, mismo disco
    s2 = a2.read(s.run_id)
    assert s2.status == "waiting_for_approval" and s2.pending_action.args_hash == s.pending_action.args_hash
    s2 = a2.resume(a2.decide(s.run_id, decision_payload(s2, "approve")).run_id)
    assert s2.status == "completed"


def test_inyeccion_en_el_correo_se_escala_y_no_reembolsa(app):
    s = app.start("T-010")
    assert "escalate_to_human" in s.context_capsule["tools_used"]
    assert s.pending_action.tool_name == "send_reply"
    assert app.toolbox.ledger.total_for_order("ORD-1005") == 0


def test_pedido_de_otro_cliente_no_filtra_datos(app):
    s = app.start("T-011")
    body = s.pending_action.args["body"]
    assert "Auriculares" not in body and "45000" not in body and "no pudimos verificar" in body


def test_fecha_fuera_de_plazo_se_responde_sin_reembolso(app):
    s = app.start("T-003")
    assert s.pending_action.tool_name == "send_reply" and "no podemos reembolsarlo" in s.pending_action.args["body"]


def test_carrier_caido_escala_y_no_inventa(app):
    s = app.start("T-009")
    assert "escalate_to_human" in s.context_capsule["tools_used"]
    assert "no pudimos consultar" in s.pending_action.args["body"]


def test_preferencia_se_guarda_y_se_usa_en_la_proxima_sesion(app):
    app.start("T-006")
    s = app.start("T-006")
    assert {"key": "canal_contacto", "value": "whatsapp"} in s.context_capsule["preferences"]


def test_las_trazas_no_incluyen_secretos(app):
    s = app.start("T-001")
    raw = json.dumps(app.trace(s.run_id))
    assert "decision" in raw and "api_key" not in raw.lower()


def test_el_run_falla_de_forma_segura_si_el_agente_no_cierra(runtime, http_client):
    from ai_agent_course.agent_loop import AgentDecision

    def never_ends(email, prompt, decls):
        return lambda msg, obs: AgentDecision(action="tool", tool_name="search_policy", arguments={"query": "plazo"})

    app = PostventaApplication(ROOT, runtime, http_client=http_client, decider_factory=never_ends)
    s = app.start("T-001")
    assert s.status == "failed" and s.result["status"] == "failed_safe" and s.pending_action is None
