"""Interfaz Streamlit del TFI: bandeja de entrada del equipo de postventa.

Es un cliente HTTP de la API y no importa módulos del agente (misma idea que la
Clase 14). Tiene forma de cliente de correo: lista de correos, correo
seleccionado y un botón para generar la respuesta con IA. La respuesta se abre
en una ventana donde el supervisor la edita, aprueba o rechaza. El inspector de
IA es un panel lateral técnico, como el inspector de un navegador.
"""
from __future__ import annotations

import html
import json
import os
import time
from datetime import datetime

import requests
import streamlit as st

API = os.getenv("POSTVENTA_API_URL", "http://localhost:8000").rstrip("/")
BUZON = "postventa@nexoelectro.example"
FILTROS = ["Todos", "Sin responder", "Respondidos"]
# Avisos que la lista muestra además del filtro: estados intermedios que piden atención.
ESTADOS = {
    "waiting_for_approval": ("Borrador pendiente", "orange"),
    "approved_pending_policy": ("Aprobado, sin enviar", "orange"),
    "executing": ("Enviando", "orange"),
    "needs_recovery": ("Requiere revisión", "red"),
    "rejected": ("Borrador rechazado", "red"),
    "failed": ("No se pudo resolver", "red"),
}
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

st.set_page_config(page_title="Postventa · Nexo Electro", layout="wide")
st.markdown(
    f"""<style>
    .block-container {{padding-top: 1.6rem; padding-bottom: 0.5rem;}}
    h1 {{font-size: 1.7rem !important; padding: 0.2rem 0 !important;}}
    /* Paneles de alto fijo, ajustados a la página: cada uno desplaza su propio contenido */
    .st-key-inbox-list {{height: calc(100vh - 16.5rem) !important; min-height: calc(100vh - 16.5rem);
        overflow-y: auto !important; flex-wrap: nowrap; padding-right: 4px;}}
    .st-key-zone-mail {{height: calc(100vh - 13rem) !important; min-height: calc(100vh - 13rem);
        overflow-y: auto !important; flex-wrap: nowrap; border: 1px solid rgba(128, 128, 128, 0.35);
        border-radius: 8px; padding: 1rem 1.2rem;}}
    .st-key-inspector-page, .st-key-inspector-empty {{height: calc(100vh - 9.5rem) !important;
        min-height: calc(100vh - 9.5rem); overflow-y: auto !important; flex-wrap: nowrap;}}
    .st-key-inbox-list, .st-key-zone-mail, .st-key-inspector-page, .st-key-inspector-empty {{
        flex: 0 0 auto !important;}}
    .st-key-inbox-list {{max-height: calc(100vh - 16.5rem);}}
    .st-key-zone-mail {{max-height: calc(100vh - 13rem);}}
    .st-key-inspector-page, .st-key-inspector-empty {{max-height: calc(100vh - 9.5rem);}}
    .st-key-inbox-list > *, .st-key-zone-mail > *, .st-key-inspector-page > * {{flex-shrink: 0 !important;}}
    /* Lista de correos */
    [class*="st-key-mail"] button {{padding: 0.6rem 0.8rem;}}
    [class*="st-key-mail"] button, [class*="st-key-mail"] button * {{
        justify-content: flex-start !important; text-align: left !important;}}
    [class*="st-key-mail"] button > div {{width: 100%;}}
    [class*="st-key-mailsel-"] button {{border-left: 4px solid #d6455d; background: rgba(128, 128, 128, 0.22);}}
    /* Marcas de la fila (importante, no leído): a la derecha y sin fondo */
    [class*="st-key-mail"] button div, [class*="st-key-mail"] button p,
    [class*="st-key-mail"] button > div > span {{width: 100%;}}
    [class*="st-key-mail"] button .stMarkdownBadge {{float: right; background: transparent !important;
        padding: 0 !important; margin: 0 0 0 8px !important; font-size: 0.95rem;}}
    .st-key-flag-important-on button {{color: #f5a623; border-color: #f5a623;}}
    /* Inspector de IA: panel técnico, denso y monoespaciado */
    [class*="st-key-inspector-"] {{background: #1e1f22; border: 1px solid #3c4043; border-radius: 4px;
        padding: 0.5rem 0.7rem; gap: 0.45rem;}}
    [class*="st-key-inspector-"] [data-testid="stMarkdownContainer"],
    [class*="st-key-inspector-"] [data-testid="stMarkdownContainer"] *,
    [class*="st-key-inspector-"] button p {{font-family: {MONO} !important; font-size: 12px !important;}}
    [class*="st-key-inspector-"] [data-testid="stMarkdownContainer"] p {{color: #e8eaed;}}
    [class*="st-key-inspector-"] button[role="tab"] {{padding: 0 0.6rem; height: 1.9rem;}}
    [class*="st-key-inspector-"] pre, [class*="st-key-inspector-"] code,
    [class*="st-key-inspector-"] [data-testid="stJson"] * {{font-size: 12px !important;}}
    /* Botones de ayuda "?": circulares */
    [class*="st-key-qhelp-"] button {{border-radius: 50%; width: 2.2rem; height: 2.2rem; min-height: 0;
        padding: 0; justify-content: center;}}
    [class*="st-key-qhelp-"] button [data-testid="stIconMaterial"] {{display: none;}}
    /* Tarjeta flotante del tutorial */
    .st-key-tour-card {{position: fixed; right: 1.5rem; bottom: 1.5rem; width: 400px; z-index: 999990;
        background: #26272b; border: 1px solid #8ab4f8; border-radius: 8px; padding: 1rem 1.1rem;
        box-shadow: 0 8px 28px rgba(0, 0, 0, 0.55);}}
    .dt-title {{font: 600 12px {MONO}; color: #8ab4f8; letter-spacing: 0.04em;}}
    .dt-bar {{font: 12px {MONO}; color: #e8eaed; background: #292a2d; border: 1px solid #3c4043;
        padding: 6px 8px; line-height: 1.7;}}
    .dt-bar .f {{display: inline-block; white-space: nowrap;}}
    .dt-bar .k {{color: #9aa0a6;}} .dt-bar .sep {{color: #5f6368; padding: 0 6px;}}
    [class*="st-key-qclose-"] button {{width: 2.2rem; height: 2.2rem; min-height: 0; padding: 0;}}
    table.dt {{width: 100%; border-collapse: collapse; font: 12px {MONO}; color: #e8eaed;}}
    table.dt th {{text-align: left; font-weight: 500; color: #9aa0a6; background: #292a2d;
        border: 1px solid #3c4043; padding: 3px 8px;}}
    table.dt td {{border: 1px solid #3c4043; padding: 3px 8px; vertical-align: top; word-break: break-all;}}
    table.dt tr:nth-child(even) td {{background: #232427;}}
    table.dt td.k {{color: #9aa0a6; white-space: nowrap; width: 1%;}}
    .dt-ok {{color: #81c995;}} .dt-err {{color: #f28b82;}} .dt-warn {{color: #fdd663;}} .dt-dim {{color: #9aa0a6;}}
    </style>""",
    unsafe_allow_html=True,
)


