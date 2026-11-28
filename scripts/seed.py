"""Seed: usuario estudiante, admin, flavor ``small`` y plantilla por defecto.

Uso: ``uv run python -m scripts.seed`` (necesita ``.env`` con SEED_PASSWORD,
SEED_ADMIN_PASSWORD y ``helm``).
Idempotente. La plantilla solo se registra si ``helm lint`` Y ``helm template`` pasan
con los values de ejemplo del contrato (``helm lint`` degrada los ``fail()`` a INFO).
"""

import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import Flavor, Template, User
from app.orchestration.helm_client import HelmClient, HelmError
from app.schemas.user import normalizar_email

DEFAULT_CHART = "open5gs-core-full-1.1.0.tgz"
EXAMPLE_VALUES = "valores-prueba.yaml"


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

    if session.get(Flavor, "small") is None:
        session.add(Flavor(id="small", cpu="2", memory="4Gi", max_pods=15))
    session.commit()

    charts = Path(settings.CHARTS_DIR)
    chart = charts / DEFAULT_CHART
    values = charts / EXAMPLE_VALUES
    if not chart.is_file() or not values.is_file():
        raise SeedError(f"Faltan {chart} o {values}")
    try:
        helm.lint(str(chart), str(values))
        helm.template(str(chart), str(values))
        meta = helm.show_chart(str(chart))
    except HelmError as exc:
        raise SeedError(f"La plantilla no pasó la validación y no se registró: {exc}") from exc

    existe = session.scalar(
        select(Template).where(
            Template.name == meta["name"], Template.version == meta["version"]
        )
    )
    if existe is None:
        session.add(
            Template(
                name=meta["name"],
                version=meta["version"],
                chart_path=str(chart),
                description="Core 5G Open5GS completo (plantilla por defecto del MVP)",
                cnf_list="amf,smf,upf,nrf,ausf,udm,udr,pcf,bsf,nssf,scp,mongodb",
                is_active=True,
            )
        )
        session.commit()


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
