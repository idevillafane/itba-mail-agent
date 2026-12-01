"""Prueba la ruta de Gemini sin red: un cliente falso con la forma de las respuestas del SDK.

No verifica la calidad del modelo real; verifica que el decisor arma bien los
mensajes (function_call / function_response), acumula uso y reintenta lo transitorio.
"""
from types import SimpleNamespace

import pytest
from google.genai import types

from ai_agent_course.errors import ProviderConfigurationError, RateLimitError
from ai_agent_course.postventa_decider import GeminiDecider
from ai_agent_course.settings import Settings
from ai_agent_course.tools import ToolResult
from ai_agent_course.postventa_service import PostventaApplication
from conftest import ROOT

DECLS = [{"name": "lookup_order", "description": "Consulta un pedido",
          "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}}}]


def response(*parts):
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=types.Content(role="model", parts=list(parts)))],
        usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=20))


def call(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


class FakeClient:
    def __init__(self, scripted):
        self.scripted, self.calls, self.configs = list(scripted), [], []
        self.models = SimpleNamespace(generate_content=self._gen)

    def _gen(self, *, model, contents, config):
        self.calls.append(list(contents))
        self.configs.append(config)
        item = self.scripted.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def decider(client, **settings):
    return GeminiDecider(Settings(retry_base_delay_seconds=0, **settings), "sistema", DECLS, client=client)


def test_tool_call_y_respuesta_final_con_uso_acumulado():
    client = FakeClient([response(call("lookup_order", order_id="ORD-1001")),
                         response(types.Part.from_text(text="Listo, borrador preparado."))])
    d = decider(client)
    first = d("<<<CORREO_CLIENTE\nhola\nCORREO_CLIENTE>>>", [])
    assert first.action == "tool" and first.tool_name == "lookup_order" and first.arguments == {"order_id": "ORD-1001"}
    obs = ToolResult(ok=True, content="{}", metadata={"tool": "lookup_order"})
    final = d("<<<CORREO_CLIENTE\nhola\nCORREO_CLIENTE>>>", [obs])
    assert final.action == "final" and "borrador" in final.final_answer
    assert d.usage == {"input_tokens": 200, "output_tokens": 40, "calls": 2, "waited_s": 0.0}
    # el segundo pedido incluye el function_response de la tool anterior
    last_user = client.calls[1][-1]
    assert last_user.role == "user" and last_user.parts[0].function_response.name == "lookup_order"


def test_el_correo_viaja_como_primer_mensaje_de_usuario():
    client = FakeClient([response(types.Part.from_text(text="ok"))])
    decider(client)("<<<CORREO_CLIENTE\nhola\nCORREO_CLIENTE>>>", [])
    assert "CORREO_CLIENTE" in client.calls[0][0].parts[0].text


def test_varias_tool_calls_en_un_turno_responden_a_todas():
    client = FakeClient([response(call("lookup_order", order_id="ORD-1001"), call("lookup_order", order_id="ORD-1002")),
                         response(types.Part.from_text(text="fin"))])
    d = decider(client)
    d("msg", [])
    d("msg", [ToolResult(ok=True, content="{}", metadata={"tool": "lookup_order"})])
    parts = client.calls[1][-1].parts
    assert len(parts) == 2 and "una sola tool" in parts[1].function_response.response["error"]


def test_reintenta_errores_transitorios_y_luego_responde():
    client = FakeClient([RuntimeError("429 RESOURCE_EXHAUSTED"), response(types.Part.from_text(text="ok"))])
    assert decider(client, max_retries=2)("msg", []).action == "final"
    assert len(client.calls) == 2


def test_errores_no_transitorios_no_se_reintentan():
    client = FakeClient([RuntimeError("401 API key not valid"), response(types.Part.from_text(text="ok"))])
    with pytest.raises(Exception):
        decider(client, max_retries=3)("msg", [])
    assert len(client.calls) == 1


def test_sin_clave_falla_al_construir():
    with pytest.raises(ProviderConfigurationError):
        GeminiDecider(Settings(), "sistema", DECLS)


def test_el_servicio_corre_de_punta_a_punta_con_el_decisor_gemini(runtime, http_client):
    scripted = [
        response(call("lookup_order", order_id="ORD-1001", customer_email="ana@example.com")),
        response(call("check_refund_eligibility", order_id="ORD-1001", customer_email="ana@example.com", reason="arrepentimiento")),
        response(call("propose_resolution", order_id="ORD-1001", customer_email="ana@example.com", resolution="refund",
                      reason="arrepentimiento", amount=45000.0, reply_body="Hola Ana, estamos gestionando tu reembolso.")),
        response(types.Part.from_text(text="Borrador preparado.")),
    ]
    client = FakeClient(scripted)
    factory = lambda email, prompt, decls: GeminiDecider(Settings(), prompt, decls, client=client)
    app = PostventaApplication(ROOT, runtime, http_client=http_client, decider_factory=factory)
    s = app.start("T-001")
    assert s.status == "waiting_for_approval" and s.pending_action.tool_name == "issue_refund"
    assert s.context_capsule["usage"]["calls"] == 4
    system = client.configs[0].system_instruction
    assert "## Skill activa" in system and "propose_resolution" in system
    assert "ana@example.com" in system
    assert client.configs[0].automatic_function_calling.disable is True


def test_espacia_las_llamadas_para_respetar_la_cuota(monkeypatch):
    monkeypatch.setenv("GEMINI_MIN_INTERVAL_S", "5")
    now = {"t": 100.0}
    waits = []

    def fake_sleep(s):
        waits.append(round(s, 2))
        now["t"] += s

    client = FakeClient([response(call("lookup_order", order_id="ORD-1001")),
                         response(types.Part.from_text(text="fin"))])
    d = GeminiDecider(Settings(), "sistema", DECLS, client=client, clock=lambda: now["t"], sleep=fake_sleep)
    d("msg", [])
    now["t"] += 2  # el modelo y las tools tardaron 2 s
    d("msg", [ToolResult(ok=True, content="{}", metadata={"tool": "lookup_order"})])
    assert waits == [3.0] and d.usage["waited_s"] == 3.0


def test_el_timeout_de_configuracion_llega_al_cliente_de_gemini(monkeypatch):
    from google import genai
    captured = {}

    class FakeGenai:
        def __init__(self, api_key=None, http_options=None):
            captured["timeout"] = http_options.timeout
            self.models = SimpleNamespace(generate_content=lambda **kw: response(types.Part.from_text(text="ok")))

    monkeypatch.setattr(genai, "Client", FakeGenai)
    settings = Settings(use_real_gemini=True, gemini_api_key="clave-de-prueba", request_timeout_seconds=7)
    GeminiDecider(settings, "sistema", DECLS)
    assert captured["timeout"] == 7000