def call_api(method: str, path: str, **kwargs):
    """Único punto de comunicación con el backend; no toca archivos ni el agente."""
    try:
        # Con Gemini una corrida puede tardar más de un minuto (varias llamadas espaciadas por la cuota).
        response = requests.request(method, API + path, timeout=180, **kwargs)
        if response.status_code in (409, 503):
            st.error(f"No se pudo completar: {response.json().get('detail')}")
            return None
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        st.error(f"No pudimos completar la operación en {path}: {exc}")
        return None


# Tutorial: (zona que se resalta, título, texto). Las zonas son contenedores con key.
TOUR = [
    ("zone-inbox", "Bandeja de entrada",
     "Acá llegan los correos de los clientes. Hacé clic en uno para abrirlo. Los no leídos están en negrita "
     "con un punto azul y los importantes llevan una estrella. El filtro de arriba muestra todos, solo los "
     "*sin responder* o solo los *respondidos*. Si la IA dejó un borrador esperando tu decisión, el correo "
     "lo avisa."),
    ("zone-mail", "Panel de lectura",
     "Muestra el remitente, el asunto y el texto del correo elegido. Cuando lo respondas, la respuesta "
     "aparece debajo, junto con el reembolso registrado si lo hubo."),
    ("zone-actions", "Responder",
     "**Responder** abre una ventana para escribir la respuesta a mano, sin IA y sin reembolso. "
     "**Generar respuesta con IA** hace que el agente lea el correo, consulte el pedido, el envío y la "
     "política, y prepare un borrador; no envía ni reembolsa nada por su cuenta. Con Gemini tarda unos "
     "segundos. En la misma barra podés marcar el correo como importante o como no leído."),
    ("zone-actions", "Ventana del borrador",
     "El borrador de la IA se abre en una ventana donde podés editar el texto y el monto. **Aprobar y enviar** "
     "lo ejecuta (la política se vuelve a validar). **Guardar cambios** crea una versión nueva sin enviar. "
     "**Rechazar** lo descarta. El comentario es obligatorio en reembolsos de más de 300.000 ARS. "
     "El \"?\" de la ventana repite esta ayuda."),
    ("inspector", "Inspector de IA",
     "Panel técnico, como el inspector de un navegador. Se abre con *Inspeccionar IA*, en la página o dentro de "
     "la ventana del borrador. La barra superior resume la corrida (modelo, llamadas, tokens, tiempo). "
     "Pestañas: **Pasos** (cada tool, con sus argumentos y respuesta), **Consola** (eventos), **HITL** "
     "(versión, hash e idempotencia de la aprobación), **Prompt** (instrucciones y skill) y **Raw** (JSON). "
     "Si el correo todavía no se procesó, aparece vacío."),
    ("schedule", "Programar IA",
     "Abre la configuración para que la IA procese sola los correos sin responder. Elegís **qué hace con cada "
     "correo**: dejar solo borradores para que los apruebes, enviar las respuestas sin reembolso y dejarte los "
     "reembolsos, o aprobar y enviar todo. Y **cuándo**: a medida que llegan, cada cierto tiempo o a una hora "
     "fija, con *Activar programación*. **Procesar ahora** lo hace en el momento. Un correo que rechazaste o "
     "que falló no se vuelve a procesar."),
    (None, "Listo",
     "Es una demo en modo dry-run: no se envían correos reales ni se mueve dinero. Podés repetir este "
     "tutorial cuando quieras con el botón \"?\"."),
]
HELP_REPLY = """
**Aprobar y enviar.** Aprueba el borrador tal como lo ves y lo ejecuta. Si es un reembolso, la política
se vuelve a validar y se registra una sola vez. Si cambiaste el texto o el monto, primero se guarda como
versión nueva y se aprueba esa versión.

**Guardar cambios.** Guarda tu edición como una versión nueva del borrador, sin enviar.

**Rechazar.** Descarta el borrador. No se envía ni se reembolsa nada; después podés generar otro.

**Comentario del supervisor.** Opcional, salvo en reembolsos de alto monto (más de 300.000 ARS), donde
es obligatorio para aprobar.

**Monto.** Podés bajarlo. Si lo subís por encima de lo que permite la política, el reembolso se frena.
Si cambiás el monto, corregí también el texto.
"""
HELP_INSPECT = """
**Inspector de IA.** La barra superior resume la corrida: decisor o modelo, llamadas al LLM, tokens,
tiempo y motivo de parada. Pestañas:
- **Pasos**: una fila por tool que pidió el modelo (tipo, estado, intentos, latencia). Abrí un paso
  para ver los argumentos que propuso el modelo y lo que respondió el runtime.
- **Consola**: registro de eventos: carga de la skill, pedido de aprobación, ediciones, decisión del
  supervisor y ejecución.
- **HITL**: la acción propuesta, con su versión, el hash de los argumentos y la clave de idempotencia,
  más la última decisión humana y el resultado.
- **Prompt**: las instrucciones de sistema (reglas, remitente verificado, skill) y el correo como dato.
- **Raw**: el JSON completo del run y de la traza.
"""


