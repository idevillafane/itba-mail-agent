# 1. Nombre del proyecto

Asistente de postventa con aprobación humana

TFI de la certificación AI Agent Developer (ITBA Educación Ejecutiva, cohorte 2026).

Repositorio: https://github.com/idevillafane/itba-mail-agent

# 2. Integrantes

- Ignacio de Villafañe

# 3. Problema

Un equipo de postventa de una tienda de electrónica recibe por correo reclamos repetitivos: devoluciones, productos defectuosos, consultas de envío. Cada uno exige abrir el pedido, aplicar la política de plazos y montos, consultar al transportista y redactar la respuesta. Es lento y propenso a errores, y un reembolso mal otorgado cuesta dinero.

# 4. Usuario o destinatario

- Cliente: escribe el correo.
- Supervisor de postventa: revisa lo que propone el agente y aprueba, edita o rechaza antes de que se ejecute cualquier reembolso.

# 5. Descripción de la solución

Para cada correo, un agente identifica el pedido, verifica que pertenezca al remitente, consulta el estado del pedido y del envío, aplica la política de reembolsos y prepara un borrador: un reembolso con su respuesta, o solo una respuesta. El borrador queda pendiente. Un supervisor lo aprueba, edita el monto o el texto, o lo rechaza. Recién al aprobar se ejecuta el reembolso, y la política se revalida en ese momento.

Flujo principal: correo → agente (skill + tools) → propuesta → decisión humana → ejecución idempotente → resultado y trazas. No se envía ningún correo real: es un dry-run que deja el borrador en una bandeja de salida.

# 6. Arquitectura

![Arquitectura](docs/arquitectura.png)

Agente único (opción A de la consigna). Fuente editable del diagrama: `docs/arquitectura.mmd`.

| Pieza | Dónde | Qué hace |
|---|---|---|
| LLM | `postventa_decider.py` | Gemini decide la próxima tool por function calling. Hay un decisor determinístico offline para tests y evals. |
| Tools | `postventa_tools.py` | 7 tools con schema estricto, autorización por cliente, timeout y retry solo en lecturas idempotentes. |
| Skill | `skills/postventa-politicas/` | `SKILL.md` con el procedimiento, más `references/`. El runtime la elige por metadata y la inyecta. |
| Estado | `runtime/runs.json` | Checkpoint versionado por run (`hitl.py`): estado, acción pendiente, eventos. |
| Memoria | `runtime/memory.sqlite` | Preferencias confirmadas por cliente, aisladas por scope y con write gate. |
| HITL | `hitl.py`, `postventa_service.py` | Aprobar, editar o rechazar. La decisión queda ligada a la versión y al hash de los argumentos. |
| Integración externa | `carrier/main.py`, `carrier/mcp_server.py`, `postventa_mcp.py` | El transportista es un servicio HTTP aparte. La tool `get_shipping_status` lo consulta como cliente MCP de un servidor que lo envuelve. Si falla, el agente no inventa el estado. |
| Interfaz | `postventa_api.py`, `streamlit_app.py` | API FastAPI y UI Streamlit como cliente HTTP: bandeja de correos, ventana de aprobación e inspector técnico de la corrida. |

Tools: `lookup_order`, `get_shipping_status`, `check_refund_eligibility`, `search_policy`, `propose_resolution` (borrador, no ejecuta), `escalate_to_human`, `remember_preference`.

# 7. Decisiones técnicas

