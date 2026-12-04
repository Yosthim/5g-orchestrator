"""Registro, listado y desactivación de plantillas (F3: A3-1..A3-4, A2-5)."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Template, User
from app.orchestration.helm_client import HelmError
from app.services.errors import ApiError
from app.services.templates import EXAMPLE_VALUES, TemplateService
from tests.conftest import SEED_EMAIL, FakeHelmClient, Seeded, build_payload, login_headers

CHART = b"\x1f\x8b-chart-de-prueba"
HOSTPORT, DEDICATED = EXAMPLE_VALUES


@pytest.fixture
def charts_dir(tmp_path: Path) -> Path:
    d = tmp_path / "charts"
    d.mkdir()
    for v in EXAMPLE_VALUES:
        (d / v).write_text("global: {}\n", encoding="utf-8")
    return d


@pytest.fixture
def settings(charts_dir: Path) -> Settings:
    """Sobrescribe el fixture global: CHARTS_DIR aislado y tope de subida pequeño."""

    return Settings(  # type: ignore[call-arg]
        _env_file=None,  # hermético: el .env local (p. ej. dedicated-ip) no debe filtrarse
        JWT_SECRET="secreto-de-pruebas-no-usar-en-produccion",
        NODE_IP="10.0.2.15",
        KUBECONFIG_PATH="/tmp/kubeconfig-prueba",
        CHARTS_DIR=str(charts_dir),
        MAX_CHART_BYTES=1024,
    )


def _registrar(
    client: TestClient, headers: dict[str, str], data: bytes = CHART, **form: Any
) -> Any:
    campos = {"name": "core-lab", "description": "core de prueba", "cnf_list": "amf,smf,upf"}
    campos.update(form)
    return client.post(
        "/templates",
        files={"chart": ("chart.tgz", data, "application/gzip")},
        data=campos,
        headers=headers,
    )


def _archivos(charts_dir: Path) -> set[str]:
    return {p.name for p in charts_dir.iterdir()} - set(EXAMPLE_VALUES)


def _sin_residuos(db: Session, charts_dir: Path, fake_helm: FakeHelmClient) -> None:
    assert db.scalars(select(Template).where(Template.name == "core-lab")).all() == []
    assert _archivos(charts_dir) == set()
    assert fake_helm.charts_seen, "helm debió recibir el temporal"
    assert all(not Path(p).exists() for p in fake_helm.charts_seen)


# ------------------------------------------------------------------- A3-1 registro


def test_template_register_ok(
    client: TestClient,
    admin_headers: dict[str, str],
    admin_user: User,
    fake_helm: FakeHelmClient,
    charts_dir: Path,
    db_session: Session,
    call_log: list[str],
) -> None:
    call_log.clear()  # descarta el login
    resp = _registrar(client, admin_headers)

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {
        "id", "name", "version", "description", "cnf_list", "is_active", "created_at",
    }
    assert (body["name"], body["version"], body["is_active"]) == ("core-lab", "1.1.0", True)
    assert (body["description"], body["cnf_list"]) == ("core de prueba", "amf,smf,upf")
    assert {"helm.lint", "helm.template", "helm.show_chart"} <= set(call_log)
    dest = charts_dir / "core-lab-1.1.0.tgz"
    assert dest.read_bytes() == CHART
    tpl = db_session.get(Template, body["id"])
    assert tpl.chart_path == str(dest) and tpl.created_by == admin_user.id
    assert all(not Path(p).exists() for p in fake_helm.charts_seen)  # temporal borrado


def test_template_register_validates_both_modes(
    client: TestClient, admin_headers: dict[str, str], fake_helm: FakeHelmClient
) -> None:
    resp = _registrar(client, admin_headers)

    assert resp.status_code == 201
    assert fake_helm.lint_calls == [HOSTPORT, DEDICATED]
    assert fake_helm.template_calls == [HOSTPORT, DEDICATED]


@pytest.mark.parametrize(
    ("contract", "esperado"),
    [("1.1", 201), ("1.0", 201), ("2.0", 400), (None, 400), ("abc", 400)],
)
def test_template_contract_major_unsupported_400(
    client: TestClient,
    admin_headers: dict[str, str],
    fake_helm: FakeHelmClient,
    charts_dir: Path,
    db_session: Session,
    contract: str | None,
    esperado: int,
) -> None:
    fake_helm.show_chart_result["contract"] = contract

    resp = _registrar(client, admin_headers)

    assert resp.status_code == esperado, resp.text
    if esperado == 400:
        assert resp.json()["code"] == "CONTRACT_VERSION_UNSUPPORTED"
        _sin_residuos(db_session, charts_dir, fake_helm)


# --------------------------------------------------------------- A3-2 sin residuos


def test_template_lint_fails_400(
    client: TestClient,
    admin_headers: dict[str, str],
    fake_helm: FakeHelmClient,
    charts_dir: Path,
    db_session: Session,
) -> None:
    fake_helm.lint_result = "error"

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (400, "CHART_LINT_FAILED")
    assert fake_helm.template_calls == []
    _sin_residuos(db_session, charts_dir, fake_helm)


def test_template_template_fails_400(
    client: TestClient,
    admin_headers: dict[str, str],
    fake_helm: FakeHelmClient,
    charts_dir: Path,
    db_session: Session,
) -> None:
    fake_helm.template_result = "error"

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (400, "CHART_LINT_FAILED")
    assert "helm.show_chart" not in fake_helm.call_log
    _sin_residuos(db_session, charts_dir, fake_helm)


def test_template_fails_in_dedicated_only_400(
    client: TestClient,
    admin_headers: dict[str, str],
    fake_helm: FakeHelmClient,
    charts_dir: Path,
    db_session: Session,
) -> None:
    fake_helm.template_result = {HOSTPORT: "ok", DEDICATED: "error"}

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (400, "CHART_LINT_FAILED")
    assert DEDICATED in resp.json()["detail"]
    assert fake_helm.template_calls == [HOSTPORT, DEDICATED]
    _sin_residuos(db_session, charts_dir, fake_helm)


def test_template_upload_too_large_4xx(
    client: TestClient,
    admin_headers: dict[str, str],
    fake_helm: FakeHelmClient,
    charts_dir: Path,
    db_session: Session,
) -> None:
    resp = _registrar(client, admin_headers, data=b"x" * 1025)  # MAX_CHART_BYTES=1024

    assert (resp.status_code, resp.json()["code"]) == (413, "CHART_TOO_LARGE")
    assert fake_helm.lint_calls == [] and fake_helm.charts_seen == []
    assert _archivos(charts_dir) == set()
    assert db_session.scalars(select(Template).where(Template.name == "core-lab")).all() == []


def test_template_bad_name_422(client: TestClient, admin_headers: dict[str, str]) -> None:
    resp = _registrar(client, admin_headers, name="Core_Lab")

    assert resp.status_code == 422


# ------------------------------------------------------------------ A3-3 duplicado


def test_template_duplicate_409(
    client: TestClient,
    admin_headers: dict[str, str],
    charts_dir: Path,
    db_session: Session,
) -> None:
    assert _registrar(client, admin_headers).status_code == 201

    resp = _registrar(client, admin_headers, data=b"\x1f\x8b-otro-contenido")

    assert (resp.status_code, resp.json()["code"]) == (409, "TEMPLATE_VERSION_EXISTS")
    assert (charts_dir / "core-lab-1.1.0.tgz").read_bytes() == CHART  # no se sobrescribe
    assert len(db_session.scalars(select(Template).where(Template.name == "core-lab")).all()) == 1


def test_template_register_in_place_identical_ok(
    client: TestClient, admin_headers: dict[str, str], charts_dir: Path
) -> None:
    """Sin fila y con el tgz idéntico ya en CHARTS_DIR (caso del seed): se reutiliza."""

    (charts_dir / "core-lab-1.1.0.tgz").write_bytes(CHART)

    resp = _registrar(client, admin_headers)

    assert resp.status_code == 201, resp.text
    assert (charts_dir / "core-lab-1.1.0.tgz").read_bytes() == CHART


def test_template_register_in_place_different_409(
    client: TestClient, admin_headers: dict[str, str], charts_dir: Path, db_session: Session
) -> None:
    (charts_dir / "core-lab-1.1.0.tgz").write_bytes(b"ajeno")

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (409, "TEMPLATE_VERSION_EXISTS")
    assert (charts_dir / "core-lab-1.1.0.tgz").read_bytes() == b"ajeno"
    assert db_session.scalars(select(Template).where(Template.name == "core-lab")).all() == []


def _commit_con_carrera() -> IntegrityError:
    """IntegrityError como la que daría UNIQUE(name, version) si otro registro gana la carrera."""

    return IntegrityError(
        "INSERT INTO templates ...", {}, Exception("UNIQUE constraint failed: templates.name")
    )


def test_template_integrity_race_removes_new_file(
    db_session: Session,
    fake_helm: FakeHelmClient,
    settings: Settings,
    admin_user: User,
    charts_dir: Path,
) -> None:
    """IntegrityError en el commit: se borra el tgz que ESTA llamada acaba de escribir."""

    svc = TemplateService(db_session, fake_helm, settings)  # type: ignore[arg-type]

    with patch.object(db_session, "commit", side_effect=_commit_con_carrera()):
        with pytest.raises(ApiError) as exc:
            svc.register(admin_user, "core-lab", None, None, CHART)

    assert (exc.value.status_code, exc.value.code) == (409, "TEMPLATE_VERSION_EXISTS")
    assert _archivos(charts_dir) == set()
    assert db_session.scalars(select(Template).where(Template.name == "core-lab")).all() == []
    assert all(not Path(p).exists() for p in fake_helm.charts_seen)  # temporal borrado


def test_template_integrity_race_keeps_in_place_file(
    db_session: Session,
    fake_helm: FakeHelmClient,
    settings: Settings,
    admin_user: User,
    charts_dir: Path,
) -> None:
    """IntegrityError en el commit con reutilización in situ: el tgz previo NO se borra."""

    previo = charts_dir / "core-lab-1.1.0.tgz"
    previo.write_bytes(CHART)
    svc = TemplateService(db_session, fake_helm, settings)  # type: ignore[arg-type]

    with patch.object(db_session, "commit", side_effect=_commit_con_carrera()):
        with pytest.raises(ApiError) as exc:
            svc.register(admin_user, "core-lab", None, None, CHART)

    assert (exc.value.status_code, exc.value.code) == (409, "TEMPLATE_VERSION_EXISTS")
    assert previo.read_bytes() == CHART
    assert db_session.scalars(select(Template).where(Template.name == "core-lab")).all() == []


def test_template_example_values_missing_500(
    client: TestClient,
    admin_headers: dict[str, str],
    charts_dir: Path,
    fake_helm: FakeHelmClient,
) -> None:
    (charts_dir / DEDICATED).unlink()

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (500, "EXAMPLE_VALUES_MISSING")
    assert fake_helm.charts_seen == [] and _archivos(charts_dir) == set()


def test_template_show_chart_fails_400(
    client: TestClient,
    admin_headers: dict[str, str],
    db_session: Session,
    charts_dir: Path,
    fake_helm: FakeHelmClient,
) -> None:
    def _falla(chart_path: str) -> dict[str, str | None]:
        fake_helm.charts_seen.append(chart_path)
        raise HelmError("helm show chart falló", returncode=1, stderr="Chart.yaml ilegible")

    fake_helm.show_chart = _falla  # type: ignore[method-assign]

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (400, "CHART_LINT_FAILED")
    assert "metadatos" in resp.json()["detail"]
    _sin_residuos(db_session, charts_dir, fake_helm)


@pytest.mark.parametrize("version", [None, "../1.0.0", "1.0/0"])
def test_template_invalid_version_400(
    client: TestClient,
    admin_headers: dict[str, str],
    db_session: Session,
    charts_dir: Path,
    fake_helm: FakeHelmClient,
    version: str | None,
) -> None:
    """La versión forma parte del nombre del archivo: no puede escapar de CHARTS_DIR."""

    fake_helm.show_chart_result = {"name": "core-lab", "version": version, "contract": "1.1"}

    resp = _registrar(client, admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (400, "CHART_LINT_FAILED")
    _sin_residuos(db_session, charts_dir, fake_helm)


# ------------------------------------------------------------- A2-5 solo admin


def test_template_register_requires_admin_403(
    client: TestClient,
    auth_headers: dict[str, str],
    seeded: Seeded,
    fake_helm: FakeHelmClient,
    charts_dir: Path,
) -> None:
    r_post = _registrar(client, auth_headers)
    r_del = client.delete(f"/templates/{seeded.template.id}", headers=auth_headers)

    assert (r_post.status_code, r_post.json()["code"]) == (403, "NOT_ADMIN")
    assert (r_del.status_code, r_del.json()["code"]) == (403, "NOT_ADMIN")
    assert fake_helm.charts_seen == [] and _archivos(charts_dir) == set()


def test_templates_require_auth(client: TestClient) -> None:
    assert client.get("/templates").status_code == 401


# ----------------------------------------------------- A3-4 listado y desactivación


def test_templates_list_active_only(
    client: TestClient,
    auth_headers: dict[str, str],
    seeded: Seeded,
    db_session: Session,
) -> None:
    db_session.add(Template(name="vieja", version="0.9.0", chart_path="x.tgz", is_active=False))
    db_session.commit()

    resp = client.get("/templates", headers=auth_headers)  # cualquier usuario autenticado

    assert resp.status_code == 200
    assert [t["name"] for t in resp.json()] == ["open5gs-core-full"]


def test_template_deactivate_blocks_deploy(
    client: TestClient,
    auth_headers: dict[str, str],
    admin_headers: dict[str, str],
    charts_dir: Path,
) -> None:
    alta = _registrar(client, admin_headers)
    tid = alta.json()["id"]

    resp = client.delete(f"/templates/{tid}", headers=admin_headers)

    assert resp.status_code == 204
    listadas = client.get("/templates", headers=auth_headers).json()
    assert tid not in [t["id"] for t in listadas]
    post = client.post("/testbeds", json=build_payload(template_id=tid), headers=auth_headers)
    assert (post.status_code, post.json()["code"]) == (404, "TEMPLATE_NOT_FOUND")
    assert (charts_dir / "core-lab-1.1.0.tgz").is_file()  # el tgz permanece
    # idempotente
    assert client.delete(f"/templates/{tid}", headers=admin_headers).status_code == 204


def test_template_deactivate_404(client: TestClient, admin_headers: dict[str, str]) -> None:
    resp = client.delete("/templates/999", headers=admin_headers)

    assert (resp.status_code, resp.json()["code"]) == (404, "TEMPLATE_NOT_FOUND")


def test_registered_template_is_deployable(
    client: TestClient,
    admin_headers: dict[str, str],
    fake_helm: FakeHelmClient,
    charts_dir: Path,
) -> None:
    """Una plantilla registrada por API se despliega con su chart_path en CHARTS_DIR."""

    tid = _registrar(client, admin_headers).json()["id"]
    h = login_headers(client, SEED_EMAIL)

    resp = client.post("/testbeds", json=build_payload(template_id=tid), headers=h)

    assert resp.status_code == 202
    assert fake_helm.last_chart == str(charts_dir / "core-lab-1.1.0.tgz")
    assert client.get(f"/testbeds/{resp.json()['id']}", headers=h).json()["state"] == "ACTIVE"
