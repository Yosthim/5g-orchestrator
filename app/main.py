"""Punto de entrada de la aplicación FastAPI."""

import logging
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse

from app.api.deps import build_orchestration
from app.api.routers import auth, flavors, health, templates, testbeds, users
from app.core.config import Settings, get_settings
from app.services.errors import ApiError

logger = logging.getLogger(__name__)


class _Reconciliable(Protocol):
    def reconcile(self) -> None: ...


def _workers_en_argv(argv: Sequence[str]) -> list[int]:
    """Valores de ``--workers N`` / ``--workers=N`` en la línea de comandos."""

    valores: list[int] = []
    for i, arg in enumerate(argv):
        crudo: str | None = None
        if arg == "--workers" and i + 1 < len(argv):
            crudo = argv[i + 1]
        elif arg.startswith("--workers="):
            crudo = arg.split("=", 1)[1]
        if crudo is not None:
            try:
                valores.append(int(crudo))
            except ValueError:
                continue
    return valores


def check_single_process(settings: Settings, argv: Sequence[str]) -> None:
    """Proceso único impuesto (doc maestro 6.1): cualquier indicio de >1 worker aborta.

    Se comprueban ``WORKERS`` (declaración del operador), ``WEB_CONCURRENCY`` y
    ``UVICORN_WORKERS`` (variables de las que uvicorn toma el número de workers) y
    ``--workers`` en ``argv``. Con ``--workers 2`` cada hijo falla en el arranque y el
    supervisor de uvicorn detiene el proceso padre.
    """

    origenes: list[tuple[str, int | None]] = [
        ("WORKERS", settings.WORKERS),
        ("WEB_CONCURRENCY", settings.WEB_CONCURRENCY),
        ("UVICORN_WORKERS", settings.UVICORN_WORKERS),
    ]
    origenes += [("--workers", n) for n in _workers_en_argv(argv)]
    for nombre, valor in origenes:
        if valor is not None and valor != 1:
            raise RuntimeError(
                f"{nombre}={valor}: el motor exige un único proceso "
                "(uvicorn app.main:app --workers 1); el lock de creación, el semáforo, "
                "el Reconciler y SQLite presuponen un solo proceso"
            )


def startup_sequence(
    settings: Settings, orchestration: _Reconciliable, argv: Sequence[str]
) -> None:
    """Orden del arranque (spec F5 §4): validaciones de configuración (F4, ya aplicadas
    al construir ``settings``) → proceso único → Reconciler."""

    check_single_process(settings, argv)
    orchestration.reconcile()


def _default_startup() -> None:
    settings = get_settings()  # validaciones de arranque de F4 (model_validator)
    startup_sequence(settings, build_orchestration(settings), sys.argv)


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
    content: dict[str, Any] = {"detail": exc.detail, "code": exc.code, **exc.extra}
    return JSONResponse(status_code=exc.status_code, content=content)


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


def create_app(startup: Callable[[], None] | None = None) -> FastAPI:
    """Construye la instancia FastAPI.

    ``startup`` se ejecuta en el lifespan antes de aceptar requests (por defecto:
    validaciones → proceso único → Reconciler contra el clúster real). Los tests
    inyectan uno que usa los fakes. Si lanza, el motor no arranca.
    """

    arranque = startup or _default_startup

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        arranque()
        logger.info("arranque completado: proceso único verificado y Reconciler ejecutado")
        yield

    app = FastAPI(title="5G Orchestrator", version="1.0.0", lifespan=lifespan)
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