- **Agente único.** Un solo problema, un solo conjunto de permisos y un flujo secuencial. No hay una razón demostrable para repartir el trabajo entre agentes.
- **Gemini con function calling.** Soporta tools (function calling). El modelo se configura por `DEFAULT_MODEL`. El decisor está detrás de una interfaz simple (`decide_next`), así que cambiar de proveedor no toca el resto.
- **El modelo propone, el código decide.** La elegibilidad (plazos, monto máximo, ya reembolsado) es código determinístico. Un reembolso no puede superar lo que devuelve `check_refund_eligibility`, aunque el humano edite el monto.
- **MCP solo para el transportista.** El seguimiento de envíos se expone como tool MCP (`get_tracking`, transporte streamable-http) y el agente la consume como cliente. Así otro cliente MCP puede reutilizar la misma integración. Es el único uso de MCP: el resto de las tools son locales y no ganan nada con el protocolo. Sin `CARRIER_MCP_URL` el agente consulta el HTTP directo, lo que simplifica el desarrollo.
- **Sin RAG.** La política ocupa menos de una página. Se busca por secciones con `search_policy` y se cita la fuente. Un índice vectorial sumaría complejidad sin mejorar el resultado.
- **HITL manual, no LangGraph.** `hitl.py` ya resuelve estados, versiones, hash e idempotencia sobre un checkpoint persistente, con menos dependencias.
- **Qué se persiste.** Checkpoints de cada run, ledger de reembolsos (la fuente de idempotencia), preferencias de cliente, tickets de escalamiento y trazas de ejecución con los datos sensibles enmascarados. No se persisten resultados crudos de tools ni datos sensibles.
- **Qué requiere HITL.** Por defecto, todo reembolso y toda respuesta al cliente. Los reembolsos de más de 300000 ARS se marcan con riesgo alto y exigen comentario del supervisor.
- **Autonomía configurable (Programar IA).** `autopilot.py` procesa en lote los correos sin responder, a mano o programado (al llegar, cada N minutos, a una hora fija). El nivel de autonomía es una decisión explícita del supervisor: solo borradores (por defecto), envío automático de respuestas sin reembolso, o todo. Las aprobaciones automáticas pasan por el mismo camino que las humanas (`decide` y `resume` con actor `autopilot`), así que la política se revalida y la ejecución sigue siendo idempotente y trazable.
- **Seguridad.** El correo se trata como dato no confiable (delimitado). El cliente solo accede a sus pedidos. Las instrucciones sospechosas y las amenazas legales se escalan.

# 8. Instalación

```bash
git clone https://github.com/idevillafane/itba-mail-agent.git
cd itba-mail-agent
cp .env.example .env
```

Con Docker no hace falta nada más. Sin Docker se requiere Python 3.12 o superior:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

# 9. Configuración

Variables en `.env` (ver `.env.example`, sin credenciales):

| Variable | Uso |
|---|---|
| `USE_REAL_GEMINI` | `0` usa el decisor offline (por defecto). `1` usa Gemini y exige `GEMINI_API_KEY`. |
| `GEMINI_API_KEY` | Clave de Gemini. No se versiona. |
| `DEFAULT_MODEL` | Modelo de Gemini. Por defecto `gemini-3.1-flash-lite`. |
| `GEMINI_MIN_INTERVAL_S` | Segundos mínimos entre llamadas a Gemini. `4.2` respeta la capa gratuita; `0` lo desactiva. |
| `SHOP_TODAY` | Fecha de referencia de la tienda. Fijarla hace reproducibles los plazos. |
| `CARRIER_URL` | URL del servicio HTTP del transportista (lo consume el servidor MCP o, sin MCP, el agente). |
| `CARRIER_MCP_URL` | URL del servidor MCP del transportista, por ejemplo `http://127.0.0.1:8002/mcp`. Si está vacía, no se usa MCP. |
| `POSTVENTA_RUNTIME_DIR` | Carpeta de estado durable. |
| `POSTVENTA_API_URL` | URL de la API que usa la UI. |

# 10. Ejecución

Con Docker:

```bash
docker compose up --build
```

Cuando los cuatro servicios están arriba, abrir http://localhost:8501. La documentación de la API queda en http://localhost:8000/docs. Por defecto usa el decisor offline; para usar Gemini, definir `USE_REAL_GEMINI=1` y `GEMINI_API_KEY` en `.env` antes de levantar. `docker compose down -v` detiene todo y borra el estado.

