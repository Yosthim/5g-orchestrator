"""Seed: usuario estudiante, admin, flavors ``small``/``medium`` y plantilla por defecto.

Uso: ``uv run python -m scripts.seed [--with-test-flavors]`` (necesita ``.env`` con
SEED_PASSWORD, SEED_ADMIN_PASSWORD y ``helm``). ``--with-test-flavors`` añade el flavor
``tiny``, menor que la suma de la plantilla, que usa el escenario E2E-3.

Idempotente (upserts): cada objeto se crea, se actualiza, se reactiva o se deja sin
cambios, y así se informa. La plantilla se registra con ``TemplateService`` (el mismo
camino que ``POST /templates``): solo entra si ``helm lint`` Y ``helm template`` pasan con
los values de ejemplo de los dos modos de exposición y su versión de contrato es
compatible.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import hash_password, verify_password
from app.db.models import Flavor, Template, User
from app.orchestration.helm_client import HelmClient, HelmError
from app.schemas.user import normalizar_email
from app.services.errors import ApiError
from app.services.templates import TemplateService

DEFAULT_CHART = "open5gs-core-full-1.1.0.tgz"
DEFAULT_TEMPLATE_NAME = "open5gs-core-full"
_TEMPLATE_DESCRIPTION = "Core 5G Open5GS completo (plantilla por defecto)"
_TEMPLATE_CNFS = "amf,smf,upf,nrf,ausf,udm,udr,pcf,bsf,nssf,scp,mongodb"

# Doc maestro §3.2: flavors como datos de seed (id, cpu, memory, max_pods).
FLAVORS: tuple[tuple[str, str, str, int], ...] = (
    ("small", "2", "4Gi", 15),
    ("medium", "4", "8Gi", 20),
)
# Solo con --with-test-flavors: no cabe la plantilla por defecto (E2E-3, quota).
TEST_FLAVORS: tuple[tuple[str, str, str, int], ...] = (("tiny", "1", "2Gi", 15),)

CREADO = "creado"
ACTUALIZADO = "actualizado"
REACTIVADO = "reactivado"
SIN_CAMBIOS = "sin cambios"


class SeedError(Exception):
    """El seed no pudo completarse."""


def upsert_user(db: Session, email: str, password: str, role: str) -> str:
    """Crea el usuario o ajusta su rol y su clave a los del entorno.

    El hash solo se regenera si la clave actual no verifica: Argon2 usa sal aleatoria y
    re-hashear en cada corrida cambiaría la fila sin motivo.
    """

    email = normalizar_email(email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        db.add(User(email=email, password_hash=hash_password(password), role=role))
        db.commit()
        return CREADO
    cambiado = False
    if user.role != role:
        user.role = role
        cambiado = True
    if not verify_password(password, user.password_hash):
        user.password_hash = hash_password(password)
        cambiado = True
    if not cambiado:
        return SIN_CAMBIOS
    db.commit()
    return ACTUALIZADO


def upsert_flavor(db: Session, id: str, cpu: str, memory: str, max_pods: int) -> str:
    """Crea el flavor, o iguala sus recursos a los del seed y lo reactiva."""

    flavor = db.get(Flavor, id)
    if flavor is None:
        db.add(Flavor(id=id, cpu=cpu, memory=memory, max_pods=max_pods))
        db.commit()
        return CREADO
    acciones = []
    if (flavor.cpu, flavor.memory, flavor.max_pods) != (cpu, memory, max_pods):
        flavor.cpu, flavor.memory, flavor.max_pods = cpu, memory, max_pods
        acciones.append(ACTUALIZADO)
    if not flavor.is_active:
        flavor.is_active = True
        acciones.append(REACTIVADO)
    if not acciones:
        return SIN_CAMBIOS
    db.commit()
    return " y ".join(acciones)


def upsert_template(
    db: Session,
    helm: HelmClient,
    name: str,
    chart_path: Path,
    *,
    settings: Settings,
    created_by: User,
) -> str:
    """Registra la plantilla; si esa versión ya existe no la sobrescribe (solo reactiva)."""

    if not chart_path.is_file():
        raise SeedError(f"Falta {chart_path}")
    try:
        TemplateService(db, helm, settings).register(
            created_by, name, _TEMPLATE_DESCRIPTION, _TEMPLATE_CNFS, chart_path.read_bytes()
        )
        return CREADO
    except ApiError as exc:
        if exc.code != "TEMPLATE_VERSION_EXISTS":
            raise SeedError(f"La plantilla no pasó la validación y no se registró: {exc}") from exc

    try:
        version = helm.show_chart(str(chart_path)).get("version")
    except HelmError as exc:
        raise SeedError(f"No se pudieron leer los metadatos de {chart_path}: {exc}") from exc
    tpl = db.scalar(select(Template).where(Template.name == name, Template.version == version))
    if tpl is None:
        raise SeedError(
            f"CHARTS_DIR ya tiene un {name}-{version}.tgz distinto de {chart_path} "
            "y sin plantilla registrada; revísalo antes de repetir el seed"
        )
    if tpl.is_active:
        return SIN_CAMBIOS
    tpl.is_active = True
    db.commit()
    return REACTIVADO


def seed(
    session: Session,
    helm: HelmClient,
    settings: Settings,
    *,
    with_test_flavors: bool = False,
    informar: Callable[[str], None] = print,
) -> None:
    if not settings.SEED_PASSWORD:
        raise SeedError("Define SEED_PASSWORD en el entorno para crear el usuario seed")
    if not settings.SEED_ADMIN_PASSWORD:
        raise SeedError("Define SEED_ADMIN_PASSWORD en el entorno para crear el admin seed")
    admin_email = normalizar_email(settings.SEED_ADMIN_EMAIL)
    if normalizar_email(settings.SEED_EMAIL) == admin_email:
        raise SeedError("SEED_EMAIL y SEED_ADMIN_EMAIL deben ser distintos")

    for email, password, role in (
        (settings.SEED_EMAIL, settings.SEED_PASSWORD, "student"),
        (settings.SEED_ADMIN_EMAIL, settings.SEED_ADMIN_PASSWORD, "admin"),
    ):
        resultado = upsert_user(session, email, password, role)
        informar(f"usuario {normalizar_email(email)} ({role}): {resultado}")

    for fid, cpu, memory, max_pods in FLAVORS + (TEST_FLAVORS if with_test_flavors else ()):
        informar(f"flavor {fid}: {upsert_flavor(session, fid, cpu, memory, max_pods)}")

    admin = session.scalar(select(User).where(User.email == admin_email))
    assert admin is not None
    resultado = upsert_template(
        session,
        helm,
        DEFAULT_TEMPLATE_NAME,
        Path(settings.CHARTS_DIR) / DEFAULT_CHART,
        settings=settings,
        created_by=admin,
    )
    informar(f"plantilla {DEFAULT_TEMPLATE_NAME} ({DEFAULT_CHART}): {resultado}")


def main(argv: Sequence[str] | None = None) -> None:
    from app.db.session import SessionLocal

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--with-test-flavors",
        action="store_true",
        help="añade el flavor de prueba 'tiny' (E2E-3)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    helm = HelmClient(settings.HELM_BIN, settings.HELM_TIMEOUT, settings.KUBECONFIG_PATH)
    with SessionLocal() as session:
        try:
            seed(session, helm, settings, with_test_flavors=args.with_test_flavors)
        except SeedError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(1)
    print("Seed completado")


if __name__ == "__main__":
    main()
