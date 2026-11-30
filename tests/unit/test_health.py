"""F5 — ``health`` calculado en vivo en el detalle (A5-3) y ``external_ip`` (A4-5)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Testbed
from app.schemas.testbed import PodStatus
from app.services.testbeds import TestbedService, health_from_pods
from tests.conftest import (
    SEED_EMAIL,
    FakeK8sClient,
    Seeded,
    build_payload,
    default_pods,
    insert_testbed,
    login_headers,
)


def _cnf(name: str, ready: bool = True) -> PodStatus:
    return PodStatus(name=name, cnf=name, kind="cnf", phase="Running", ready=ready)


def _job(name: str) -> PodStatus:
    return PodStatus(name=name, cnf=name, kind="job", phase="Succeeded", ready=False)


def _activo(db: Session, seeded: Seeded, k8s: FakeK8sClient, pods: list[PodStatus]) -> Testbed:
    tb = insert_testbed(db, seeded.user.id, seeded.template.id, "ACTIVE", ip="10.0.2.15")
    k8s.namespaces[tb.namespace] = {}
    k8s.pods_by_ns[tb.namespace] = pods
    return tb


@pytest.mark.parametrize(
    ("caso", "esperado", "unhealthy"),
    [
        ("healthy", "HEALTHY", []),
        ("degraded", "DEGRADED", ["core-smf-abc", "core-upf-abc"]),
        ("unknown", "UNKNOWN", []),
    ],
)
def test_health_healthy_degraded_unknown(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, caso: str, esperado: str, unhealthy: list[str],
) -> None:
    pods = default_pods()
    if caso == "degraded":
        pods = [
            p.model_copy(update={"ready": False}) if p.cnf in ("upf", "smf") else p
            for p in pods
        ]
    tb = _activo(db_session, seeded, fake_k8s, pods)
    if caso == "unknown":  # namespace borrado por fuera del motor (deriva externa, L8)
        fake_k8s.namespaces.pop(tb.namespace)
        fake_k8s.pods_by_ns.pop(tb.namespace)

    body = client.get(f"/testbeds/{tb.id}", headers=auth_headers).json()

    assert (body["state"], body["health"]) == ("ACTIVE", esperado)
    assert body["unhealthy_pods"] == unhealthy
    if caso == "unknown":
        assert body["pods"] == [] and body["services"] == []


@pytest.mark.parametrize("estado", ["PENDING", "CREATING", "ERROR", "DELETING", "TERMINATED"])
def test_health_null_when_not_active(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, estado: str,
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, estado)

    body = client.get(f"/testbeds/{tb.id}", headers=auth_headers).json()

    assert body["health"] is None and body["unhealthy_pods"] == []
    assert fake_k8s.call_log == []  # sin consulta en vivo


def test_health_ignores_succeeded_job_pods(
    db_session: Session, seeded: Seeded, fake_k8s: FakeK8sClient, settings: Settings
) -> None:
    pods = [_cnf(f"core-cnf{i}-x") for i in range(12)] + [_job("core-subs"), _job("core-ready")]
    tb = _activo(db_session, seeded, fake_k8s, pods)
    svc = TestbedService(db_session, fake_k8s, settings)  # type: ignore[arg-type]

    assert svc.compute_health(tb) == ("HEALTHY", [])


def test_health_unknown_when_cluster_unreachable(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient,
) -> None:
    tb = _activo(db_session, seeded, fake_k8s, default_pods())
    fake_k8s.unreachable = True

    resp = client.get(f"/testbeds/{tb.id}", headers=auth_headers)

    assert resp.status_code == 200  # nunca un 500 por un túnel caído
    body = resp.json()
    assert (body["health"], body["unhealthy_pods"], body["pods"]) == ("UNKNOWN", [], [])


def test_compute_health_signature(
    db_session: Session, seeded: Seeded, fake_k8s: FakeK8sClient, settings: Settings
) -> None:
    svc = TestbedService(db_session, fake_k8s, settings)  # type: ignore[arg-type]
    tb = _activo(db_session, seeded, fake_k8s, [_cnf("core-amf-x", ready=False)])
    assert svc.compute_health(tb) == ("DEGRADED", ["core-amf-x"])

    tb.state = "CREATING"
    assert svc.compute_health(tb) == (None, [])


def test_health_from_pods_without_cnf_is_degraded() -> None:
    assert health_from_pods([_job("core-subs")]) == ("DEGRADED", [])
    assert health_from_pods([]) == ("DEGRADED", [])


def test_detail_external_ip_hostport(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    tb_id = client.post("/testbeds", json=build_payload(), headers=auth_headers).json()["id"]

    body = client.get(f"/testbeds/{tb_id}", headers=auth_headers).json()

    assert body["external_ip"] == "10.0.2.15"  # NODE_IP en hostport
    assert body["health"] == "HEALTHY"


def test_detail_external_ip_dedicated(
    dedicated_client: TestClient, seeded: Seeded
) -> None:
    headers = login_headers(dedicated_client, SEED_EMAIL)
    tb_id = dedicated_client.post("/testbeds", json=build_payload(), headers=headers).json()["id"]

    body = dedicated_client.get(f"/testbeds/{tb_id}", headers=headers).json()

    assert body["external_ip"] == "192.168.10.60"


def test_detail_external_ip_null(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "ERROR")

    assert client.get(f"/testbeds/{tb.id}", headers=auth_headers).json()["external_ip"] is None
