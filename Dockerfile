ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE} AS build
USER root
WORKDIR /build
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --no-compile -r requirements.txt
COPY build_runtime.py .
RUN python -B build_runtime.py

FROM scratch
COPY --from=build /runtime/ /
ENV PATH=/usr/local/bin:/usr/bin:/bin \
    LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2
WORKDIR /app
COPY --chown=1000:1000 app/ /app/app/
USER appuser
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