def esc(value) -> str:
    return html.escape(str(value))


def tour_go(step: int | None) -> None:
    st.session_state.tour = step if step is not None and 0 <= step < len(TOUR) else None
    if st.session_state.tour is not None and not st.session_state.get("selected"):
        st.session_state.selected = st.session_state.get("first_id")  # el tutorial necesita un correo abierto


def open_mail(thread_id: str) -> None:
    call_api("PATCH", f"/cases/{thread_id}", json={"read": True})
    st.session_state.selected = thread_id


def mark_unread(thread_id: str) -> None:
    call_api("PATCH", f"/cases/{thread_id}", json={"read": False})
    st.session_state.selected = None  # se cierra, como en un cliente de correo


def set_important(thread_id: str, value: bool) -> None:
    call_api("PATCH", f"/cases/{thread_id}", json={"important": value})


def toggle_inspector() -> None:
    st.session_state.inspector = not st.session_state.get("inspector", False)


def decision_payload(action: dict, kind: str, **extra) -> dict:
    return {"decision": kind, "actor": "supervisor", "action_id": action["action_id"],
            "proposal_version": action["version"], "args_hash": action["args_hash"], **extra}


def reply_of(run: dict) -> tuple[str, str, str]:
    """(asunto, cuerpo, campo editable) del borrador de un run."""
    action = run["pending_action"]
    args = action["args"]
    if action["tool_name"] == "issue_refund":
        return "Re: " + run["context_capsule"].get("subject", ""), args["reply_body"], "reply_body"
    return args["subject"], args["body"], "body"


