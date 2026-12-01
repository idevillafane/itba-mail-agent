from ai_agent_course.memory import MemoryCandidate, MemoryScope, MemoryStore, evaluate_write
from ai_agent_course.skills import SkillLoader
from conftest import ROOT


def test_skill_postventa_se_elige_por_metadata():
    loader = SkillLoader(ROOT / "skills")
    sel = loader.choose("Quiero un reembolso por mi pedido defectuoso")
    assert sel.selected == "postventa-politicas"
    assert any(e["event"] == "metadata_read" for e in loader.events)


def test_skill_no_se_activa_con_consultas_ajenas():
    assert SkillLoader(ROOT / "skills").choose("receta de milanesas").selected is None


def test_skill_carga_instrucciones_y_recursos():
    loader = SkillLoader(ROOT / "skills")
    skill = loader.load("postventa-politicas")
    assert "propose_resolution" in skill["instructions"] and skill["version"] == "1.0.0"
    assert "Tabla de decisión" in loader.load_resource("postventa-politicas", "references/politica-reembolsos.md")


def test_skill_recurso_no_puede_salir_de_la_carpeta():
    import pytest
    with pytest.raises(ValueError):
        SkillLoader(ROOT / "skills").load_resource("postventa-politicas", "../../data/shop/orders.json")


def test_memoria_persiste_y_se_aisla_por_cliente(tmp_path):
    store = MemoryStore(tmp_path / "m.sqlite")
    ana = MemoryScope(user_id="ana@example.com", project_id="postventa")
    store.write(scope=ana, candidate=MemoryCandidate(kind="preference", key="canal_contacto", value="WhatsApp",
                                                     source="correo", confirmed=True, durable=True))
    reabierta = MemoryStore(tmp_path / "m.sqlite")  # simula nueva sesión
    assert reabierta.retrieve(scope=ana)[0]["value"] == "WhatsApp"
    assert reabierta.retrieve(scope=MemoryScope(user_id="luis@example.com", project_id="postventa")) == []


def test_write_gate_rechaza_datos_sensibles_o_no_confirmados():
    assert not evaluate_write(MemoryCandidate(kind="preference", key="password", value="x", source="s", confirmed=True, durable=True)).accepted
    assert not evaluate_write(MemoryCandidate(kind="preference", key="canal", value="x", source="s", confirmed=False, durable=True)).accepted
    assert not evaluate_write(MemoryCandidate(kind="tool_result", key="k", value="x", source="s", confirmed=True, durable=True)).accepted
