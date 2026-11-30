"""scripts/seed.py: usuarios (estudiante y admin), flavor y plantilla (solo si lint+template
pasan)."""

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import verify_password
from app.db.models import Flavor, Template, User
from scripts.seed import SeedError, seed
from tests.conftest import FakeHelmClient


@pytest.fixture
def seed_settings(tmp_path: Path) -> Settings:
    (tmp_path / "open5gs-core-full-1.1.0.tgz").write_bytes(b"tgz")
    for values in ("valores-prueba.yaml", "valores-dedicated.yaml"):
        (tmp_path / values).write_text("global: {}\n", encoding="utf-8")
    return Settings(  # type: ignore[call-arg]
        _env_file=None,  # hermético: el .env local (p. ej. dedicated-ip) no debe filtrarse
        JWT_SECRET="s", NODE_IP="10.0.2.15", CHARTS_DIR=str(tmp_path),
        SEED_EMAIL="seed@example.com", SEED_PASSWORD="clave-123",
        SEED_ADMIN_EMAIL="Admin@Example.com", SEED_ADMIN_PASSWORD="clave-admin-123",
    )


def test_seed_creates_everything(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings, call_log: list[str]
) -> None:
    seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]

    user = db_session.scalar(select(User).where(User.role == "student"))
    assert user.email == "seed@example.com" and user.role == "student"
    assert verify_password("clave-123", user.password_hash)
    flavor = db_session.get(Flavor, "small")
    assert (flavor.cpu, flavor.memory, flavor.max_pods) == ("2", "4Gi", 15)
    medium = db_session.get(Flavor, "medium")
    assert (medium.cpu, medium.memory, medium.max_pods) == ("4", "8Gi", 20)
    tpl = db_session.scalar(select(Template))
    assert (tpl.name, tpl.version) == ("open5gs-core-full", "1.1.0")
    assert tpl.chart_path.endswith("open5gs-core-full-1.1.0.tgz")
    assert tpl.created_by is not None and tpl.is_active
    assert call_log == ["helm.lint", "helm.template"] * 2 + ["helm.show_chart"]
    assert fake_helm.lint_calls == ["valores-prueba.yaml", "valores-dedicated.yaml"]
    # Registro in situ: el tgz que ya vive en CHARTS_DIR no se toca.
    assert (Path(seed_settings.CHARTS_DIR) / "open5gs-core-full-1.1.0.tgz").read_bytes() == b"tgz"


def test_seed_is_idempotent(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]
    seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]

    assert len(db_session.scalars(select(User)).all()) == 2  # estudiante + admin
    assert len(db_session.scalars(select(Template)).all()) == 1
    assert len(db_session.scalars(select(Flavor)).all()) == 2  # small + medium


def test_seed_rejects_template_when_template_fails(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    fake_helm.template_result = "error"

    with pytest.raises(SeedError):
        seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]

    assert db_session.scalars(select(Template)).all() == []


def test_seed_rejects_template_when_lint_fails(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings, call_log: list[str]
) -> None:
    fake_helm.lint_result = "error"

    with pytest.raises(SeedError):
        seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]

    assert db_session.scalars(select(Template)).all() == []
    assert "helm.template" not in call_log


def test_seed_rejects_template_when_dedicated_fails(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    fake_helm.template_result = {"valores-dedicated.yaml": "error"}

    with pytest.raises(SeedError):
        seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]

    assert db_session.scalars(select(Template)).all() == []


def test_seed_requires_password(db_session: Session, fake_helm: FakeHelmClient) -> None:
    sin_clave = Settings(  # type: ignore[call-arg]
        _env_file=None,  # hermético: el .env local (p. ej. dedicated-ip) no debe filtrarse
        JWT_SECRET="s", NODE_IP="10.0.2.15", SEED_PASSWORD=None, SEED_ADMIN_PASSWORD="x" * 8
    )

    with pytest.raises(SeedError):
        seed(db_session, fake_helm, sin_clave)  # type: ignore[arg-type]


def test_seed_creates_admin(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]

    admin = db_session.scalar(select(User).where(User.role == "admin"))
    assert admin.email == "admin@example.com"  # normalizado a minúsculas
    assert verify_password("clave-admin-123", admin.password_hash)


def test_seed_requires_admin_password(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    sin_admin = seed_settings.model_copy(update={"SEED_ADMIN_PASSWORD": None})

    with pytest.raises(SeedError):
        seed(db_session, fake_helm, sin_admin)  # type: ignore[arg-type]

    assert db_session.scalars(select(User)).all() == []
