"""scripts/seed.py: usuarios (estudiante y admin), flavor y plantilla (solo si lint+template
pasan)."""

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.security import verify_password
from app.db.models import Flavor, Template, User
from scripts.seed import SeedError, main, seed, upsert_flavor, upsert_template, upsert_user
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


# ================================================================ F7: upserts


def _volcado(db: Session) -> list[tuple]:
    db.expire_all()
    usuarios = db.scalars(select(User).order_by(User.email))
    flavors = db.scalars(select(Flavor).order_by(Flavor.id))
    plantillas = db.scalars(select(Template).order_by(Template.id))
    return (
        [("user", u.id, u.email, u.role, u.password_hash, u.created_at) for u in usuarios]
        + [("flavor", f.id, f.cpu, f.memory, f.max_pods, f.is_active) for f in flavors]
        + [
            ("template", t.id, t.name, t.version, t.chart_path, t.is_active, t.created_at)
            for t in plantillas
        ]
    )


def test_seed_twice_leaves_identical_state(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    """V7-2: la segunda corrida no cambia ninguna fila (ni los hashes Argon2)."""

    primera: list[str] = []
    segunda: list[str] = []
    seed(db_session, fake_helm, seed_settings, with_test_flavors=True,  # type: ignore[arg-type]
         informar=primera.append)
    antes = _volcado(db_session)

    seed(db_session, fake_helm, seed_settings, with_test_flavors=True,  # type: ignore[arg-type]
         informar=segunda.append)

    assert _volcado(db_session) == antes
    assert len(primera) == len(segunda) == 6  # 2 usuarios + 3 flavors + 1 plantilla
    assert all(linea.endswith(": creado") for linea in primera)
    assert all(linea.endswith(": sin cambios") for linea in segunda)


@pytest.mark.parametrize("con_flag", [False, True])
def test_seed_test_flavor_only_with_flag(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings, con_flag: bool
) -> None:
    seed(db_session, fake_helm, seed_settings, with_test_flavors=con_flag)  # type: ignore[arg-type]

    tiny = db_session.get(Flavor, "tiny")
    if con_flag:
        assert (tiny.cpu, tiny.memory, tiny.max_pods, tiny.is_active) == ("1", "2Gi", 15, True)
    else:
        assert tiny is None


def test_upsert_flavor_updates_and_reactivates(db_session: Session) -> None:
    db_session.add(Flavor(id="small", cpu="1", memory="1Gi", max_pods=3, is_active=False))
    db_session.commit()

    resultado = upsert_flavor(db_session, "small", "2", "4Gi", 15)

    flavor = db_session.get(Flavor, "small")
    assert resultado == "actualizado y reactivado"
    assert (flavor.cpu, flavor.memory, flavor.max_pods, flavor.is_active) == ("2", "4Gi", 15, True)


def test_upsert_user_applies_new_password_and_role(db_session: Session) -> None:
    assert upsert_user(db_session, "A@x.pe", "clave-vieja-1", "student") == "creado"
    hash_inicial = db_session.scalar(select(User.password_hash))

    assert upsert_user(db_session, "a@x.pe", "clave-vieja-1", "student") == "sin cambios"
    assert db_session.scalar(select(User.password_hash)) == hash_inicial
    assert upsert_user(db_session, "a@x.pe", "clave-nueva-1", "admin") == "actualizado"

    user = db_session.scalars(select(User)).one()
    assert user.role == "admin"
    assert verify_password("clave-nueva-1", user.password_hash)


def test_seed_reactivates_deactivated_template(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    seed(db_session, fake_helm, seed_settings)  # type: ignore[arg-type]
    db_session.scalars(select(Template)).one().is_active = False
    db_session.commit()
    lineas: list[str] = []

    seed(db_session, fake_helm, seed_settings, informar=lineas.append)  # type: ignore[arg-type]

    assert db_session.scalars(select(Template)).one().is_active
    assert lineas[-1].endswith(": reactivado")


def test_seed_rejects_different_tgz_without_row(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings, tmp_path: Path
) -> None:
    """Un tgz distinto ya presente en CHARTS_DIR sin fila no pasa por «ya registrada»."""

    otro = tmp_path / "otro.tgz"
    otro.write_bytes(b"contenido distinto")
    admin = User(email="adm@x.pe", password_hash="x", role="admin")
    db_session.add(admin)
    db_session.commit()

    with pytest.raises(SeedError, match="sin plantilla registrada"):
        upsert_template(
            db_session, fake_helm, "open5gs-core-full", otro,  # type: ignore[arg-type]
            settings=seed_settings, created_by=admin,
        )

    assert db_session.scalars(select(Template)).all() == []


def test_seed_requires_distinct_emails(
    db_session: Session, fake_helm: FakeHelmClient, seed_settings: Settings
) -> None:
    iguales = seed_settings.model_copy(update={"SEED_ADMIN_EMAIL": "SEED@example.com"})

    with pytest.raises(SeedError, match="distintos"):
        seed(db_session, fake_helm, iguales)  # type: ignore[arg-type]

    assert db_session.scalars(select(User)).all() == []


def test_seed_main_parses_flag_and_reports(
    session_factory: sessionmaker[Session],
    fake_helm: FakeHelmClient,
    seed_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("scripts.seed.get_settings", lambda: seed_settings)
    monkeypatch.setattr("scripts.seed.HelmClient", lambda *_: fake_helm)
    monkeypatch.setattr("app.db.session.SessionLocal", session_factory)

    main(["--with-test-flavors"])

    salida = capsys.readouterr().out
    assert "flavor tiny: creado" in salida and "Seed completado" in salida
    assert "clave-123" not in salida and "clave-admin-123" not in salida
