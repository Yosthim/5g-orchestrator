"""Router de salud operativa del motor."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_k8s
from app.orchestration.k8s_client import K8sClient

router = APIRouter()


@router.get("/healthz")
def healthz(
    db: Session = Depends(get_db),
    k8s: K8sClient = Depends(get_k8s),
) -> dict[str, Any]:
    """Verifica DB y API de Kubernetes.

    200 con ``{status, db, k8s}`` si ambas responden; 503 con ``{detail, code}``
    en cuanto una falla.
    """

    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except SQLAlchemyError:
        db_ok = False

    k8s_ok = k8s.ping()

    if not k8s_ok:
        raise HTTPException(
            status_code=503,
            detail={"detail": "API de Kubernetes inalcanzable", "code": "K8S_UNAVAILABLE"},
        )
    if not db_ok:
        raise HTTPException(
            status_code=503,
            detail={"detail": "Base de datos inalcanzable", "code": "DB_UNAVAILABLE"},
        )

    return {"status": "ok", "db": True, "k8s": True}