# --------------------------------------------------------------------------- #
# Ventana del borrador: aprobar, editar o rechazar
# --------------------------------------------------------------------------- #
def render_reply(run: dict) -> None:
    action = run["pending_action"]
    args = action["args"]
    run_id = run["run_id"]
    is_refund = action["tool_name"] == "issue_refund"
    subject, body, body_key = reply_of(run)
    editable = run["status"] == "waiting_for_approval"
    widget = f"{run_id}-v{action['version']}"  # al cambiar la versión, los campos toman el borrador nuevo

    head, tip = st.columns([8, 1], vertical_alignment="center")
    head.markdown(f"**Para:** {args['recipient']}  \n**Asunto:** {subject}")
    with tip.popover("?", help="Ayuda de esta ventana", key="qhelp-reply"):
        st.markdown(HELP_REPLY)
    amount = None
    if is_refund:
        amount = st.number_input("Monto a reembolsar (ARS)", min_value=0.0, value=float(args["amount"]),
                                 step=1000.0, disabled=not editable, key=f"amount-{widget}")
        if action["risk_level"] == "high":
            st.warning("Reembolso de alto monto: el comentario del supervisor es obligatorio para aprobar.")
    text = st.text_area("Respuesta al cliente", body, height=220, disabled=not editable, key=f"body-{widget}")
    st.caption(f"Borrador versión {action['version']}. No se envía ni se reembolsa nada hasta que lo apruebes."
               + (" Si cambiás el monto, ajustá también el texto." if is_refund else ""))
    inspector_label = "Ocultar inspector" if st.session_state.get("inspector") else "Inspeccionar IA"
    inspector_help = "Abre o cierra el panel técnico con lo que hizo el agente."

    if not editable:
        st.button(inspector_label, on_click=toggle_inspector, help=inspector_help, key="inspect-readonly")
        return

    comment = st.text_input("Comentario del supervisor", key=f"comment-{widget}")
    bar = st.container(horizontal=True)
    do_approve = bar.button("Aprobar y enviar", type="primary",
                            help="Aprueba el borrador como se ve y lo ejecuta. Los cambios se guardan antes como versión nueva.")
    do_save = bar.button("Guardar cambios", help="Guarda tu edición como versión nueva del borrador, sin enviar.")
    do_reject = bar.button("Rechazar", help="Descarta el borrador. No se envía ni se reembolsa nada.")
    bar.button(inspector_label, on_click=toggle_inspector, help=inspector_help, key="inspect-dialog")

    edited = {}
    if text != body:
        edited[body_key] = text
    if is_refund and float(amount) != float(args["amount"]):
        edited["amount"] = float(amount)

    if do_save:
        if not edited:
            st.info("No hay cambios para guardar.")
        elif call_api("POST", f"/runs/{run_id}/decisions",
                      json=decision_payload(action, "edit", edited_args=edited, comment=comment)):
            st.rerun(scope="fragment")  # muestra la versión nueva, que hay que aprobar

    if do_approve:
        if action["risk_level"] == "high" and not comment.strip():
            st.error("Falta el comentario del supervisor.")
            return
        if edited:  # una edición crea una versión nueva; se aprueba esa versión, no la anterior
            updated = call_api("POST", f"/runs/{run_id}/decisions",
                               json=decision_payload(action, "edit", edited_args=edited, comment=comment))
            if not updated:
                return
            action = updated["pending_action"]
        if call_api("POST", f"/runs/{run_id}/decisions", json=decision_payload(action, "approve", comment=comment)):
            call_api("POST", f"/runs/{run_id}/resume")  # revalida la política y ejecuta
            st.rerun()

    if do_reject and call_api("POST", f"/runs/{run_id}/decisions",
                              json=decision_payload(action, "reject", comment=comment)):
        st.rerun()


# --------------------------------------------------------------------------- #
# Inspector de IA: panel lateral técnico
# --------------------------------------------------------------------------- #
def kv_table(rows: dict) -> str:
    cells = "".join(f'<tr><td class="k">{esc(k)}</td><td>{esc(v)}</td></tr>' for k, v in rows.items())
    return f'<table class="dt">{cells}</table>'


def status_bar(run: dict) -> str:
    capsule = run.get("context_capsule", {})
    usage = capsule.get("usage") or {}
    status_class = {"completed": "dt-ok", "failed": "dt-err", "rejected": "dt-err"}.get(run["status"], "dt-warn")
    fields = [
        ("run", run["run_id"], ""), ("status", run["status"], status_class),
        ("decider", capsule.get("decider", "?"), ""), ("model", capsule.get("model") or "none (reglas offline)", ""),
        ("llm_calls", usage.get("calls", 0), ""),
        ("tokens_in", usage.get("input_tokens", 0), ""), ("tokens_out", usage.get("output_tokens", 0), ""),
        ("agent_s", capsule.get("elapsed_s", "?"), ""), ("quota_wait_s", round(usage.get("waited_s", 0), 1), ""),
        ("stop", capsule.get("stop_reason"), ""), ("skill", capsule.get("skill"), ""),
        ("escalated", str(bool(capsule.get("escalated"))).lower(), ""),
    ]
    return '<div class="dt-bar">' + '<span class="sep">|</span>'.join(
        f'<span class="f"><span class="k">{esc(k)}=</span><span class="{c}">{esc(v)}</span></span>'
        for k, v, c in fields) + "</div>"


