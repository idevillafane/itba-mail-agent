"""Programación de la IA («Programar IA» en la UI): procesa los correos sin responder sin que el supervisor lo pida uno a uno.

Dos ejes configurables, ambos persistidos en ``runtime/autopilot.json``:

* ``approval``: qué hace el agente con lo que propone.
  - ``draft``: solo deja borradores esperando al supervisor (HITL intacto).
  - ``no_refund``: aprueba y envía solo las respuestas sin reembolso; los reembolsos quedan pendientes.
  - ``all``: aprueba y ejecuta todo, reembolsos incluidos. La política se revalida igual al ejecutar.
* ``schedule``: cuándo corre, si está activado: ``arrival`` (apenas llega un correo nuevo),
  ``interval`` (cada N minutos) o ``daily`` (a una hora fija). Siempre se puede disparar a mano.

Solo se tocan correos que nunca se procesaron: uno rechazado o fallido es una decisión previa y no se reintenta.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

ACTOR = "autopilot"
APPROVALS = ("draft", "no_refund", "all")
SCHEDULES = ("arrival", "interval", "daily")
ARRIVAL_POLL_S = 10  # cada cuánto se busca correo nuevo en modo "a medida que llegan"
TICK_S = 5

DEFAULT = {"enabled": False, "approval": "draft", "schedule": "arrival", "every_min": 15, "at": "09:00"}


def _valid_time(value: str) -> bool:
    try:
        datetime.strptime(value, "%H:%M")
        return True
    except (TypeError, ValueError):
        return False


class Autopilot:
    def __init__(self, get_service: Callable):
        self._get_service = get_service
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._next_at: float | None = None
        self._last_daily: str | None = None

    # ------------------------------------------------------------ configuración
    @property
    def service(self):
        return self._get_service()

    @property
    def path(self) -> Path:
        return self.service.runtime_dir / "autopilot.json"

    def _load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {"config": dict(DEFAULT), "last": None}

    def _save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def status(self) -> dict:
        data = self._load()
        return {**data["config"], "last": data["last"], "running": self._run_lock.locked(),
                "next_run": self._next_label(data["config"])}

    def configure(self, changes: dict) -> dict:
        data = self._load()
        config = {**DEFAULT, **data["config"], **{k: v for k, v in changes.items() if v is not None}}
        if config["approval"] not in APPROVALS:
            raise ValueError(f"approval inválido: {config['approval']}")
        if config["schedule"] not in SCHEDULES:
            raise ValueError(f"schedule inválido: {config['schedule']}")
        if not isinstance(config["every_min"], int) or not 1 <= config["every_min"] <= 1440:
            raise ValueError("every_min debe estar entre 1 y 1440")
        if not _valid_time(config["at"]):
            raise ValueError("at debe tener formato HH:MM")
        data["config"] = config
        self._save(data)
        self._next_at = None  # se recalcula con la nueva programación
        self._last_daily = None
        return self.status()

    # --------------------------------------------------------------- ejecución
    def run_once(self, trigger: str = "manual") -> dict:
        """Procesa los correos sin procesar. Devuelve el resumen; ``busy`` si ya hay una corrida."""
        if not self._run_lock.acquire(blocking=False):
            return {"busy": True}
        try:
            approval = self._load()["config"]["approval"]
            summary = {"at": datetime.now().isoformat(timespec="seconds"), "trigger": trigger,
                       "approval": approval, "processed": 0, "drafts": 0, "sent": 0, "refunds": 0,
                       "failed": 0, "errors": []}
            for case in self.service.cases():
                if case["last_run"] is not None:
                    continue
                self._process(case["thread_id"], approval, summary)
            data = self._load()
            data["last"] = summary
            self._save(data)
            return summary
        finally:
            self._run_lock.release()

    def run_async(self, trigger: str = "manual") -> bool:
        """Lanza la corrida en un hilo (con Gemini puede tardar minutos). False si ya hay una en curso."""
        if self._run_lock.locked():
            return False
        threading.Thread(target=self.run_once, args=(trigger,), name="autopilot-run", daemon=True).start()
        return True

    def _process(self, thread_id: str, approval: str, summary: dict) -> None:
        svc = self.service
        try:
            state = svc.start(thread_id)
            summary["processed"] += 1
            action = state.pending_action
            if state.status != "waiting_for_approval" or action is None:
                summary["failed"] += 1  # el agente no cerró el caso: queda para revisión humana
                return
            is_refund = action.tool_name == "issue_refund"
            if approval == "draft" or (approval == "no_refund" and is_refund):
                summary["drafts"] += 1
                return
            svc.decide(state.run_id, {
                "decision": "approve", "actor": ACTOR, "action_id": action.action_id,
                "proposal_version": action.version, "args_hash": action.args_hash,
                "comment": "Aprobado automáticamente por la IA programada"})
            done = svc.resume(state.run_id)
            if done.status == "completed":
                summary["refunds" if is_refund else "sent"] += 1
            else:  # la política rechazó al ejecutar
                summary["failed"] += 1
        except Exception as exc:  # un correo con error no frena al resto
            summary["failed"] += 1
            summary["errors"].append(f"{thread_id}: {exc}")

    # --------------------------------------------------------------- scheduler
    def _next_label(self, config: dict) -> str | None:
        if not config["enabled"]:
            return None
        if config["schedule"] == "arrival":
            return "al llegar un correo nuevo"
        if config["schedule"] == "interval" and self._next_at:
            return datetime.fromtimestamp(self._next_at).isoformat(timespec="seconds")
        if config["schedule"] == "daily":
            return f"todos los días a las {config['at']}"
        return None

    def tick(self, now: datetime | None = None) -> dict | None:
        """Un paso del scheduler. Devuelve el resumen si corrió algo."""
        config = self._load()["config"]
        if not config["enabled"]:
            return None
        now = now or datetime.now()
        stamp = now.timestamp()
        if config["schedule"] == "arrival":
            if self._next_at is not None and stamp < self._next_at:
                return None
            self._next_at = stamp + ARRIVAL_POLL_S
            return self._run_if_pending("arrival")
        if config["schedule"] == "interval":
            if self._next_at is None:
                self._next_at = stamp + config["every_min"] * 60  # la primera corrida es al cumplirse el intervalo
                return None
            if stamp < self._next_at:
                return None
            self._next_at = stamp + config["every_min"] * 60
            return self.run_once("interval")
        hour, minute = (int(x) for x in config["at"].split(":"))
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        today = now.strftime("%Y-%m-%d")
        if now >= due and self._last_daily != today and now - due < timedelta(hours=1):
            self._last_daily = today
            return self.run_once("daily")
        return None

    def _run_if_pending(self, trigger: str) -> dict | None:
        if any(c["last_run"] is None for c in self.service.cases()):
            return self.run_once(trigger)
        return None

    def _loop(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
            except Exception:  # el scheduler no debe morir por un error puntual
                time.sleep(1)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="autopilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
