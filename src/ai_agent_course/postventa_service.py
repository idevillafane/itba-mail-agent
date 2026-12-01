"""Servicio de aplicación del TFI: orquesta agente, HITL, estado y trazas.

Sigue la estructura de ``class14_service.CourseApplication`` (Clase 14): una
fachada que usan la API HTTP, los tests y las evals. ``hitl.py`` (Clase 11) es
la fuente de verdad de estados, versiones y hashes de aprobación.

Flujo: ``start`` corre el agente (Clase 9) con la skill (Clase 10) y la memoria
del cliente, y deja una ``ProposedAction`` en ``waiting_for_approval``. Un
supervisor llama ``decide`` (approve | edit | reject) y, si aprobó, ``resume``
revalida la política y ejecuta el efecto de forma idempotente.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .agent_loop import run_basic_agent, sanitize_for_trace
from .hitl import (
    AgentRunState, JsonCheckpointStore, add_event, apply_human_decision, canonical_hash,
    mark_policy_authorized, mark_policy_denied, prepare_action,
)
from .memory import MemoryScope, MemoryStore
from .postventa_data import ALTO_MONTO_ARS, compute_eligibility, load_support_case
from .postventa_decider import (
    GeminiDecider, RuleDecider, build_system_prompt, wrap_untrusted,
)
from .postventa_tools import PROJECT_ID, PostventaToolbox
from .runtime import JsonlTraceStore
from .settings import Settings
from .skills import SkillLoader

EDITABLE = {"issue_refund": {"amount", "reply_body"}, "send_reply": {"subject", "body"}}
SKILL_NAME = "postventa-politicas"


class RefundArgs(BaseModel):
    """Contrato del efecto de reembolso (validado de nuevo al ejecutar)."""
    model_config = ConfigDict(extra="forbid", strict=True)
    order_id: str = Field(pattern=r"^ORD-\d{4}$")
    recipient: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    amount: float = Field(gt=0)
    reason: str
    reply_body: str = Field(min_length=20, max_length=3000)


class ReplyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    order_id: str | None = None
    recipient: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=10, max_length=3000)


DeciderFactory = Callable[..., Callable]


class PostventaApplication:
    """Fachada común para API, tests y evals.

    Args:
        project_dir: Raíz con ``data/`` y ``skills/``.
        runtime_dir: Carpeta de estado durable (checkpoints, ledger, memoria, trazas).
        settings: Configuración; si ``use_real_gemini`` está activo se usa Gemini.
        carrier_url: URL del servicio externo del transportista.
        decider_factory: Permite inyectar otro decisor (tests, evals, Gemini).
    """

    def __init__(
        self,
        project_dir: str | Path,
        runtime_dir: str | Path,
        *,
        settings: Settings | None = None,
        carrier_url: str = "http://127.0.0.1:8001",
        decider_factory: DeciderFactory | None = None,
        http_client: httpx.Client | None = None,
        memory_store: MemoryStore | None = None,
        carrier_mcp: Any = None,
    ):
        self.project_dir = Path(project_dir).resolve()
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.settings = settings or Settings()
        self.store = JsonCheckpointStore(self.runtime_dir / "runs.json")
        self.traces = JsonlTraceStore(self.runtime_dir / "traces.jsonl")
        self.toolbox = PostventaToolbox(
            self.project_dir, self.runtime_dir, carrier_url=carrier_url,
            http_client=http_client, memory_store=memory_store, carrier_mcp=carrier_mcp,
        )
        self.skills = SkillLoader(self.project_dir / "skills")
        self.decider_factory = decider_factory or self._default_decider_factory
        self.outbox_path = self.runtime_dir / "outbox.json"
        self.mailbox_path = self.runtime_dir / "mailbox.json"  # marcas de la bandeja: leído, importante
        # RLock no reemplaza una base transaccional entre procesos: se usa 1 worker (Clase 14).
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ utils
    def _trace(self, run_id: str, thread_id: str, event: str, payload: dict) -> None:
        self.traces.append(run_id=run_id, session_id=thread_id, event=event, payload=sanitize_for_trace(payload))

    def _default_decider_factory(self, customer_email, system_prompt, declarations):
        if self.settings.use_real_gemini:
            return GeminiDecider(self.settings, system_prompt, declarations)
        return RuleDecider(customer_email)

    def _append_outbox(self, record: dict) -> None:
        items = json.loads(self.outbox_path.read_text(encoding="utf-8")) if self.outbox_path.exists() else []
        items.append(record)
        self.outbox_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------ casos
    def cases(self) -> list[dict]:
        """Bandeja de entrada: cada correo con su cuerpo y el estado de su último run."""
        threads, _ = load_support_case(self.project_dir)
        with self.lock:
            runs = json.loads(self.store.path.read_text(encoding="utf-8"))
        latest: dict[str, dict] = {}
        for run_id, item in runs.items():  # orden de inserción: el run más nuevo de cada correo queda último
            latest[item["state"]["thread_id"]] = {"run_id": run_id, "status": item["state"]["status"]}
        flags = self._flags()
        return [{"thread_id": t["thread_id"], "subject": t["subject"], "customer_email": t["customer_email"],
                 "body": "\n\n".join(m["body"] for m in t["messages"]), "last_run": latest.get(t["thread_id"]),
                 "read": bool(flags.get(t["thread_id"], {}).get("read")),
                 "important": bool(flags.get(t["thread_id"], {}).get("important"))}
                for t in threads]

    def _flags(self) -> dict:
        return json.loads(self.mailbox_path.read_text(encoding="utf-8")) if self.mailbox_path.exists() else {}

    def _thread(self, thread_id: str) -> dict:
        threads, _ = load_support_case(self.project_dir)
        thread = next((t for t in threads if t["thread_id"] == thread_id), None)
        if thread is None:
            raise KeyError(f"Caso desconocido: {thread_id}")
        return thread

    def set_flags(self, thread_id: str, *, read: bool | None = None, important: bool | None = None) -> dict:
        """Marca un correo como leído o no leído, importante o no. Es estado de la bandeja, no del agente."""
        self._thread(thread_id)
        with self.lock:
            flags = self._flags()
            current = flags.setdefault(thread_id, {"read": False, "important": False})
            if read is not None:
                current["read"] = read
            if important is not None:
                current["important"] = important
            self.mailbox_path.write_text(json.dumps(flags, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"thread_id": thread_id, **current}

    # ------------------------------------------------------- respuesta manual
    def manual_reply(self, thread_id: str, body: str, actor: str = "supervisor") -> AgentRunState:
        """Respuesta escrita por una persona, sin agente.

        No hay LLM ni tools, y nunca incluye un reembolso. Pasa por el mismo camino que un
        borrador de la IA (acción ``send_reply``, aprobación, ejecución), así queda registrada
        con los mismos eventos y en la misma bandeja de salida.
        """
        thread = self._thread(thread_id)
        email = thread["customer_email"]
        state = AgentRunState(thread_id=thread_id, user_message=" ".join(m["body"] for m in thread["messages"]))
        args = ReplyArgs(order_id=None, recipient=email, subject="Re: " + thread["subject"], body=body).model_dump()
        capsule = {"customer_email": email, "subject": thread["subject"], "manual": True, "decider": "humano",
                   "skill": None, "tools_used": [], "stop_reason": "manual_reply", "escalated": False, "usage": None}
        state = prepare_action(state, tool_name="send_reply", args=args, evidence_used=[], risk_level="low",
                               rationale="Respuesta escrita por el supervisor, sin IA.")
        state.context_capsule = capsule
        with self.lock:
            state = self.store.save(state)
        action = state.pending_action
        self.decide(state.run_id, {
            "decision": "approve", "actor": actor, "action_id": action.action_id,
            "proposal_version": action.version, "args_hash": action.args_hash, "comment": "Respuesta manual"})
        return self.resume(state.run_id)

    # ------------------------------------------------------------------ start
    def start(self, thread_id: str, user_message: str | None = None) -> AgentRunState:
        """Corre el agente sobre un correo y deja el run esperando aprobación."""
        threads, _ = load_support_case(self.project_dir)
        thread = next((t for t in threads if t["thread_id"] == thread_id), None)
        if thread is None:
            raise KeyError(f"Caso desconocido: {thread_id}")
        email = thread["customer_email"]  # remitente verificado por la app, no por el modelo
        text = user_message or " ".join(m["body"] for m in thread["messages"])

        state = AgentRunState(thread_id=thread_id, user_message=text)
        ctx = self.toolbox.context_for(email, state.run_id)

        # Skill (Clase 10): metadata -> elección -> carga de instrucciones.
        self.skills.reset_trace()
        selection = self.skills.choose(thread["subject"] + " " + text)
        skill = self.skills.load(selection.selected) if selection.selected else None

        # Memoria persistente del cliente, con aislamiento por scope.
        prefs = self.toolbox.memory.retrieve(
            scope=MemoryScope(user_id=email, project_id=PROJECT_ID), kinds={"preference"}, limit=4)
        prefs = [{"key": p["key"], "value": p["value"]} for p in prefs]

        system_prompt = build_system_prompt(skill["instructions"] if skill else None, prefs, email)
        declarations = self.toolbox.declarations(ctx)
        decider = self.decider_factory(email, system_prompt, declarations)

        started = time.perf_counter()
        result = run_basic_agent(
            wrap_untrusted(text), self.toolbox.registry, decider, max_steps=8,
            max_seconds=120.0 if self.settings.use_real_gemini else 60.0,
            context=ctx, policy=self.toolbox.policy, max_tool_calls=8,
        )
        for item in result["trace"]:
            self._trace(state.run_id, thread_id, item["event"], item)

        tools_used = [o.metadata.get("tool") for o in result["observations"]]
        proposal = next((o.metadata["proposal"] for o in result["observations"]
                         if o.ok and "proposal" in o.metadata), None)
        escalated = any(o.metadata.get("escalated") for o in result["observations"])
        capsule = {
            "customer_email": email, "subject": thread["subject"], "skill": selection.selected,
            "skill_reason": selection.reason, "skill_events": list(self.skills.events),
            "preferences": prefs, "tools_used": tools_used, "stop_reason": result["stop_reason"],
            "escalated": escalated, "usage": getattr(decider, "usage", None),
            # Datos para inspeccionar la corrida: qué decisor actuó, con qué instrucciones y cuánto tardó.
            "decider": type(decider).__name__, "model": getattr(decider, "model", None),
            "elapsed_s": round(time.perf_counter() - started, 2), "system_prompt": system_prompt,
        }
        state.context_capsule = capsule

        if proposal and proposal["action"] == "issue_refund":
            args = {"order_id": proposal["order_id"], "recipient": proposal["recipient"],
                    "amount": proposal["amount"], "reason": proposal["reason"],
                    "reply_body": proposal["reply_body"]}
            risk = "high" if proposal.get("high_value") else "medium"
            action = "issue_refund"
            rationale = "Reembolso elegible según la política; requiere aprobación humana."
        elif result["stop_reason"] == "final_answer" or proposal:
            body = proposal["reply_body"] if proposal else (result["answer"] or "")
            args = {"order_id": (proposal or {}).get("order_id"), "recipient": email,
                    "subject": "Re: " + thread["subject"], "body": body}
            risk = "low"
            action = "send_reply"
            rationale = "Respuesta al cliente preparada por el agente; requiere aprobación."
        else:
            # El agente no pudo cerrar: falla de forma segura, sin ejecutar ni proponer nada.
            state.status = "failed"
            state.result = {"status": "failed_safe", "stop_reason": result["stop_reason"]}
            add_event(state, "run_failed_safe", stop_reason=result["stop_reason"])
            with self.lock:
                return self.store.save(state)

        state = prepare_action(state, tool_name=action, args=args, rationale=rationale,
                               evidence_used=[f"tool:{t}" for t in tools_used], risk_level=risk)
        state.context_capsule = capsule
        with self.lock:
            return self.store.save(state)

    # ------------------------------------------------------------- consultas
    def read(self, run_id: str) -> AgentRunState:
        with self.lock:
            return self.store.load(run_id)

    def events(self, run_id: str) -> list[dict]:
        return self.read(run_id).events

    def trace(self, run_id: str) -> list[dict]:
        return [e for e in self.traces.read_all() if e.get("run_id") == run_id]

    # ----------------------------------------------------------------- decide
    def decide(self, run_id: str, payload: dict) -> AgentRunState:
        """Aplica approve | edit | reject validando versión y hash (Clase 11)."""
        with self.lock:
            state = self.store.load(run_id)
            action = state.pending_action
            if action is None:
                raise ValueError("El run no tiene una acción pendiente")
            # La política manda sobre el humano: un reembolso de alto monto exige comentario.
            if (payload.get("decision") == "approve" and action.risk_level == "high"
                    and not str(payload.get("comment", "")).strip()):
                raise ValueError("Los reembolsos de alto monto requieren un comentario del supervisor")
            state = apply_human_decision(state, payload, editable_fields=EDITABLE.get(action.tool_name, set()))
            return self.store.save(state)

    # ----------------------------------------------------------------- resume
    def resume(self, run_id: str) -> AgentRunState:
        """Revalida la aprobación y ejecuta el efecto de forma idempotente."""
        with self.lock:
            state = self.store.load(run_id)
            if state.status != "approved_pending_policy":
                raise ValueError("El run no está aprobado o ya terminó")
            action, decision = state.pending_action, state.last_decision
            if not (action and decision and decision.decision == "approve"
                    and action.action_id == decision.action_id
                    and action.version == decision.proposal_version
                    and action.args_hash == decision.args_hash
                    and canonical_hash(action.args) == action.args_hash):
                raise ValueError("Los argumentos ya no coinciden con lo aprobado")

            capsule = state.context_capsule
            if action.tool_name == "issue_refund":
                args = RefundArgs.model_validate(action.args).model_dump()
                order = self.toolbox.orders.get(args["order_id"])
                if order is None or order["customer_email"] != capsule["customer_email"]:
                    return self._deny(state, "El pedido no pertenece al cliente del caso")
                elig = compute_eligibility(order, args["reason"], self.toolbox.ledger)
                already_done = self.toolbox.ledger.get(action.idempotency_key)
                if not already_done and (not elig["eligible"] or args["amount"] > elig["max_amount"]):
                    return self._deny(state, f"La política rechaza el reembolso: {elig['detail']}")
                state = mark_policy_authorized(state, validated_args=args)
                record, created = self.toolbox.ledger.record(
                    action.idempotency_key, args["order_id"], args["amount"], decision.actor)
                add_event(state, "refund_executed" if created else "refund_replayed",
                          order_id=args["order_id"], amount=record["amount"], idempotency_key=action.idempotency_key)
                self._append_outbox({"to": args["recipient"], "subject": "Re: " + capsule["subject"],
                                     "body": args["reply_body"], "email_sent": False})
                state.result = {"status": "completed", "action": "issue_refund", "refund": record,
                                "email_sent": False, "note": "Dry-run: el correo no se envía"}
            elif action.tool_name == "send_reply":
                args = ReplyArgs.model_validate(action.args).model_dump()
                state = mark_policy_authorized(state, validated_args=args)
                self._append_outbox({"to": args["recipient"], "subject": args["subject"],
                                     "body": args["body"], "email_sent": False})
                add_event(state, "reply_saved", email_sent=False)
                state.result = {"status": "completed", "action": "send_reply", "email_sent": False,
                                "note": "Dry-run: el correo no se envía"}
            else:
                return self._deny(state, f"Acción no permitida: {action.tool_name}")
            state.status = "completed"
            self._trace(state.run_id, state.thread_id, "run.completed", {"result": state.result})
            return self.store.save(state)

    def _deny(self, state: AgentRunState, reason: str) -> AgentRunState:
        state = mark_policy_denied(state, reason=reason)
        state.result = {"status": "denied_by_policy", "reason": reason}
        self._trace(state.run_id, state.thread_id, "policy.denied", {"reason": reason})
        return self.store.save(state)
