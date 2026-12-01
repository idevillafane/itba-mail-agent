"""Servicio externo simulado del transportista (HTTP).

Sistema aparte del agente: se despliega como contenedor propio y el agente lo
consulta por red. CAR-1008 siempre responde 503 para ejercitar el manejo de fallas.
"""
from fastapi import FastAPI, HTTPException

app = FastAPI(title="Carrier (simulado)", version="1.0")

SHIPMENTS = {
    "CAR-1001": {"status": "delivered", "last_event": "Entregado en domicilio", "date": "2026-11-25"},
    "CAR-1002": {"status": "delivered", "last_event": "Entregado en domicilio", "date": "2026-11-10"},
    "CAR-1003": {"status": "in_transit", "last_event": "En centro de distribución Córdoba", "date": "2026-11-29", "eta": "2026-12-02"},
    "CAR-1004": {"status": "delivered", "last_event": "Entregado en domicilio", "date": "2026-11-20"},
    "CAR-1005": {"status": "delivered", "last_event": "Entregado a recepción", "date": "2026-11-27"},
    "CAR-1006": {"status": "delivered", "last_event": "Entregado en domicilio", "date": "2026-10-15"},
    "CAR-1007": {"status": "delivered", "last_event": "Entregado en domicilio", "date": "2026-11-18"},
}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/tracking/{code}")
def tracking(code: str):
    if code == "CAR-1008":
        raise HTTPException(status_code=503, detail="Servicio de tracking no disponible")
    shipment = SHIPMENTS.get(code)
    if shipment is None:
        raise HTTPException(status_code=404, detail="Código de seguimiento inexistente")
    return {"tracking_code": code, **shipment}