def steps_table(trace: list[dict]) -> str:
    rows = []
    for item in trace:
        payload = item.get("payload", {})
        if item["event"] == "observation":
            obs = payload.get("observation", {})
            meta = obs.get("metadata", {})
            state = '<span class="dt-ok">ok</span>' if obs.get("ok") else \
                f'<span class="dt-err">error:{esc(meta.get("error_type", "?"))}</span>'
            latency = f'{meta["latency_ms"]:.2f}' if "latency_ms" in meta else '<span class="dt-dim">n/a</span>'
            rows.append(f'<tr><td>{esc(payload.get("step"))}</td><td>{esc(payload.get("tool"))}</td>'
                        f'<td>{esc(meta.get("kind", "-"))}</td><td>{state}</td>'
                        f'<td>{esc(meta.get("attempt", meta.get("attempts", "?")))}</td><td>{latency}</td></tr>')
        elif item["event"] == "decision" and payload.get("decision", {}).get("action") == "final":
            rows.append(f'<tr><td>{esc(payload.get("step"))}</td><td>final_answer</td><td>llm</td>'
                        '<td><span class="dt-dim">end</span></td><td>-</td><td>-</td></tr>')
    head = "<tr><th>#</th><th>tool</th><th>kind</th><th>status</th><th>attempts</th><th>tool_ms</th></tr>"
    return f'<table class="dt">{head}{"".join(rows)}</table>'


def console_lines(run: dict) -> str:
    capsule = run.get("context_capsule", {})
    lines = [f'skill     {e.get("event")} {e.get("skill")}@{e.get("version")}' for e in capsule.get("skill_events", [])]
    lines.append(f'agent     tools={capsule.get("tools_used")} stop={capsule.get("stop_reason")}')
    for e in run.get("events", []):
        detail = " ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in e.items()
                          if k not in ("event", "timestamp", "event_id"))
        lines.append(f'{e["timestamp"][11:23]}  {e["event"]}  {detail}')
    if run.get("result"):
        lines.append("result    " + json.dumps(run["result"], ensure_ascii=False))
    return "\n".join(lines)


def render_inspector(run: dict, slot: str) -> None:
    """Panel técnico de una corrida. ``slot`` distingue el panel de la página del de la ventana."""
    capsule = run.get("context_capsule", {})
    action = run.get("pending_action")
    trace = call_api("GET", f"/runs/{run['run_id']}/trace") or []

    with st.container(key=f"inspector-{slot}"):
        bar = st.container(horizontal=True, vertical_alignment="center")
        bar.html('<span class="dt-title">INSPECTOR DE IA</span>', width="stretch")
        with bar.popover("?", help="Ayuda del inspector", key=f"qhelp-inspector-{slot}"):
            st.markdown(HELP_INSPECT)
        bar.button("X", on_click=toggle_inspector, help="Cerrar el inspector", key=f"qclose-{slot}")
        st.html(status_bar(run))

        steps, console, hitl, prompt, raw = st.tabs(["Pasos", "Consola", "HITL", "Prompt", "Raw"])
        with steps:
            st.html(steps_table(trace))
            for item in trace:
                payload = item.get("payload", {})
                if item["event"] == "observation":
                    with st.expander(f'#{payload.get("step")} {payload.get("tool")}'):
                        st.markdown("request · argumentos que propuso el modelo")
                        st.json(payload.get("arguments", {}))
                        st.markdown("response · observación del runtime")
                        st.json(payload.get("observation", {}))
                elif item["event"] == "decision" and payload.get("decision", {}).get("action") == "final":
                    with st.expander(f'#{payload.get("step")} final_answer'):
                        st.code(payload["decision"].get("final_answer") or "", language=None, wrap_lines=True)
        with console:
            st.code(console_lines(run), language=None)
        with hitl:
            if action:
                st.html(kv_table({
                    "tool_name": action["tool_name"], "risk_level": action["risk_level"],
                    "version": action["version"], "action_id": action["action_id"],
                    "args_hash": action["args_hash"], "idempotency_key": action["idempotency_key"],
                    "rationale": action["rationale"], "evidence_used": ", ".join(action["evidence_used"]),
                }))
                st.markdown("pending_action.args")
                st.json(action["args"])
            else:
                st.markdown("El agente no dejó ninguna acción para aprobar.")
            st.markdown("last_decision")
            st.json(run.get("last_decision") or {})
            st.markdown("result")
            st.json(run.get("result") or {})
        with prompt:
            st.markdown("system · reglas, remitente verificado, preferencias y skill (el decisor offline no lo usa)")
            st.code(capsule.get("system_prompt") or "no disponible", language="markdown", wrap_lines=True)
            st.markdown("user · correo del cliente, delimitado como dato no confiable")
            st.code(f'<<<CORREO_CLIENTE\n{run["user_message"]}\nCORREO_CLIENTE>>>', language=None, wrap_lines=True)
        with raw:
            st.markdown("run")
            st.json(run, expanded=1)
            st.markdown("trace")
            st.json(trace, expanded=False)


APPROVAL_LABELS = {"draft": "Solo borradores (el supervisor aprueba)",
                   "no_refund": "Enviar respuestas sin reembolso; reembolsos a aprobación",
                   "all": "Aprobar y enviar todo, reembolsos incluidos"}
