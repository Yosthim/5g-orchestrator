# 5g-orchestrator

Motor de orquestación multiusuario de testbeds Core 5G (Open5GS) sobre K3s.
Prototipo académico de tesis. **Fase 0 — Andamiaje**: esqueleto FastAPI,
configuración por entorno, SQLite + Alembic (tablas `users`, `templates`,
`flavors`, `testbeds`), `K8sClient.ping()`, endpoint `/healthz` y CI mínima.
Todavía no hay autenticación ni orquestación.

## Requisitos

- Python ≥ 3.11
- [`uv`](https://docs.astral.sh/uv/)

## Puesta en marcha

```bash
uv sync                      # instala dependencias en .venv/
cp .env.example .env         # ajustar DATABASE_URL / KUBECONFIG_PATH
uv run alembic upgrade head  # crea el schema en la SQLite
uv run uvicorn app.main:app --workers 1
```

`GET /healthz` responde `200` con `{"status":"ok","db":true,"k8s":true}` cuando
la DB y el API de Kubernetes están accesibles; `503` con `{"detail","code"}`
(`DB_UNAVAILABLE` / `K8S_UNAVAILABLE`) en caso contrario.

## Desarrollo

```bash
uv run pytest                # suite unitaria (los tests de integración se excluyen por marker)
uv run ruff check app tests  # lint
```

Definition of done de cada tarea: suite en verde + `ruff` limpio.
