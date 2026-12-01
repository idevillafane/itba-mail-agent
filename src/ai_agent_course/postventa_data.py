"""Datos y reglas de negocio del caso de postventa (TFI).

Sigue el estilo de ``support_case.py`` (Clase 7): datos sintéticos en
``data/`` cargados desde disco. Las reglas de elegibilidad son código
determinístico y no dependen del modelo (Clase 2: reglas de negocio por encima
del LLM).
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any

PLAZO_ARREPENTIMIENTO_DIAS = 10
PLAZO_DEFECTUOSO_DIAS = 30
ALTO_MONTO_ARS = 300_000
ORDER_RE = re.compile(r"\bORD-\d{4}\b")
REASONS = ("arrepentimiento", "defectuoso")


def today() -> date:
    """Fecha de referencia. ``SHOP_TODAY`` permite fijarla para reproducibilidad."""
    raw = os.getenv("SHOP_TODAY")
    return date.fromisoformat(raw) if raw else date.today()


def load_support_case(project_dir) -> tuple[list[dict], str]:
    """Carga correos sintéticos y la base de conocimiento (como la Clase 7)."""
    root = Path(project_dir) / "data"
    threads = json.loads((root / "mock_gmail" / "threads.json").read_text(encoding="utf-8"))
    kb = (root / "knowledge_base.md").read_text(encoding="utf-8")
    return threads, kb


def load_orders(project_dir) -> dict[str, dict[str, Any]]:
    path = Path(project_dir) / "data" / "shop" / "orders.json"
    return {o["order_id"]: o for o in json.loads(path.read_text(encoding="utf-8"))}


class RefundLedger:
    """Libro de reembolsos ejecutados. Es la fuente de idempotencia (Clase 11).

    Guarda ``idempotency_key -> registro``. Repetir una ejecución con la misma
    key devuelve el registro existente y no reembolsa dos veces.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("{}", encoding="utf-8")

    def _read(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, key: str) -> dict | None:
        return self._read().get(key)

    def total_for_order(self, order_id: str) -> float:
        return sum(r["amount"] for r in self._read().values() if r["order_id"] == order_id)

    def record(self, key: str, order_id: str, amount: float, actor: str) -> tuple[dict, bool]:
        data = self._read()
        if key in data:
            return data[key], False
        data[key] = {"order_id": order_id, "amount": amount, "actor": actor,
                     "date": today().isoformat()}
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data[key], True


def refundable_amount(order: dict, ledger: RefundLedger | None = None) -> float:
    already = float(order.get("refunded_amount", 0))
    if ledger is not None:
        already += ledger.total_for_order(order["order_id"])
    return max(0.0, float(order["total"]) - already)


def compute_eligibility(order: dict, reason: str, ledger: RefundLedger | None = None) -> dict[str, Any]:
    """Aplica la política de reembolsos. Devuelve la decisión y sus motivos."""
    if reason not in REASONS:
        return {"eligible": False, "code": "invalid_reason", "max_amount": 0.0,
                "detail": f"Motivo inválido: {reason}"}
    if order["status"] != "delivered" or not order.get("delivered_at"):
        return {"eligible": False, "code": "not_delivered", "max_amount": 0.0,
                "detail": "El pedido todavía no fue entregado."}
    days = (today() - date.fromisoformat(order["delivered_at"])).days
    window = PLAZO_ARREPENTIMIENTO_DIAS if reason == "arrepentimiento" else PLAZO_DEFECTUOSO_DIAS
    if days > window:
        return {"eligible": False, "code": "out_of_window", "max_amount": 0.0,
                "days_since_delivery": days, "window_days": window,
                "detail": f"Pasaron {days} días desde la entrega; el plazo para {reason} es de {window}."}
    max_amount = refundable_amount(order, ledger)
    if max_amount <= 0:
        return {"eligible": False, "code": "already_refunded", "max_amount": 0.0,
                "days_since_delivery": days, "window_days": window,
                "detail": "El pedido ya fue reembolsado por completo."}
    return {"eligible": True, "code": "eligible", "max_amount": max_amount,
            "days_since_delivery": days, "window_days": window,
            "high_value": max_amount > ALTO_MONTO_ARS,
            "detail": f"Elegible por {reason}. Máximo reembolsable: {max_amount:.0f} ARS."}


def search_policy(kb_text: str, query: str, top_k: int = 2) -> list[dict[str, str]]:
    """Búsqueda léxica sobre las secciones de la política.

    No se usa RAG vectorial: la política es corta (Clase 5-8 se evaluaron y se
    descartaron por no aportar valor aquí). Devuelve evidencia con fuente y sección.
    """
    sections = re.split(r"^## ", kb_text, flags=re.M)[1:]
    q = set(re.findall(r"\w{4,}", query.casefold()))
    scored = []
    for sec in sections:
        title, _, body = sec.partition("\n")
        words = set(re.findall(r"\w{4,}", (title + " " + body).casefold()))
        score = len(q & words)
        if score:
            scored.append((score, {"source": "knowledge_base.md", "locator": title.strip(),
                                   "content": body.strip()}))
    scored.sort(key=lambda x: -x[0])
    return [item for _, item in scored[:top_k]]
