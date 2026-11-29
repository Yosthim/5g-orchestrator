"""Seed: usuario estudiante, admin, flavors ``small``/``medium`` y plantilla por defecto.

Uso: ``uv run python -m scripts.seed`` (necesita ``.env`` con SEED_PASSWORD,
SEED_ADMIN_PASSWORD y ``helm``).
Idempotente. La plantilla se registra con ``TemplateService`` (el mismo camino que
``POST /templates``): solo entra si ``helm lint`` Y ``helm template`` pasan con los values
de ejemplo de los dos modos de exposición y su versión de contrato es compatible.
"""

import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import Flavor, User
from app.orchestration.helm_client import HelmClient
from app.schemas.user import normalizar_email
from app.services.errors import ApiError
from app.services.templates import TemplateService

DEFAULT_CHART = "open5gs-core-full-1.1.0.tgz"
DEFAULT_TEMPLATE_NAME = "open5gs-core-full"

# Doc maestro §3.2: flavors como datos de seed (id, cpu, memory, max_pods).
FLAVORS: tuple[tuple[str, str, str, int], ...] = (
    ("small", "2", "4Gi", 15),
    ("medium", "4", "8Gi", 20),
)


class SeedError(Exception):
    """El seed no pudo completarse."""


def _asegurar_usuario(session: Session, email: str, password: str, role: str) -> None:
    email = normalizar_email(email)
    if session.scalar(select(User).where(User.email == email)) is None:
        session.add(User(email=email, password_hash=hash_password(password), role=role))


def seed(session: Session, helm: HelmClient, settings: Settings) -> None:
    if not settings.SEED_PASSWORD:
        raise SeedError("Define SEED_PASSWORD en el entorno para crear el usuario seed")
    if not settings.SEED_ADMIN_PASSWORD:
        raise SeedError("Define SEED_ADMIN_PASSWORD en el entorno para crear el admin seed")

    _asegurar_usuario(session, settings.SEED_EMAIL, settings.SEED_PASSWORD, "student")
    _asegurar_usuario(session, settings.SEED_ADMIN_EMAIL, settings.SEED_ADMIN_PASSWORD, "admin")

    for fid, cpu, memory, max_pods in FLAVORS:
        if session.get(Flavor, fid) is None:
            session.add(Flavor(id=fid, cpu=cpu, memory=memory, max_pods=max_pods))
    session.commit()

    chart = Path(settings.CHARTS_DIR) / DEFAULT_CHART
    if not chart.is_file():
        raise SeedError(f"Falta {chart}")
    admin = session.scalar(
        select(User).where(User.email == normalizar_email(settings.SEED_ADMIN_EMAIL))
    )
    assert admin is not None

    try:
        TemplateService(session, helm, settings).register(
            admin,
            DEFAULT_TEMPLATE_NAME,
            "Core 5G Open5GS completo (plantilla por defecto)",
            "amf,smf,upf,nrf,ausf,udm,udr,pcf,bsf,nssf,scp,mongodb",
            chart.read_bytes(),
        )
    except ApiError as exc:
        if exc.code == "TEMPLATE_VERSION_EXISTS":
            return  # ya registrada: idempotente
        raise SeedError(f"La plantilla no pasó la validación y no se registró: {exc}") from exc


def main() -> None:
    from app.db.session import SessionLocal

    settings = get_settings()
    helm = HelmClient(settings.HELM_BIN, settings.HELM_TIMEOUT, settings.KUBECONFIG_PATH)
    with SessionLocal() as session:
        try:
            seed(session, helm, settings)
        except SeedError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(1)
    print("Seed completado")


if __name__ == "__main__":
    main()