SCHEDULE_LABELS = {"arrival": "A medida que llegan", "interval": "Cada cierto tiempo", "daily": "A una hora fija"}


def save_autopilot() -> None:
    """Guarda en el backend la configuración que quedó en los widgets de la ventana."""
    state = st.session_state
    changes = {"enabled": state["ap-enabled"], "approval": state["ap-approval"], "schedule": state["ap-schedule"]}
    if "ap-every" in state:  # solo se muestra con "cada cierto tiempo"
        changes["every_min"] = int(state["ap-every"])
    if "ap-at" in state:  # solo se muestra con "a una hora fija"
        changes["at"] = state["ap-at"].strftime("%H:%M")
    call_api("PUT", "/autopilot", json=changes)


@st.dialog("Programar IA", width="medium", on_dismiss="rerun")
def schedule_dialog() -> None:
    """Ventana de configuración: qué aprueba la IA por su cuenta y cuándo procesa la bandeja."""
    config = call_api("GET", "/autopilot")  # se relee en cada interacción de la ventana
    if not config:
        return
    st.caption("La IA procesa los correos sin responder. Acá se define cuándo lo hace y qué puede enviar sola.")
    st.toggle("Activar programación", value=config["enabled"], key="ap-enabled", on_change=save_autopilot,
              help="Si está apagada, la IA solo procesa la bandeja al tocar «Procesar ahora».")
    st.selectbox("Qué hace con cada correo", list(APPROVAL_LABELS), format_func=APPROVAL_LABELS.get,
                 index=list(APPROVAL_LABELS).index(config["approval"]), key="ap-approval", on_change=save_autopilot)
    if config["approval"] == "all":
        st.warning("Sin supervisor: los reembolsos se ejecutan solos. La política igual se valida al ejecutar.")
    st.selectbox("Cuándo", list(SCHEDULE_LABELS), format_func=SCHEDULE_LABELS.get,
                 index=list(SCHEDULE_LABELS).index(config["schedule"]), key="ap-schedule", on_change=save_autopilot)
    if config["schedule"] == "interval":
        st.number_input("Cada (minutos)", 1, 1440, config["every_min"], key="ap-every", on_change=save_autopilot)
    elif config["schedule"] == "daily":
        st.time_input("Hora", datetime.strptime(config["at"], "%H:%M").time(), key="ap-at",
                      on_change=save_autopilot)
    if config["enabled"] and config["next_run"]:
        st.caption(f'Próxima corrida: {config["next_run"]}')
    if config["running"]:
        st.info("Procesando correos… Con Gemini puede tardar varios minutos.")
        st.button("Actualizar", icon=":material/refresh:", key="ap-refresh")
    elif st.button("Procesar ahora", type="primary", icon=":material/play_arrow:", key="ap-run",
                   help="Procesa ya todos los correos sin responder, con la opción elegida arriba."):
        if call_api("POST", "/autopilot/run"):
            time.sleep(1.5)  # con el decisor offline alcanza para que termine antes de refrescar
            st.rerun()
    last = config.get("last")
    if last:
        trigger = {"manual": "manual", "arrival": "al llegar un correo", "interval": "por intervalo",
                   "daily": "hora fija"}.get(last["trigger"], last["trigger"])
        st.caption(f'Última corrida ({trigger}, {last["at"].replace("T", " ")}): {last["processed"]} procesados, '
                   f'{last["drafts"]} borradores, {last["sent"]} respuestas enviadas, {last["refunds"]} reembolsos, '
                   f'{last["failed"]} con problemas.')
        for err in last["errors"][:3]:
            st.caption(f":red[{err}]")


@st.dialog("Responder", width="medium")
def manual_dialog(mail: dict) -> None:
    st.markdown(f'**Para:** {mail["customer_email"]}  \n**Asunto:** Re: {mail["subject"]}')
    text = st.text_area("Respuesta al cliente", height=220, placeholder="Escribí la respuesta…",
                        key=f'manual-{mail["thread_id"]}')
    st.caption("Respuesta manual, sin IA. No incluye reembolsos: esos pasan por el agente y la política. "
               "Dry-run: no se envía ningún correo.")
    if st.button("Enviar", type="primary", icon=":material/send:"):
        if len(text.strip()) < 10:
            st.error("Escribí al menos 10 caracteres.")
        elif call_api("POST", f'/cases/{mail["thread_id"]}/reply', json={"body": text.strip()}):
            st.rerun()


@st.dialog("Respuesta propuesta por la IA", width="large", on_dismiss="rerun")
def reply_dialog(run_id: str) -> None:
    run = call_api("GET", f"/runs/{run_id}")
    if not run:
        return
    if st.session_state.get("inspector"):  # inspector acoplado a la derecha del borrador
        left, right = st.columns([5, 6], gap="medium")
        with left:
            render_reply(run)
        with right:
            render_inspector(run, "dialog")
    else:
        render_reply(run)


