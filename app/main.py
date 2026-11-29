"""Punto de entrada de la aplicación FastAPI."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse

from app.api.routers import auth, flavors, health, templates, testbeds, users
from app.services.errors import ApiError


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


def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code}
    )


def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 con ``{detail, code, errors}``; no repite el input (puede traer K/OPc)."""

    errors = [
        {"loc": list(e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")}
        for e in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {
                "detail": "La solicitud no es válida; revisa los campos indicados",
                "code": "VALIDATION_ERROR",
                "errors": errors,
            }
        ),
    )


def create_app() -> FastAPI:
    """Construye la instancia FastAPI."""

    app = FastAPI(title="5G Orchestrator", version="0.3.0")
    app.add_exception_handler(HTTPException, _error_handler)
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(users.router)
    app.include_router(templates.router)
    app.include_router(flavors.router)
    app.include_router(testbeds.router)
    return app


app = create_app()
