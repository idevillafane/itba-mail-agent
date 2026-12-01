"""API HTTP del TFI. Traduce HTTP a operaciones de ``PostventaApplication``.

Mismo diseño que ``class14_api`` (Clase 14): la lógica vive en el servicio; acá
solo se validan entradas y se traducen errores de dominio a códigos HTTP
(404 inexistente, 409 conflicto de dominio, 422 validación, 503 no listo o LLM no disponible).
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .autopilot import Autopilot
from .errors import LLMError
from .hitl import DecisionMismatchError, InvalidTransitionError, StaleCheckpointError
from .postventa_service import PostventaApplication
from .settings import Settings

PROJECT_DIR = Path(os.getenv("POSTVENTA_PROJECT_DIR", Path(__file__).resolve().parents[2]))
RUNTIME_DIR = Path(os.getenv("POSTVENTA_RUNTIME_DIR", PROJECT_DIR / "runtime"))
CARRIER_URL = os.getenv("CARRIER_URL", "http://127.0.0.1:8001")
CARRIER_MCP_URL = os.getenv("CARRIER_MCP_URL") or None  # si se define, el tracking va por MCP

service = PostventaApplication(
    PROJECT_DIR, RUNTIME_DIR, settings=Settings.from_env(PROJECT_DIR / ".env"), carrier_url=CARRIER_URL,
    carrier_mcp=CARRIER_MCP_URL,
)
autopilot = Autopilot(lambda: service)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    autopilot.start()  # el scheduler solo actúa si la programación está activada
    yield
    autopilot.stop()


app = FastAPI(
    lifespan=lifespan,
    title="Asistente de postventa (TFI)", version="1.0",
    description="Agente con HITL: propone, un supervisor aprueba, edita o rechaza, y recién ahí se ejecuta.",
)


class StartRun(BaseModel):
    thread_id: str = Field(min_length=1, description="Caso (correo) a procesar, p. ej. T-001.")
    user_message: str | None = Field(default=None, min_length=3, description="Texto alternativo al del correo.")


class HumanDecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|edit|reject)$")
    actor: str = Field(min_length=2)
    action_id: str
    proposal_version: int = Field(ge=1)
    args_hash: str
    edited_args: dict | None = None
    comment: str = ""


class AutopilotConfig(BaseModel):
    enabled: bool | None = None
    approval: Literal["draft", "no_refund", "all"] | None = None
    schedule: Literal["arrival", "interval", "daily"] | None = None
    every_min: int | None = Field(default=None, ge=1, le=1440)
    at: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$", description="HH:MM")


class MailFlags(BaseModel):
    read: bool | None = None
    important: bool | None = None


class ManualReply(BaseModel):
    body: str = Field(min_length=10, max_length=3000, description="Texto de la respuesta al cliente.")
    actor: str = Field(default="supervisor", min_length=2)


def to_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="No existe el recurso")
    if isinstance(exc, (ValueError, InvalidTransitionError, DecisionMismatchError, StaleCheckpointError)):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, LLMError):  # cuota, red o credenciales del proveedor: no se propuso ni ejecutó nada
        return HTTPException(status_code=503, detail=(
            f"El proveedor LLM no está disponible ({type(exc).__name__}). Si es un límite de cuota, "
            "esperá a que se renueve o usá el decisor offline (USE_REAL_GEMINI=0)."))
    return HTTPException(status_code=500, detail="Error interno")


@app.get("/health/live", tags=["salud"])
def health_live():
    return {"status": "ok"}


@app.get("/health/ready", tags=["salud"])
def health_ready():
    try:
        return {"status": "ready", "cases": len(service.cases()),
                "llm": "gemini" if service.settings.use_real_gemini else "offline"}
    except (FileNotFoundError, OSError):
        raise HTTPException(status_code=503, detail="No hay datos disponibles")


@app.get("/cases", tags=["casos"])
def cases():
    return service.cases()


@app.patch("/cases/{thread_id}", tags=["casos"])
def flag_case(thread_id: str, payload: MailFlags):
    """Marca un correo como leído o no leído, importante o no."""
    try:
        return service.set_flags(thread_id, read=payload.read, important=payload.important)
    except KeyError as exc:
        raise to_http_error(exc) from exc


@app.post("/cases/{thread_id}/reply", status_code=201, tags=["casos"])
def manual_reply(thread_id: str, payload: ManualReply):
    """Respuesta escrita por una persona, sin agente ni reembolso."""
    try:
        return service.manual_reply(thread_id, payload.body, payload.actor).model_dump()
    except (KeyError, ValueError, InvalidTransitionError) as exc:
        raise to_http_error(exc) from exc


@app.get("/autopilot", tags=["programación"])
def autopilot_status():
    return autopilot.status()


@app.put("/autopilot", tags=["programación"])
def autopilot_configure(payload: AutopilotConfig):
    try:
        return autopilot.configure(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise to_http_error(exc) from exc


@app.post("/autopilot/run", status_code=202, tags=["programación"])
def autopilot_run():
    """Procesa en segundo plano los correos sin responder, con la política de aprobación configurada.

    Devuelve enseguida; el avance se consulta en ``GET /autopilot`` (``running`` y ``last``).
    """
    if not autopilot.run_async("manual"):
        raise HTTPException(status_code=409, detail="La IA ya está procesando la bandeja")
    return autopilot.status()


@app.post("/runs", status_code=201, tags=["ejecuciones"])
def start_run(payload: StartRun):
    try:
        return service.start(payload.thread_id, payload.user_message).model_dump()
    except (KeyError, ValueError, InvalidTransitionError, LLMError) as exc:
        raise to_http_error(exc) from exc


@app.get("/runs/{run_id}", tags=["ejecuciones"])
def get_run(run_id: str):
    try:
        return service.read(run_id).model_dump()
    except KeyError as exc:
        raise to_http_error(exc) from exc


@app.post("/runs/{run_id}/decisions", tags=["supervision"])
def decision(run_id: str, payload: HumanDecisionIn):
    try:
        return service.decide(run_id, payload.model_dump()).model_dump()
    except (KeyError, ValueError, InvalidTransitionError, DecisionMismatchError, StaleCheckpointError) as exc:
        raise to_http_error(exc) from exc


@app.post("/runs/{run_id}/resume", tags=["supervision"])
def resume(run_id: str):
    try:
        return service.resume(run_id).model_dump()
    except (KeyError, ValueError, InvalidTransitionError, StaleCheckpointError) as exc:
        raise to_http_error(exc) from exc


@app.get("/runs/{run_id}/events", tags=["observación"])
def events(run_id: str):
    try:
        return service.events(run_id)
    except KeyError as exc:
        raise to_http_error(exc) from exc


@app.get("/runs/{run_id}/trace", tags=["observación"])
def trace(run_id: str):
    try:
        service.read(run_id)
        return service.trace(run_id)
    except KeyError as exc:
        raise to_http_error(exc) from exc


@app.get("/runs/{run_id}/events/stream", tags=["observación"])
def replay_events(run_id: str):
    """Reproduce como SSE los eventos ya persistidos; el stream termina."""
    try:
        snapshot = service.events(run_id)
    except KeyError as exc:
        raise to_http_error(exc) from exc

    def encode_events():
        for event in snapshot:
            yield "event: " + event["event"] + "\ndata: " + json.dumps(event, ensure_ascii=False) + "\n\n"

    return StreamingResponse(encode_events(), media_type="text/event-stream")
