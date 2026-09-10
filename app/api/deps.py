"""Dependencias FastAPI compartidas."""

from collections.abc import Iterator

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import SessionLocal
from app.orchestration.k8s_client import K8sClient


def get_db() -> Iterator[Session]:
    """Provee una sesión de DB por request y la cierra al terminar."""

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def get_k8s(settings: Settings = Depends(get_settings)) -> K8sClient:
    """Provee el cliente Kubernetes configurado desde :class:`Settings`."""

    return K8sClient(kubeconfig_path=settings.KUBECONFIG_PATH)