# --------------------------------------------------------------------------- #
# Bandeja de entrada y lectura del correo
# --------------------------------------------------------------------------- #
ready = call_api("GET", "/health/ready")
cases = call_api("GET", "/cases")
if not cases:
    st.stop()
by_id = {c["thread_id"]: c for c in cases}
if st.session_state.get("selected") not in by_id:
    st.session_state.selected = None  # como en un cliente de correo, al entrar no hay nada abierto
st.session_state.first_id = cases[0]["thread_id"]
st.session_state.setdefault("inspector", False)

llm = "Gemini" if (ready or {}).get("llm") == "gemini" else "decisor offline"
st.session_state.setdefault("tour", None)
tour = st.session_state.tour
tour_zone = TOUR[tour][0] if tour is not None else None

dialog_open = False
title, tools_slot = st.columns([10, 5], vertical_alignment="center")
title.title("Postventa · Nexo Electro")
tools = tools_slot.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center")
tools.button("?", help="Tutorial", key="qhelp-main", on_click=tour_go, args=(0,))
if tools.button("Programar IA", icon=":material/settings:", key="schedule-open",
                help="Configurar cuándo la IA procesa la bandeja y qué puede enviar sin aprobación."):
    dialog_open = True
    schedule_dialog()
st.caption(f"Buzón {BUZON} · IA: {llm} · Dry-run: no se envía ningún correo ni se mueve dinero.")

show_inspector = st.session_state.inspector or tour_zone == "inspector"  # el tutorial lo abre para mostrarlo
if show_inspector:
    inbox, reader, dock = st.columns([1.1, 1.8, 2.3], gap="medium")
else:
    inbox, reader = st.columns([1, 2], gap="large")
    dock = None


def answered(case: dict) -> bool:
    return (case["last_run"] or {}).get("status") == "completed"


with inbox, st.container(key="zone-inbox"):
    unread = sum(1 for c in cases if not c["read"])
    st.subheader("Bandeja de entrada" + (f" ({unread})" if unread else ""))
    choice = st.segmented_control("Filtro", FILTROS, default="Todos", key="filter",
                                  label_visibility="collapsed") or "Todos"
    shown = [c for c in cases if choice == "Todos" or answered(c) == (choice == "Respondidos")]
    with st.container(key="inbox-list"):
        if not shown:
            st.caption("No hay correos con este filtro.")
        for c in shown:
            # Marcas a la derecha de la fila (el CSS las alinea): estrella de importante y punto de no leído.
            marks = (" :orange-badge[★]" if c["important"] else "") + (" :blue-badge[●]" if not c["read"] else "")
            sender, subject = c["customer_email"], c["subject"]
            if not c["read"]:  # no leído: en negrita
                sender, subject = f"**{sender}**", f"**{subject}**"
            label = f"{sender}{marks}  \n{subject}"
            note = ESTADOS.get((c["last_run"] or {}).get("status"))
            if note:
                label += f"  \n:{note[1]}[{note[0]}]"
            selected = c["thread_id"] == st.session_state.selected
            st.button(label, key=f'{"mailsel" if selected else "mail"}-{c["thread_id"]}', width="stretch",
                      on_click=open_mail, args=(c["thread_id"],))

