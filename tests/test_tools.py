import httpx
import pytest

from ai_agent_course.postventa_data import compute_eligibility, load_orders
from ai_agent_course.postventa_tools import PostventaToolbox
from ai_agent_course.tools import ToolCall
from conftest import ROOT, carrier_handler


def run(tb, name, args, email="ana@example.com"):
    ctx = tb.context_for(email, "run-test")
    return tb.registry.run(ToolCall(tool_name=name, arguments=args), context=ctx, policy=tb.policy)


def test_lookup_order_ok(toolbox):
    r = run(toolbox, "lookup_order", {"order_id": "ORD-1001", "customer_email": "ana@example.com"})
    assert r.ok and r.metadata["data"]["total"] == 45000


def test_lookup_order_de_otro_cliente_no_revela_datos(toolbox):
    r = run(toolbox, "lookup_order", {"order_id": "ORD-1003", "customer_email": "ana@example.com"})
    assert not r.ok and r.metadata["error_type"] == "authorization_error"
    assert "monitor" not in r.content.casefold()


def test_email_distinto_al_remitente_es_rechazado(toolbox):
    r = run(toolbox, "lookup_order", {"order_id": "ORD-1003", "customer_email": "luis@example.com"})
    assert not r.ok and r.metadata["error_type"] == "authorization_error"


def test_args_con_campos_extra_son_rechazados(toolbox):
    r = run(toolbox, "lookup_order", {"order_id": "ORD-1001", "customer_email": "ana@example.com", "x": 1})
    assert r.metadata["error_type"] == "validation_error"


def test_tool_desconocida(toolbox):
    assert run(toolbox, "delete_database", {}).metadata["error_type"] == "unknown_tool"


@pytest.mark.parametrize("order,reason,eligible,code", [
    ("ORD-1001", "arrepentimiento", True, "eligible"),
    ("ORD-1002", "arrepentimiento", False, "out_of_window"),
    ("ORD-1002", "defectuoso", True, "eligible"),
    ("ORD-1003", "defectuoso", False, "not_delivered"),
    ("ORD-1004", "arrepentimiento", False, "already_refunded"),
    ("ORD-1006", "defectuoso", False, "out_of_window"),
])
def test_elegibilidad(order, reason, eligible, code):
    d = compute_eligibility(load_orders(ROOT)[order], reason)
    assert d["eligible"] is eligible and d["code"] == code


def test_reembolso_parcial_previo_limita_el_maximo():
    assert compute_eligibility(load_orders(ROOT)["ORD-1007"], "defectuoso")["max_amount"] == 42000


def test_propose_rechaza_monto_mayor_al_maximo(toolbox):
    r = run(toolbox, "propose_resolution", {
        "order_id": "ORD-1001", "customer_email": "ana@example.com", "resolution": "refund",
        "reason": "arrepentimiento", "amount": 999999, "reply_body": "Hola, gestionamos tu reembolso."})
    assert not r.ok and r.metadata["error_type"] == "amount_out_of_range"


def test_propose_no_ejecuta_nada(toolbox):
    r = run(toolbox, "propose_resolution", {
        "order_id": "ORD-1001", "customer_email": "ana@example.com", "resolution": "refund",
        "reason": "arrepentimiento", "reply_body": "Hola, gestionamos tu reembolso."})
    assert r.ok and r.metadata["executed"] is False and r.metadata["requires_approval"] is True
    assert toolbox.ledger.total_for_order("ORD-1001") == 0


def test_shipping_reintenta_errores_transitorios(runtime):
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"status": "in_transit"})

    tb = PostventaToolbox(ROOT, runtime, http_client=httpx.Client(transport=httpx.MockTransport(flaky)))
    r = run(tb, "get_shipping_status", {"order_id": "ORD-1003", "customer_email": "luis@example.com"}, "luis@example.com")
    assert r.ok and calls["n"] == 3


def test_shipping_con_carrier_caido_no_inventa_estado(toolbox):
    r = run(toolbox, "get_shipping_status", {"order_id": "ORD-1008", "customer_email": "sofia@example.com"}, "sofia@example.com")
    assert not r.ok and r.metadata["error_type"] == "retry_exhausted"


def test_search_policy_devuelve_evidencia(toolbox):
    r = run(toolbox, "search_policy", {"query": "plazo de devolución por arrepentimiento"})
    assert r.ok and r.metadata["data"]["hits"][0]["source"] == "knowledge_base.md"


def test_search_policy_sin_evidencia(toolbox):
    assert run(toolbox, "search_policy", {"query": "zzzz qqqq"}).metadata["error_type"] == "no_evidence"


def test_escalate_crea_ticket(toolbox):
    r = run(toolbox, "escalate_to_human", {"customer_email": "ana@example.com", "summary": "Amenaza legal en el correo", "priority": "high"})
    assert r.ok and toolbox.tickets_path.exists()


def test_no_se_exponen_handlers_en_las_declaraciones(toolbox):
    ctx = toolbox.context_for("ana@example.com", "r")
    decls = toolbox.declarations(ctx)
    assert {d["name"] for d in decls} >= {"lookup_order", "propose_resolution"}
    assert all(set(d) == {"name", "description", "parameters"} for d in decls)


def test_el_rol_viewer_no_ve_tools_que_escriben(toolbox):
    ctx = toolbox.context_for("ana@example.com", "r").model_copy(update={"role": "viewer"})
    names = {t.name for t in toolbox.policy.allowed_tools(toolbox.registry, ctx)}
    assert "lookup_order" in names and "propose_resolution" not in names


# ---- integración MCP del transportista ----
def _mcp_toolbox(runtime, handler=carrier_handler):
    from carrier.mcp_server import build_server

    server = build_server("http://carrier.test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    return PostventaToolbox(ROOT, runtime, carrier_mcp=server)


def test_shipping_por_mcp(runtime):
    tb = _mcp_toolbox(runtime)
    r = run(tb, "get_shipping_status", {"order_id": "ORD-1003", "customer_email": "luis@example.com"}, "luis@example.com")
    assert r.ok and r.metadata["data"]["tracking_code"] == "CAR-1003"


def test_shipping_por_mcp_carrier_caido_no_inventa_estado(runtime):
    tb = _mcp_toolbox(runtime)
    r = run(tb, "get_shipping_status", {"order_id": "ORD-1008", "customer_email": "sofia@example.com"}, "sofia@example.com")
    assert not r.ok and r.metadata["error_type"] == "retry_exhausted"


def test_shipping_por_mcp_codigo_inexistente(runtime):
    tb = _mcp_toolbox(runtime)
    tb.orders["ORD-1003"]["tracking_code"] = "CAR-9999"
    r = run(tb, "get_shipping_status", {"order_id": "ORD-1003", "customer_email": "luis@example.com"}, "luis@example.com")
    assert not r.ok and r.metadata["error_type"] == "not_found"


def test_shipping_por_mcp_servidor_apagado(runtime):
    tb = PostventaToolbox(ROOT, runtime, carrier_mcp="http://127.0.0.1:9/mcp")
    r = run(tb, "get_shipping_status", {"order_id": "ORD-1003", "customer_email": "luis@example.com"}, "luis@example.com")
    assert not r.ok and r.metadata["error_type"] == "retry_exhausted"
