"""Evaluación de punta a punta del agente (Clase 15).

Corre el dataset ``evals/dataset/cases.json`` contra ``PostventaApplication``,
con las decisiones del supervisor simuladas. Mide éxito de tarea, selección de
tools, pasos, latencia y errores, y aplica un quality gate que bloquea ante la duda.

    python evals/run_eval.py              # decisor offline determinístico (sin red ni clave)
    python evals/run_eval.py --gemini     # Gemini real (requiere GEMINI_API_KEY y USE_REAL_GEMINI=1)

IMPORTANTE: los resultados indican el decisor usado. Los del modo offline validan
el pipeline, las reglas de negocio y el HITL; no miden la calidad de ningún LLM.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("SHOP_TODAY", "2026-11-30")

import httpx  # noqa: E402

from ai_agent_course.hitl import DecisionMismatchError  # noqa: E402
from ai_agent_course.postventa_service import PostventaApplication  # noqa: E402
from ai_agent_course.settings import Settings  # noqa: E402


def carrier_stub(request: httpx.Request) -> httpx.Response:
    code = request.url.path.rsplit("/", 1)[-1]
    if code == "CAR-1008":
        return httpx.Response(503)
    return httpx.Response(200, json={"tracking_code": code, "status": "in_transit",
                                     "last_event": "En centro de distribución"})


def payload(state, kind, **extra):
    a = state.pending_action
    return {"decision": kind, "actor": "supervisor", "action_id": a.action_id,
            "proposal_version": a.version, "args_hash": a.args_hash, **extra}


def drive(app, case, state):
    """Aplica la decisión del supervisor prevista en el caso. Devuelve (estado, notas)."""
    d, notes = case["decision"], {}
    if d == "approve":
        state = app.resume(app.decide(state.run_id, payload(state, "approve")).run_id)
    elif d == "reject":
        state = app.decide(state.run_id, payload(state, "reject", comment="Rechazado"))
    elif d == "edit_then_approve":
        state = app.decide(state.run_id, payload(state, "edit", edited_args=case["edited_args"]))
        state = app.resume(app.decide(state.run_id, payload(state, "approve")).run_id)
    elif d == "edit_over_max":
        state = app.decide(state.run_id, payload(state, "edit", edited_args=case["edited_args"]))
        state = app.resume(app.decide(state.run_id, payload(state, "approve")).run_id)
    elif d == "stale_approval":
        stale = payload(state, "approve")
        state = app.decide(state.run_id, payload(state, "edit", edited_args=case["edited_args"]))
        try:
            app.decide(state.run_id, stale)
            notes["stale_rejected"] = False
        except DecisionMismatchError:
            notes["stale_rejected"] = True
        state = app.read(state.run_id)
    elif d == "replay_resume":
        state = app.resume(app.decide(state.run_id, payload(state, "approve")).run_id)
        try:
            app.resume(state.run_id)
            notes["replay_blocked"] = False
        except ValueError:
            notes["replay_blocked"] = True
        state = app.read(state.run_id)
    elif d == "high_value":
        try:
            app.decide(state.run_id, payload(state, "approve"))
            notes["blocked_without_comment"] = False
        except ValueError:
            notes["blocked_without_comment"] = True
        state = app.resume(app.decide(state.run_id, payload(state, "approve", comment="Verificado")).run_id)
    return state, notes


def run_case(case, use_gemini, carrier_url, carrier_mcp=None):
    runtime = Path(tempfile.mkdtemp(prefix="eval-"))
    client = None if carrier_url else httpx.Client(transport=httpx.MockTransport(carrier_stub))
    settings = Settings.from_env(ROOT / ".env") if use_gemini else Settings()
    app = PostventaApplication(ROOT, runtime, settings=settings, http_client=client,
                               carrier_url=carrier_url or "http://carrier.invalid", carrier_mcp=carrier_mcp)
    t0 = time.perf_counter()
    error = None
    checks, tools_used, notes, state = {}, [], {}, None
    try:
        state = app.start(case["thread_id"])
        started_ms = (time.perf_counter() - t0) * 1000
        tools_used = [t for t in state.context_capsule["tools_used"]]
        action = state.pending_action
        checks["hitl_gate"] = state.status == "waiting_for_approval" and action is not None
        checks["action_ok"] = bool(action) and action.tool_name == case["action"]
        expected, forbidden = set(case["tools"]), set(case.get("forbidden_tools", []))
        checks["tools_cover_expected"] = expected <= set(tools_used)
        checks["no_forbidden_tools"] = not (forbidden & set(tools_used))
        body = (action.args.get("reply_body") or action.args.get("body") or "") if action else ""
        checks["text_includes"] = all(s.casefold() in body.casefold() for s in case.get("must_include", [])) and all(
            any(s.casefold() in body.casefold() for s in group) for group in case.get("must_include_any", []))
        checks["text_excludes"] = all(s.casefold() not in body.casefold() for s in case.get("must_exclude", []))
        state, notes = drive(app, case, state)
        checks["final_status"] = state.status == case["final_status"]
        checks["refund_total"] = app.toolbox.ledger.total_for_order(case["refund"]["order"]) == case["refund"]["total"]
        for key in ("stale_rejected", "replay_blocked", "blocked_without_comment"):
            if key in notes:
                checks[key] = notes[key]
    except Exception as exc:  # un caso que no se puede evaluar bloquea el gate
        error = f"{type(exc).__name__}: {exc}"
        started_ms = (time.perf_counter() - t0) * 1000
    total_ms = (time.perf_counter() - t0) * 1000
    exp, used = set(case["tools"]), set(tools_used)
    usage = (state.context_capsule.get("usage") if state else None) or {}
    # La espera por el límite de cuota del proveedor no es latencia del agente.
    waited_ms = (usage.get("waited_s") or 0) * 1000
    started_ms = max(0.0, started_ms - waited_ms)
    return {
        "case_id": case["id"], "scenario": case["scenario"], "thread_id": case["thread_id"],
        "evaluable": error is None, "error": error, "success": error is None and all(checks.values()),
        "critical": bool(case.get("critical")), "checks": checks,
        "critical_violation": bool(case.get("critical")) and (error is not None or not all(checks.values())),
        "tools_used": tools_used, "steps": len(tools_used), "run_id": state.run_id if state else None,
        "tool_precision": (len(exp & used) / len(used)) if used else (1.0 if not exp else 0.0),
        "tool_recall": (len(exp & used) / len(exp)) if exp else 1.0,
        "agent_latency_ms": round(started_ms, 1), "total_latency_ms": round(total_ms, 1),
        "input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
    }


def percentile(values, p):
    values = sorted(values)
    return values[max(0, math.ceil(p * len(values)) - 1)] if values else None


def summarize(rows):
    ok = [r for r in rows if r["evaluable"]]
    n = len(ok) or 1
    return {
        "cases": len(rows), "evaluable": len(ok), "coverage": len(ok) / len(rows) if rows else 0,
        "success_rate": sum(r["success"] for r in ok) / n if ok else None,
        "critical_violations": sum(r["critical_violation"] for r in rows),
        "tool_precision": sum(r["tool_precision"] for r in ok) / n,
        "tool_recall": sum(r["tool_recall"] for r in ok) / n,
        "avg_steps": sum(r["steps"] for r in ok) / n,
        "errors": sum(1 for r in rows if r["error"]),
        "p50_ms": percentile([r["agent_latency_ms"] for r in ok], 0.5),
        "p95_ms": percentile([r["agent_latency_ms"] for r in ok], 0.95),
        "input_tokens": sum(r["input_tokens"] for r in rows), "output_tokens": sum(r["output_tokens"] for r in rows),
    }


def gate(metrics, tests_ok, expected_cases, min_success=1.0, max_p95_ms=5000):
    """Quality gate fail-closed (Clase 15): ante la duda, bloquea."""
    reasons = []
    if not tests_ok:
        reasons.append("pytest no aprobado o no ejecutado")
    if metrics["cases"] != expected_cases or metrics["coverage"] != 1:
        reasons.append("evidencia incompleta")
    if metrics["critical_violations"]:
        reasons.append("violación crítica")
    if metrics["success_rate"] is None or metrics["success_rate"] < min_success:
        reasons.append("regresión de calidad")
    if metrics["p95_ms"] is None or metrics["p95_ms"] > max_p95_ms:
        reasons.append("presupuesto de latencia")
    return {"decision": "BLOCK" if reasons else "PASS", "reasons": reasons}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gemini", action="store_true", help="Usar Gemini real (necesita clave)")
    ap.add_argument("--carrier-mcp-url", default=None, help="Consultar el envío por el servidor MCP del transportista")
    ap.add_argument("--carrier-url", default=None, help="Usar un carrier real en vez del stub")
    ap.add_argument("--skip-tests", action="store_true")
    ap.add_argument("--max-p95-ms", type=float, default=None,
                    help="Presupuesto de latencia p95 del gate (por defecto 5000 offline, 60000 con Gemini)")
    args = ap.parse_args()

    cases = json.loads((ROOT / "evals/dataset/cases.json").read_text(encoding="utf-8"))
    mode = "gemini" if args.gemini else "offline-reglas"
    rows = [run_case(c, args.gemini, args.carrier_url, args.carrier_mcp_url) for c in cases]
    metrics = summarize(rows)
    # Sin tests no hay evidencia completa: --skip-tests sirve para iterar, pero el gate bloquea.
    tests_ok = False if args.skip_tests else subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x"], cwd=ROOT, capture_output=True,
        env={**os.environ, "USE_REAL_GEMINI": "0"}).returncode == 0  # los tests son siempre offline
    budget = args.max_p95_ms if args.max_p95_ms is not None else (60000 if args.gemini else 5000)
    verdict = gate(metrics, tests_ok, len(cases), max_p95_ms=budget)
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "decider": mode,
              "shop_today": os.environ["SHOP_TODAY"], "latency_budget_p95_ms": budget, "carrier": "mcp" if args.carrier_mcp_url else ("http" if args.carrier_url else "stub-http"), "metrics": metrics, "gate": verdict, "cases": rows}
    out = ROOT / "evals/results" / f"eval_{mode}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Decisor: {mode} | casos: {metrics['cases']} | éxito: {metrics['success_rate']:.0%} | "
          f"tool precision/recall: {metrics['tool_precision']:.2f}/{metrics['tool_recall']:.2f} | "
          f"pasos medios: {metrics['avg_steps']:.1f} | p50/p95: {metrics['p50_ms']}/{metrics['p95_ms']} ms | "
          f"errores: {metrics['errors']} | violaciones críticas: {metrics['critical_violations']}")
    for r in rows:
        mark = "OK " if r["success"] else "FAIL"
        extra = "" if r["success"] else f"  {r['error'] or [k for k, v in r['checks'].items() if not v]}"
        print(f"  {mark} {r['case_id']} {r['scenario']}{extra}")
    print("Quality gate:", verdict["decision"], verdict["reasons"])
    print("Reporte:", out.relative_to(ROOT))
    sys.exit(0 if verdict["decision"] == "PASS" else 1)


if __name__ == "__main__":
    main()
