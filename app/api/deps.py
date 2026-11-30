"""Dependencias FastAPI compartidas."""

from collections.abc import Iterator

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import InvalidTokenError, decode_token
from app.db.models import User
from app.db.session import SessionLocal
from app.orchestration.helm_client import HelmClient
from app.orchestration.k8s_client import K8sClient
from app.orchestration.service import OrchestrationService
from app.services.templates import TemplateService
from app.services.testbeds import TestbedService
from app.services.users import UserService

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)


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


def get_helm(settings: Settings = Depends(get_settings)) -> HelmClient:
    return HelmClient(settings.HELM_BIN, settings.HELM_TIMEOUT, settings.KUBECONFIG_PATH)


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    def _no_autorizado(detail: str) -> HTTPException:
        return HTTPException(
            status_code=401,
            detail={"detail": detail, "code": "INVALID_TOKEN"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not token:
        raise _no_autorizado("Falta el token de autenticación")
    try:
        payload = decode_token(token, settings)
    except InvalidTokenError as exc:
        raise _no_autorizado("Token inválido o expirado") from exc
    # El rol que decide el acceso es el de la fila en DB, nunca el claim del token.
    user = db.get(User, payload.sub)
    if user is None:
        raise _no_autorizado("El usuario del token no existe")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Exige rol ``admin`` (leído de la DB); ``403 NOT_ADMIN`` en otro caso."""

    if user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail={"detail": "Operación reservada a administradores", "code": "NOT_ADMIN"},
        )
    return user


def get_user_service(db: Session = Depends(get_db)) -> UserService:
    return UserService(db)


def build_orchestration(settings: Settings) -> OrchestrationService:
    """Orquestación real fuera de un request (lifespan: Reconciler de arranque)."""

    return OrchestrationService(
        K8sClient(kubeconfig_path=settings.KUBECONFIG_PATH),
        HelmClient(settings.HELM_BIN, settings.HELM_TIMEOUT, settings.KUBECONFIG_PATH),
        SessionLocal,
        settings,
    )


def get_orchestration(
    k8s: K8sClient = Depends(get_k8s),
    helm: HelmClient = Depends(get_helm),
    settings: Settings = Depends(get_settings),
) -> OrchestrationService:
    # Las tareas abren su propia sesión (nunca reutilizan la del request).
    return OrchestrationService(k8s, helm, SessionLocal, settings)


def get_template_service(
    db: Session = Depends(get_db),
    helm: HelmClient = Depends(get_helm),
    settings: Settings = Depends(get_settings),
) -> TemplateService:
    return TemplateService(db, helm, settings)


def get_testbed_service(
    db: Session = Depends(get_db),
    k8s: K8sClient = Depends(get_k8s),
    settings: Settings = Depends(get_settings),
) -> TestbedService:
    return TestbedService(db, k8s, settings)
