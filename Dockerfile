FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ /app/src/
COPY carrier/ /app/carrier/
COPY data/ /app/data/
COPY skills/ /app/skills/
COPY streamlit_app.py /app/
COPY .streamlit/ /app/.streamlit/
ENV PYTHONPATH=/app/src POSTVENTA_RUNTIME_DIR=/app/runtime
RUN mkdir -p /app/runtime
# Un solo worker: JsonCheckpointStore es una implementación didáctica (Clase 14).
CMD ["uvicorn", "ai_agent_course.postventa_api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
