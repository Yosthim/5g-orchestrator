"""Punto de entrada de la aplicación FastAPI."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse

from app.api.routers import health


def _error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Normaliza toda ``HTTPException`` al schema ``Error`` ``{detail, code}``.

    Si el ``detail`` ya es un dict con ``detail``/``code`` se respeta; si es un
    string se envuelve con un ``code`` genérico derivado del status HTTP.
    """

    detail = exc.detail
    if isinstance(detail, dict) and "detail" in detail and "code" in detail:
        payload: dict[str, Any] = detail
    else:
        payload = {"detail": str(detail), "code": f"HTTP_{exc.status_code}"}
    return JSONResponse(status_code=exc.status_code, content=payload, headers=exc.headers)


def create_app() -> FastAPI:
    """Construye la instancia FastAPI (Fase 0: solo router de salud)."""

    app = FastAPI(title="5G Orchestrator", version="0.0.1")
    app.add_exception_handler(HTTPException, _error_handler)
    app.include_router(health.router)
    return app


app = create_app()
