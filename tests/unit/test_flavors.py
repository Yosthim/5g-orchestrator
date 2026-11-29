"""Flavors (F3: A3-5). En F3 el flavor se valida y persiste; su efecto (quota) llega en F4."""

from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models import Flavor, Testbed
from app.orchestration import service as orch_service
from tests.conftest import FakeHelmClient, Seeded, build_payload


def _flavors_extra(db: Session) -> None:
    db.add_all([
        Flavor(id="medium", cpu="4", memory="8Gi", max_pods=20),
        Flavor(id="retirado", cpu="1", memory="1Gi", max_pods=5, is_active=False),
    ])
    db.commit()


def test_flavors_listed(
    client: TestClient, auth_headers: dict[str, str], seeded: Seeded, db_session: Session
) -> None:
    _flavors_extra(db_session)

    resp = client.get("/flavors", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json() == [
        {"id": "medium", "cpu": "4", "memory": "8Gi", "max_pods": 20},
        {"id": "small", "cpu": "2", "memory": "4Gi", "max_pods": 15},
    ]


def test_flavors_require_auth(client: TestClient) -> None:
    assert client.get("/flavors").status_code == 401


def test_inactive_flavor_blocks_deploy(
    client: TestClient, auth_headers: dict[str, str], seeded: Seeded, db_session: Session
) -> None:
    _flavors_extra(db_session)

    resp = client.post("/testbeds", json=build_payload(flavor_id="retirado"), headers=auth_headers)

    assert (resp.status_code, resp.json()["code"]) == (404, "FLAVOR_NOT_FOUND")


def test_deploy_uses_selected_flavor(
    client: TestClient,
    auth_headers: dict[str, str],
    seeded: Seeded,
    db_session: Session,
    fake_helm: FakeHelmClient,
) -> None:
    _flavors_extra(db_session)
    recibidos: list[str] = []
    original = orch_service.build_values

    def _espia(template: Any, flavor: Flavor, *args: Any, **kwargs: Any) -> dict[str, Any]:
        recibidos.append(flavor.id)
        return original(template, flavor, *args, **kwargs)

    with patch.object(orch_service, "build_values", _espia):
        resp = client.post(
            "/testbeds", json=build_payload(flavor_id="medium"), headers=auth_headers
        )

    assert resp.status_code == 202
    assert resp.json()["flavor_id"] == "medium"
    db_session.expire_all()
    assert db_session.get(Testbed, resp.json()["id"]).flavor_id == "medium"
    assert recibidos == ["medium"]
    # El contrato no tiene clave de flavor: los values solo llevan global + subscribers.
    assert fake_helm.last_values is not None
    assert set(fake_helm.last_values) == {"global", "subscribers"}