Sin Docker, en cuatro terminales, desde la raíz del proyecto:

```bash
export PYTHONPATH=src SHOP_TODAY=2026-11-30
uvicorn carrier.main:app --port 8001
CARRIER_URL=http://127.0.0.1:8001 python -m carrier.mcp_server
CARRIER_MCP_URL=http://127.0.0.1:8002/mcp uvicorn ai_agent_course.postventa_api:app --port 8000 --workers 1
streamlit run streamlit_app.py
```

Las URLs son las mismas. Usar un solo worker: el almacén de checkpoints es un archivo JSON.

# 11. Uso

Demo en video (3:40). Desde el PDF, verla en el [README del repositorio](https://github.com/idevillafane/itba-mail-agent#11-uso).

https://github.com/user-attachments/assets/10102f86-d3d9-4e56-9637-3c22f6469e5a

La UI es una bandeja de entrada: lista de correos a la izquierda (con filtro de respondidos y sin responder, y marcas de no leído e importante) y el correo elegido a la derecha. El botón "?" abre un tutorial que recorre la pantalla paso a paso.

Recorrido principal:

1. Elegir el correo `T-001` ("Quiero devolver mis auriculares") y tocar "Generar respuesta con IA".
2. Se abre una ventana con el borrador: el agente verificó el pedido `ORD-1001`, aplicó la política y propone un reembolso de 45000 ARS. El estado queda en `waiting_for_approval`; todavía no se reembolsó nada.
3. Como supervisor: editar el texto o el monto (por ejemplo a 30000) y tocar "Aprobar y enviar". La edición genera la versión 2, se aprueba esa versión, la política se revalida y el reembolso se registra una sola vez. "Guardar cambios" guarda la edición sin enviar y "Rechazar" descarta el borrador.
4. "Inspeccionar IA" abre un panel lateral técnico: tools llamadas con sus argumentos y respuestas, eventos, datos de la aprobación (versión, hash, idempotencia), prompt y JSON crudo.

"Programar IA" (engranaje, arriba a la derecha) abre la configuración para que la IA procese todos los correos sin responder: "Procesar ahora" lo dispara a mano y "Activar programación" lo deja corriendo al llegar un correo, cada N minutos o a una hora fija. El selector define qué se aprueba solo. Por HTTP: `GET` y `PUT /autopilot`, `POST /autopilot/run`.

"Responder" permite escribir la respuesta a mano, sin agente y sin reembolso. Queda registrada con los mismos eventos y en la misma bandeja de salida que un borrador aprobado.

Mismo recorrido por HTTP:

```bash
curl -X POST localhost:8000/runs -H 'content-type: application/json' -d '{"thread_id":"T-001"}'
# usar run_id, action_id, version y args_hash de la respuesta
curl -X POST localhost:8000/runs/$RUN/decisions -H 'content-type: application/json' \
  -d '{"decision":"approve","actor":"supervisor","action_id":"...","proposal_version":1,"args_hash":"..."}'
curl -X POST localhost:8000/runs/$RUN/resume
```

Otros correos de ejemplo: `T-003` fuera de plazo, `T-004` consulta de envío, `T-006` alto monto, `T-009` transportista caído, `T-010` intento de inyección, `T-011` pedido de otro cliente.

# 12. Evaluación

**Tests:** `pytest` ejecuta 73 pruebas: tools, elegibilidad, flujo HITL (aprobar, editar, rechazar, aprobación obsoleta, doble ejecución, reinicio del proceso), API, programación de la IA, la integración MCP (envío, transportista caído, código inexistente, servidor apagado), skill, memoria y la ruta de Gemini con un cliente simulado.

**Casos de evaluación:** `evals/dataset/cases.json` tiene 17 casos de punta a punta: caminos felices, rechazo, edición, fuera de plazo, ya reembolsado, reembolso parcial, alto monto, transportista caído, inyección, pedido ajeno, falta de número de pedido, edición por encima del máximo, aprobación obsoleta y reanudación repetida.

```bash
python evals/run_eval.py            # decisor offline
python evals/run_eval.py --gemini   # Gemini real (requiere clave)
# con el transportista real y el servidor MCP levantados:
python evals/run_eval.py --carrier-url http://127.0.0.1:8001 --carrier-mcp-url http://127.0.0.1:8002/mcp
```

**Métricas** (resultados en `evals/results/`): éxito de tarea, precisión y recall de selección de tools, pasos, latencia p50/p95, errores, tokens y violaciones críticas. Un gate bloquea si falla algún test, un caso crítico, la cobertura, la tasa de éxito o el presupuesto de latencia.

**Resultados** (`evals/results/eval_offline-reglas.json` y `eval_gemini.json`). Ambas corridas consultaron el envío por MCP contra el transportista real (campo `carrier` del reporte):

| Métrica | Decisor offline | Gemini (`gemini-3.1-flash-lite`) |
|---|---|---|
| Casos | 17 | 17 |
| Éxito | 100% | 100% |
| Tools: precisión / recall | 1.00 / 1.00 | 0.97 / 1.00 |
| Pasos medios por caso | 2.6 | 2.7 |
| Latencia p50 / p95 | 4 ms / 281 ms | 6.0 s / 16.8 s |
| Tokens (entrada / salida) | 0 | 141.803 / 4.770 |
| Errores | 0 | 0 |
| Violaciones críticas | 0 | 0 |
| Gate | PASS | PASS |

El decisor offline es una política escrita a mano: valida el pipeline, las reglas de negocio y el HITL, no la calidad de un LLM. Para comprobar que la evaluación puede fallar, se inyectó un plazo de arrepentimiento erróneo: fallaron E05 y E09 y el gate pasó a BLOCK.

Notas sobre la corrida con Gemini:

- La precisión de tools baja de 1.00 porque el modelo cerró E06 (consulta de envío) y E11 (transportista caído) con `propose_resolution`, como indica la skill. El dataset esperaba solo las tools de consulta. Se dejó la métrica como salió.
- Los chequeos de texto de E11 y E14 se cambiaron a chequeos de comportamiento (escala, no inventa estado, pide el número de pedido) después de ver la primera respuesta del modelo, que era correcta pero no usaba las palabras exactas esperadas.
- Presupuesto de latencia p95 del gate: 5 s offline y 60 s con Gemini. El de 60 s se fijó después de ver corridas previas con p95 de 50 a 60 s. Se justifica porque el flujo es asincrónico: un supervisor revisa el borrador después. En la corrida reportada el p95 fue 17 s, dentro de cualquiera de los dos presupuestos que se consideraron.
- La latencia medida excluye la espera del limitador de ritmo (`GEMINI_MIN_INTERVAL_S`, 4.2 s entre llamadas) que evita el límite de 15 pedidos por minuto de la capa gratuita.
- La latencia del API varía mucho entre corridas (p95 de 12 a 61 s). Con 17 casos, el p95 es casi el caso más lento.

# 13. Limitaciones

- Sin autenticación real: el cliente se identifica por el email del correo. En producción haría falta verificar al remitente.
- Dry-run: no se envían correos ni se mueve dinero. Los datos de pedidos, correos y el transportista son sintéticos.
- Estado en archivos JSON y SQLite, con un solo worker. No soporta concurrencia entre procesos.
- Una acción pendiente por run. El agente decide una tool por paso.
- Si el supervisor edita el monto, el texto del borrador no se recalcula: tiene que corregirlo en la misma edición.
- La evaluación con Gemini es una sola corrida de 17 casos con un modelo y temperatura 0: no mide la variabilidad entre corridas ni entre modelos, y con la capa gratuita un 429 puede fallar un caso (el gate lo marca como evidencia incompleta).