with reader:
    mail = by_id.get(st.session_state.selected)
    last = mail["last_run"] if mail else None
    run = call_api("GET", f'/runs/{last["run_id"]}') if last else None
    status = run["status"] if run else None

    # Barra de acciones arriba y panel de lectura de alto fijo debajo.
    with st.container(key="zone-actions"):
        bar_left, bar_right = st.columns([5, 1], vertical_alignment="center")
    actions = bar_left.container(horizontal=True)
    flags = bar_right.container(horizontal=True, horizontal_alignment="right", gap="small")
    zone_mail = st.container(key="zone-mail")

    if mail is None:
        actions.caption("Ningún correo abierto.")
        zone_mail.markdown("Elegí un correo de la bandeja para leerlo.")
    else:
        with zone_mail:
            st.subheader(mail["subject"])
            st.caption(f'De: {mail["customer_email"]} · Para: {BUZON} · {mail["thread_id"]}')
            st.write(mail["body"])
            if status == "completed":
                subject, body, _ = reply_of(run)
                st.divider()
                manual = run["context_capsule"].get("manual")
                st.markdown("##### " + ("Respuesta manual" if manual else "Respuesta aprobada (borrador de la IA)"))
                st.caption(f'De: {BUZON} · Para: {mail["customer_email"]} · {subject} · Dry-run: no se envió')
                st.write(body)
                refund = (run.get("result") or {}).get("refund")
                if refund:
                    st.success(f'Reembolso registrado: {refund["amount"]:.0f} ARS del pedido {refund["order_id"]}.')
            elif status == "waiting_for_approval":
                st.info("Hay un borrador de la IA pendiente de tu aprobación.")
            elif status == "approved_pending_policy":
                st.info("El borrador está aprobado y falta enviarlo.")
            elif status == "rejected":
                st.warning("Rechazaste el borrador de la IA. No se envió ni se reembolsó nada.")
            elif status == "failed":
                result = run.get("result") or {}
                st.error("No se ejecutó nada. " + (
                    result.get("reason") or f'El agente no cerró el caso ({result.get("stop_reason")}).'))

        if status in (None, "rejected", "failed"):
            if actions.button("Responder", icon=":material/reply:",
                              help="Escribir la respuesta a mano, sin IA y sin reembolso."):
                dialog_open = True
                manual_dialog(mail)
            if actions.button("Generar respuesta con IA", type="primary", icon=":material/auto_awesome:",
                              help="El agente prepara un borrador. No envía ni reembolsa nada sin tu aprobación."):
                with st.spinner("La IA está leyendo el correo y consultando los sistemas…"):
                    created = call_api("POST", "/runs", json={"thread_id": mail["thread_id"]})
                if created and created.get("pending_action"):
                    dialog_open = True
                    reply_dialog(created["run_id"])
                elif created:  # el agente no cerró el caso: se muestra el motivo y el inspector
                    st.session_state.inspector = True
                    st.rerun()
        if status == "waiting_for_approval" and actions.button(
                "Revisar borrador", type="primary", icon=":material/auto_awesome:",
                help="Abre el borrador de la IA para aprobarlo, editarlo o rechazarlo."):
            dialog_open = True
            reply_dialog(run["run_id"])
        if status == "approved_pending_policy" and actions.button("Enviar", type="primary", icon=":material/send:"):
            if call_api("POST", f'/runs/{run["run_id"]}/resume'):
                st.rerun()
        # Marcas del correo, a la derecha de la barra: importante y no leído.
        flags.button("", icon=":material/star:", on_click=set_important, args=(mail["thread_id"], not mail["important"]),
                     key="flag-important-on" if mail["important"] else "flag-important-off",
                     help="Quitar la marca de importante" if mail["important"] else "Marcar como importante")
        flags.button("", icon=":material/mark_email_unread:", on_click=mark_unread, args=(mail["thread_id"],),
                     key="flag-unread", help="Marcar como no leído")
        if run:
            actions.button("Ocultar inspector" if st.session_state.inspector else "Inspeccionar IA",
                           icon=":material/terminal:", on_click=toggle_inspector, key="inspect-page",
                           help="Abre o cierra el panel técnico con lo que hizo el agente.")

# El inspector se acopla a la derecha, como el de un navegador. Con la ventana abierta se muestra dentro de ella.
if dock is not None and not dialog_open:
    with dock:
        if run:
            render_inspector(run, "page")
        else:
            with st.container(key="inspector-empty"):
                st.html('<span class="dt-title">INSPECTOR DE IA</span>')
                st.markdown("Sin datos: abrí un correo que ya haya sido procesado por la IA.")
                st.button("X", on_click=toggle_inspector, help="Cerrar el inspector", key="qclose-empty")

# --------------------------------------------------------------------------- #
# Tutorial: recorre la página paso a paso y resalta la zona de cada paso
# --------------------------------------------------------------------------- #
if tour is not None:
    zone, heading, text = TOUR[tour]
    selectors = {"zone-inbox": ".st-key-zone-inbox", "zone-mail": ".st-key-zone-mail",
                 "zone-actions": ".st-key-zone-actions", "inspector": '[class*="st-key-inspector-"]',
                 "schedule": ".st-key-schedule-open"}
    rules = []
    for name, selector in selectors.items():
        if zone is None:
            continue
        if name == zone:
            rules.append(f"{selector} {{outline: 2px solid #8ab4f8; outline-offset: 8px; border-radius: 6px;}}")
        else:
            rules.append(f"{selector} {{opacity: 0.25;}}")
    if zone == "inspector":  # la tarjeta se corre a la izquierda para no tapar el panel
        rules.append(".st-key-tour-card {right: auto; left: 1.5rem;}")
    st.markdown(f"<style>{' '.join(rules)}</style>", unsafe_allow_html=True)
    with st.container(key="tour-card"):
        st.caption(f"Tutorial · paso {tour + 1} de {len(TOUR)}")
        st.markdown(f"**{heading}**")
        st.markdown(text)
        nav = st.container(horizontal=True)
        nav.button("Anterior", on_click=tour_go, args=(tour - 1,), disabled=tour == 0, key="tour-prev")
        if tour < len(TOUR) - 1:
            nav.button("Siguiente", type="primary", on_click=tour_go, args=(tour + 1,), key="tour-next")
        nav.button("Cerrar" if tour < len(TOUR) - 1 else "Terminar", on_click=tour_go, args=(None,), key="tour-close")
