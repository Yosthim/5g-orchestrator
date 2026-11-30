"""API de testbeds: creación, consulta, eliminación, connection-info y multiusuario (F2)."""

import json
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.security import create_access_token
from app.db.models import Testbed, TestbedEvent, User
from app.schemas.testbed import PodStatus, ServiceInfo, ServicePort
from tests.conftest import (
    ADMIN_EMAIL,
    OTHER_EMAIL,
    SEED_EMAIL,
    FakeHelmClient,
    FakeK8sClient,
    RecordingOrchestration,
    Seeded,
    build_payload,
    login_headers,
)

K = "465B5CE8B199B49FAA5F0A2EE238A6BC"
OPC = "E8ED289DEBA952E4283B54E88E6183CA"
HEX32 = re.compile(r"^[0-9A-F]{32}$")


def _insertar(
    db: Session, seeded: Seeded, state: str, name: str = "uno", ip: str | None = None,
    user_id: int | None = None,
):
    uid = seeded.user.id if user_id is None else user_id
    tb = Testbed(
        id=f"id-{uid}-{name}", user_id=uid, template_id=seeded.template.id,
        flavor_id="small", name=name, namespace=f"tb-{uid}-{name}", state=state,
        network_config=json.dumps({
            "mcc": "999", "mnc": "70", "tac": 1, "slices": [{"sst": 1, "sd": "000001"}],
            "dnn": "internet", "ue_subnet": "10.45.0.0/16",
            "subscribers": [{"imsi": "999700000000001"}],
        }),
        external_ip=ip,
    )
    db.add(tb)
    db.commit()
    return tb


# ---------------------------------------------------------------- creación


def test_post_testbed_202_pending(
    recording_client: TestClient, rec_auth_headers: dict[str, str], seeded: Seeded
) -> None:
    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 202
    body = resp.json()
    assert body["state"] == "PENDING" and body["name"] == "lab-uno"
    assert re.fullmatch(rf"tb-{seeded.user.id}-[0-9a-f]{{8}}", body["namespace"])
    assert body["links"]["self"] == f"/testbeds/{body['id']}"
    datetime.fromisoformat(body["created_at"])


def test_post_persists_row_before_task(
    recording_client: TestClient, rec_auth_headers: dict[str, str],
    recorder: RecordingOrchestration, session_factory: sessionmaker[Session],
) -> None:
    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert recorder.state_at_deploy == ["PENDING"]
    with session_factory() as s:
        tb = s.get(Testbed, resp.json()["id"])
        assert tb.state == "PENDING"
        assert tb.external_ip == "10.0.2.15"
        assert tb.helm_release == "core"
        assert "k" not in json.dumps(json.loads(tb.network_config)["subscribers"])


def test_post_duplicate_name_409(
    recording_client: TestClient, rec_auth_headers: dict[str, str],
    db_session: Session, seeded: Seeded,
) -> None:
    _insertar(db_session, seeded, "TERMINATED", name="lab-uno", ip="10.0.2.15")

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "NAME_ALREADY_EXISTS"


def test_post_second_active_409(
    recording_client: TestClient, rec_auth_headers: dict[str, str],
    db_session: Session, seeded: Seeded, recorder: RecordingOrchestration,
) -> None:
    _insertar(db_session, seeded, "ACTIVE", name="otro", ip="10.0.2.15")

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "IP_POOL_CONFLICT"
    assert recorder.deploys == []


def test_post_after_terminated_is_allowed(
    recording_client: TestClient, rec_auth_headers: dict[str, str],
    db_session: Session, seeded: Seeded,
) -> None:
    _insertar(db_session, seeded, "TERMINATED", name="viejo", ip="10.0.2.15")

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 202


def test_post_unknown_template_or_flavor_404(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    h = rec_auth_headers
    r1 = recording_client.post("/testbeds", json=build_payload(template_id=99), headers=h)
    r2 = recording_client.post("/testbeds", json=build_payload(flavor_id="xl"), headers=h)

    assert (r1.status_code, r1.json()["code"]) == (404, "TEMPLATE_NOT_FOUND")
    assert (r2.status_code, r2.json()["code"]) == (404, "FLAVOR_NOT_FOUND")


def test_post_requires_auth(recording_client: TestClient) -> None:
    assert recording_client.post("/testbeds", json=build_payload()).status_code == 401


# --------------------------------------------------------------- claves K/OPc


def _body_con_subs(subs: list[dict[str, str]]) -> dict:
    body = build_payload()
    body["network_config"]["subscribers"] = subs
    return body


def test_create_generates_missing_keys(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    subs = [{"imsi": "999700000000001"}, {"imsi": "999700000000002"}]

    resp = recording_client.post("/testbeds", json=_body_con_subs(subs), headers=rec_auth_headers)

    assert resp.status_code == 202
    gen = resp.json()["subscribers"]
    assert [g["imsi"] for g in gen] == ["999700000000001", "999700000000002"]
    for g in gen:
        assert g["generated"] is True
        assert HEX32.match(g["k"]) and HEX32.match(g["opc"])
    claves = {g["k"] for g in gen} | {g["opc"] for g in gen}
    assert len(claves) == 4  # todas distintas


def test_create_does_not_echo_user_keys(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    subs = [{"imsi": "999700000000001", "k": K, "opc": OPC}, {"imsi": "999700000000002"}]

    resp = recording_client.post("/testbeds", json=_body_con_subs(subs), headers=rec_auth_headers)

    gen = resp.json()["subscribers"]
    assert [g["imsi"] for g in gen] == ["999700000000002"]
    assert K not in resp.text and OPC not in resp.text


def test_generated_keys_not_persisted(
    client: TestClient, auth_headers: dict[str, str], session_factory: sessionmaker[Session]
) -> None:
    subs = [{"imsi": "999700000000001", "k": K, "opc": OPC}, {"imsi": "999700000000002"}]
    resp = client.post("/testbeds", json=_body_con_subs(subs), headers=auth_headers)
    tb_id = resp.json()["id"]
    generadas = [(g["k"], g["opc"]) for g in resp.json()["subscribers"]]

    detalle = client.get(f"/testbeds/{tb_id}", headers=auth_headers)
    conn = client.get(f"/testbeds/{tb_id}/connection-info", headers=auth_headers)
    with session_factory() as s:
        fila = s.get(Testbed, tb_id).network_config

    assert detalle.json()["state"] == "ACTIVE" and conn.status_code == 200
    for texto in (fila, detalle.text, conn.text):
        for secreto in (K, OPC, *[x for par in generadas for x in par]):
            assert secreto not in texto
    assert "imsi" in fila


def test_deploy_receives_full_subscribers(
    client: TestClient, auth_headers: dict[str, str], fake_helm: FakeHelmClient
) -> None:
    subs = [{"imsi": "999700000000001", "k": K, "opc": OPC}, {"imsi": "999700000000002"}]

    resp = client.post("/testbeds", json=_body_con_subs(subs), headers=auth_headers)

    enviados = fake_helm.last_values["subscribers"]
    gen = resp.json()["subscribers"][0]
    assert enviados == [
        {"imsi": "999700000000001", "k": K, "opc": OPC},
        {"imsi": "999700000000002", "k": gen["k"], "opc": gen["opc"]},
    ]


def test_deploy_task_receives_full_subscribers_recorded(
    recording_client: TestClient, rec_auth_headers: dict[str, str], recorder: RecordingOrchestration
) -> None:
    subs = [{"imsi": "999700000000001", "k": K, "opc": OPC}, {"imsi": "999700000000002"}]

    recording_client.post("/testbeds", json=_body_con_subs(subs), headers=rec_auth_headers)

    (_, recibidos), = recorder.deploys
    assert all(s.k and s.opc for s in recibidos)
    assert (recibidos[0].k, recibidos[0].opc) == (K, OPC)


# ---------------------------------------------------------------- flujo e2e fake


def test_full_flow_active_then_deleted(
    client: TestClient, auth_headers: dict[str, str], fake_k8s: FakeK8sClient
) -> None:
    created = client.post("/testbeds", json=build_payload(), headers=auth_headers).json()
    tb_id = created["id"]
    assert client.get(f"/testbeds/{tb_id}", headers=auth_headers).json()["state"] == "ACTIVE"
    assert created["namespace"] in fake_k8s.namespaces

    resp = client.delete(f"/testbeds/{tb_id}", headers=auth_headers)

    assert resp.status_code == 202 and resp.json() == {"id": tb_id, "state": "DELETING"}
    final = client.get(f"/testbeds/{tb_id}", headers=auth_headers).json()
    assert final["state"] == "TERMINATED"
    assert created["namespace"] not in fake_k8s.namespaces


def test_failed_deploy_ends_in_error_with_reason(
    client: TestClient, auth_headers: dict[str, str], fake_helm: FakeHelmClient
) -> None:
    fake_helm.install_result = "error"

    tb_id = client.post("/testbeds", json=build_payload(), headers=auth_headers).json()["id"]

    d = client.get(f"/testbeds/{tb_id}", headers=auth_headers).json()
    assert d["state"] == "ERROR" and d["state_reason"]


# ------------------------------------------------------------------ consulta


def test_get_detail_active_pods_services(
    client: TestClient, auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded, fake_k8s: FakeK8sClient,
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE")
    fake_k8s.pods_by_ns[tb.namespace] = [
        PodStatus(name="core-amf-1", cnf="amf", kind="cnf", phase="Running", ready=True,
                  pod_ip="10.42.0.15", restart_count=1),
        PodStatus(name="core-subscribers-x", cnf="subscribers", kind="job", phase="Succeeded",
                  ready=False, pod_ip=None, restart_count=0),
    ]
    fake_k8s.services_by_ns[tb.namespace] = [
        ServiceInfo(cnf="amf", cluster_ip="10.43.12.4", ports=[
            ServicePort(name="ngap", port=38412, protocol="SCTP", node_port=30412)]),
        ServiceInfo(cnf="upf", cluster_ip="None", ports=[
            ServicePort(name="pfcp", port=8805, protocol="UDP")]),
    ]

    body = client.get(f"/testbeds/{tb.id}", headers=auth_headers).json()

    amf, job = body["pods"]
    assert (amf["cnf"], amf["pod_ip"], amf["ready"], amf["restart_count"], amf["kind"]) == (
        "amf", "10.42.0.15", True, 1, "cnf")
    assert (job["kind"], job["phase"]) == ("job", "Succeeded")
    assert body["services"][0]["ports"][0]["node_port"] == 30412
    assert body["services"][1]["cluster_ip"] == "None"


@pytest.mark.parametrize("state", ["PENDING", "CREATING", "ERROR", "DELETING", "TERMINATED"])
def test_get_detail_non_active_no_live_query(
    client: TestClient, auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded, call_log: list[str], state: str,
) -> None:
    tb = _insertar(db_session, seeded, state)

    body = client.get(f"/testbeds/{tb.id}", headers=auth_headers).json()

    assert body["state"] == state and body["pods"] == [] and body["services"] == []
    assert call_log == []


def test_get_detail_ns_missing_empty_lists(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE")  # el Fake no conoce el namespace

    resp = client.get(f"/testbeds/{tb.id}", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["pods"] == [] and resp.json()["services"] == []


def test_get_detail_echo_without_secrets(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE")

    cfg = client.get(f"/testbeds/{tb.id}", headers=auth_headers).json()["network_config"]

    assert cfg["subscribers"] == [{"imsi": "999700000000001"}]


def test_get_unknown_testbed_404(client: TestClient, auth_headers: dict[str, str]) -> None:
    resp = client.get("/testbeds/no-existe", headers=auth_headers)

    assert resp.status_code == 404 and resp.json()["code"] == "TESTBED_NOT_FOUND"


def test_list_testbeds(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    _insertar(db_session, seeded, "TERMINATED", name="viejo")
    _insertar(db_session, seeded, "ACTIVE", name="nuevo", ip="10.0.2.15")

    body = client.get("/testbeds", headers=auth_headers).json()

    assert {t["name"] for t in body} == {"viejo", "nuevo"}
    assert set(body[0]) == {"id", "name", "state", "flavor_id", "created_at"}


# ------------------------------------------------------------------ eliminación


def test_delete_202_deleting_and_task_enqueued(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded, recorder: RecordingOrchestration,
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE")

    resp = recording_client.delete(f"/testbeds/{tb.id}", headers=rec_auth_headers)

    assert resp.status_code == 202 and resp.json()["state"] == "DELETING"
    assert recorder.deletes == [tb.id]
    db_session.refresh(tb)
    assert tb.state == "DELETING"


@pytest.mark.parametrize("state", ["CREATING", "PENDING", "DELETING", "TERMINATED"])
def test_delete_invalid_state_409(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded, recorder: RecordingOrchestration, state: str,
) -> None:
    tb = _insertar(db_session, seeded, state)

    resp = recording_client.delete(f"/testbeds/{tb.id}", headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "INVALID_STATE_TRANSITION"
    assert recorder.deletes == []


def test_delete_from_error_ok(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    tb = _insertar(db_session, seeded, "ERROR")

    resp = client.delete(f"/testbeds/{tb.id}", headers=auth_headers)

    assert resp.status_code == 202
    db_session.refresh(tb)
    assert tb.state == "TERMINATED"


# --------------------------------------------------------------- connection-info


def test_conninfo_hostport_values(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")

    body = client.get(f"/testbeds/{tb.id}/connection-info", headers=auth_headers).json()

    assert body["amf_ngap"] == {"host": "10.0.2.15", "port": 30412, "protocol": "SCTP"}
    assert body["upf_gtpu"] == {"host": "10.0.2.15", "port": 2152, "protocol": "UDP"}
    assert body["plmn"] == {"mcc": "999", "mnc": "70"}
    assert (body["tac"], body["dnn"]) == (1, "internet")
    assert body["slices"] == [{"sst": 1, "sd": "000001"}]


@pytest.mark.parametrize("state", ["PENDING", "CREATING", "ERROR", "DELETING", "TERMINATED"])
def test_conninfo_not_active_409(
    client: TestClient, auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded, state: str,
) -> None:
    tb = _insertar(db_session, seeded, state)

    resp = client.get(f"/testbeds/{tb.id}/connection-info", headers=auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "TESTBED_NOT_ACTIVE"


def test_conninfo_only_imsis(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")

    body = client.get(f"/testbeds/{tb.id}/connection-info", headers=auth_headers).json()

    assert body["subscribers"] == [{"imsi": "999700000000001"}]


# ================================================================ F2 — multiusuario
# ------------------------------------------------------------- ownership (A2-2)


def test_get_foreign_testbed_403(
    client: TestClient, db_session: Session, seeded: Seeded, other_user: User
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")
    h2 = login_headers(client, OTHER_EMAIL)

    resp = client.get(f"/testbeds/{tb.id}", headers=h2)

    assert resp.status_code == 403 and resp.json()["code"] == "NOT_OWNER"


def test_delete_foreign_testbed_403(
    recording_client: TestClient, db_session: Session, seeded: Seeded, other_user: User,
    recorder: RecordingOrchestration,
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")
    h2 = login_headers(recording_client, OTHER_EMAIL)

    resp = recording_client.delete(f"/testbeds/{tb.id}", headers=h2)

    assert resp.status_code == 403 and resp.json()["code"] == "NOT_OWNER"
    assert recorder.deletes == []
    db_session.refresh(tb)
    assert tb.state == "ACTIVE"


def test_conninfo_foreign_testbed_403(
    client: TestClient, db_session: Session, seeded: Seeded, other_user: User
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")
    h2 = login_headers(client, OTHER_EMAIL)

    resp = client.get(f"/testbeds/{tb.id}/connection-info", headers=h2)

    assert resp.status_code == 403 and resp.json()["code"] == "NOT_OWNER"


def test_foreign_unknown_testbed_still_404(
    client: TestClient, seeded: Seeded, other_user: User
) -> None:
    resp = client.get("/testbeds/no-existe", headers=login_headers(client, OTHER_EMAIL))

    assert resp.status_code == 404 and resp.json()["code"] == "TESTBED_NOT_FOUND"


def test_admin_can_access_any(
    recording_client: TestClient, db_session: Session, seeded: Seeded, admin_user: User,
    recorder: RecordingOrchestration,
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")
    ha = login_headers(recording_client, ADMIN_EMAIL)

    detalle = recording_client.get(f"/testbeds/{tb.id}", headers=ha)
    conn = recording_client.get(f"/testbeds/{tb.id}/connection-info", headers=ha)
    borrado = recording_client.delete(f"/testbeds/{tb.id}", headers=ha)

    assert (detalle.status_code, conn.status_code, borrado.status_code) == (200, 200, 202)
    assert recorder.deletes == [tb.id]


def test_role_read_from_db_not_token(
    client: TestClient, db_session: Session, seeded: Seeded, other_user: User,
    settings: Settings,
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="10.0.2.15")
    # Token bien firmado con claim role=admin para una fila que es student.
    forjado = create_access_token(other_user.id, "admin", settings)
    h = {"Authorization": f"Bearer {forjado}"}

    resp = client.get(f"/testbeds/{tb.id}", headers=h)
    listado = client.get("/testbeds", params={"all": "true"}, headers=h)

    assert resp.status_code == 403 and resp.json()["code"] == "NOT_OWNER"
    assert listado.status_code == 200 and listado.json() == []


def test_namespace_includes_user_id(
    recording_client: TestClient, seeded: Seeded, other_user: User
) -> None:
    h2 = login_headers(recording_client, OTHER_EMAIL)

    resp = recording_client.post("/testbeds", json=build_payload(), headers=h2)

    assert resp.status_code == 202
    assert re.fullmatch(rf"tb-{other_user.id}-[0-9a-f]{{8}}", resp.json()["namespace"])
    assert other_user.id != seeded.user.id


# ------------------------------------------------------------- cuota (A2-3)
# Filas de apoyo con external_ip distintas de NODE_IP (o NULL): el índice único parcial
# impide dos no terminales con la IP del nodo (spec F2 §5 #2).


def test_user_quota_exceeded_409(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded, recorder: RecordingOrchestration,
) -> None:
    _insertar(db_session, seeded, "ACTIVE", name="a", ip="192.0.2.10")
    _insertar(db_session, seeded, "ERROR", name="b", ip="192.0.2.11")

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "USER_QUOTA_EXCEEDED"
    assert recorder.deploys == []


def test_quota_checked_before_ip_conflict(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded,
) -> None:
    _insertar(db_session, seeded, "ACTIVE", name="a", ip="10.0.2.15")  # ocupa la IP del nodo
    _insertar(db_session, seeded, "CREATING", name="b", ip=None)

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "USER_QUOTA_EXCEEDED"


def test_terminated_not_counted_in_quota(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded,
) -> None:
    _insertar(db_session, seeded, "TERMINATED", name="a", ip="10.0.2.15")
    _insertar(db_session, seeded, "TERMINATED", name="b", ip="10.0.2.15")

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 202


def test_quota_is_per_user(
    recording_client: TestClient, db_session: Session, seeded: Seeded, other_user: User
) -> None:
    _insertar(db_session, seeded, "ACTIVE", name="a", ip="192.0.2.10")
    _insertar(db_session, seeded, "ACTIVE", name="b", ip="192.0.2.11")
    h2 = login_headers(recording_client, OTHER_EMAIL)

    resp = recording_client.post("/testbeds", json=build_payload(), headers=h2)

    assert resp.status_code == 202


# ------------------------------------------------------------- listado (A2-4)


def test_list_own_only(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, seeded: Seeded,
    other_user: User,
) -> None:
    _insertar(db_session, seeded, "ACTIVE", name="mio", ip="192.0.2.10")
    _insertar(db_session, seeded, "ACTIVE", name="ajeno", ip="192.0.2.11", user_id=other_user.id)
    h2 = login_headers(client, OTHER_EMAIL)

    propios1 = client.get("/testbeds", headers=auth_headers).json()
    propios2 = client.get("/testbeds", headers=h2).json()
    con_all = client.get("/testbeds", params={"all": "true"}, headers=auth_headers).json()

    assert [t["name"] for t in propios1] == ["mio"]
    assert [t["name"] for t in propios2] == ["ajeno"]
    assert [t["name"] for t in con_all] == ["mio"]  # ?all ignorado para student


def test_list_all_admin(
    client: TestClient, db_session: Session, seeded: Seeded, other_user: User,
    admin_user: User,
) -> None:
    _insertar(db_session, seeded, "ACTIVE", name="uno", ip="192.0.2.10")
    _insertar(db_session, seeded, "ACTIVE", name="dos", ip="192.0.2.11", user_id=other_user.id)
    _insertar(db_session, seeded, "TERMINATED", name="tres", user_id=admin_user.id)
    ha = login_headers(client, ADMIN_EMAIL)

    todos = client.get("/testbeds", params={"all": "true"}, headers=ha).json()
    propios = client.get("/testbeds", headers=ha).json()

    assert {t["name"] for t in todos} == {"uno", "dos", "tres"}
    assert [t["name"] for t in propios] == ["tres"]


# ================================================================ F4 — dedicated-ip


@pytest.fixture
def ded_headers(dedicated_client: TestClient, seeded: Seeded) -> dict[str, str]:
    return login_headers(dedicated_client, SEED_EMAIL)


def test_post_dedicated_assigns_pool_ip_and_deploys(
    dedicated_client: TestClient, ded_headers: dict[str, str], db_session: Session,
    fake_helm: FakeHelmClient,
) -> None:
    resp = dedicated_client.post("/testbeds", json=build_payload(), headers=ded_headers)

    assert resp.status_code == 202
    tb = db_session.get(Testbed, resp.json()["id"])
    assert (tb.external_ip, tb.state) == ("192.168.10.60", "ACTIVE")
    assert fake_helm.last_values["global"]["exposure"] == {
        "mode": "dedicated-ip", "address": "192.168.10.60",
    }


def test_two_users_two_testbeds_concurrent_rows(
    dedicated_client: TestClient, ded_headers: dict[str, str], db_session: Session,
    other_user: User,
) -> None:
    otros = login_headers(dedicated_client, OTHER_EMAIL)

    r1 = dedicated_client.post("/testbeds", json=build_payload(), headers=ded_headers)
    r2 = dedicated_client.post("/testbeds", json=build_payload(), headers=otros)

    assert (r1.status_code, r2.status_code) == (202, 202)
    db_session.expire_all()
    filas = [db_session.get(Testbed, r.json()["id"]) for r in (r1, r2)]
    assert [f.external_ip for f in filas] == ["192.168.10.60", "192.168.10.61"]
    assert all(f.state == "ACTIVE" for f in filas)


def test_ipallocator_exhausted_409_via_api(
    dedicated_client: TestClient, ded_headers: dict[str, str], db_session: Session,
    seeded: Seeded, other_user: User, fake_k8s: FakeK8sClient,
) -> None:
    for i, ip in enumerate(["192.168.10.60", "192.168.10.61", "192.168.10.62"]):
        _insertar(db_session, seeded, "ACTIVE", name=f"o{i}", ip=ip, user_id=other_user.id)
    antes = db_session.query(Testbed).count()

    resp = dedicated_client.post("/testbeds", json=build_payload(), headers=ded_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "IP_POOL_EXHAUSTED"
    assert db_session.query(Testbed).count() == antes
    # F5: la admisión lee el allocatable; nada más se toca en el clúster.
    assert fake_k8s.call_log == ["get_cluster_allocatable"]


def test_terminated_ip_is_reused_via_api(
    dedicated_client: TestClient, ded_headers: dict[str, str], db_session: Session,
    seeded: Seeded, other_user: User,
) -> None:
    _insertar(db_session, seeded, "TERMINATED", name="viejo", ip="192.168.10.60",
              user_id=other_user.id)

    resp = dedicated_client.post("/testbeds", json=build_payload(), headers=ded_headers)

    assert db_session.get(Testbed, resp.json()["id"]).external_ip == "192.168.10.60"


def test_post_pool_race_409(
    dedicated_client: TestClient, ded_headers: dict[str, str], db_session: Session,
    seeded: Seeded, other_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Otro POST ganó la IP entre allocate() y el INSERT: el índice UNIQUE la defiende."""

    _insertar(db_session, seeded, "CREATING", name="ganador", ip="192.168.10.60",
              user_id=other_user.id)
    monkeypatch.setattr(
        "app.orchestration.endpoints.IPAllocator.allocate", lambda self, db: "192.168.10.60"
    )

    resp = dedicated_client.post("/testbeds", json=build_payload(), headers=ded_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "IP_POOL_CONFLICT"
    assert db_session.query(Testbed).filter_by(user_id=seeded.user.id).count() == 0


def test_conninfo_dedicated_ip(
    dedicated_client: TestClient, ded_headers: dict[str, str], db_session: Session,
    seeded: Seeded,
) -> None:
    tb = _insertar(db_session, seeded, "ACTIVE", ip="192.168.10.61")

    body = dedicated_client.get(f"/testbeds/{tb.id}/connection-info", headers=ded_headers).json()

    assert body["amf_ngap"] == {"host": "192.168.10.61", "port": 38412, "protocol": "SCTP"}
    assert body["upf_gtpu"] == {"host": "192.168.10.61", "port": 2152, "protocol": "UDP"}


def test_dedicated_allowed_cidr_reaches_np4(
    dedicated_client: TestClient, ded_headers: dict[str, str], fake_k8s: FakeK8sClient,
) -> None:
    body = build_payload()
    body["network_config"]["allowed_ran_cidr"] = "10.99.0.16/28"

    resp = dedicated_client.post("/testbeds", json=body, headers=ded_headers)

    (pols,) = fake_k8s.netpols.values()
    np4 = next(p for p in pols if p.metadata.name == "allow-external-ran")
    assert resp.status_code == 202
    assert np4.spec.ingress[0]._from[0].ip_block.cidr == "10.99.0.16/28"


# ================================================================ F5


def test_creation_writes_event(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
) -> None:
    """A5-5: crear un testbed deja el evento inicial (from nulo → PENDING)."""

    tb_id = recording_client.post(
        "/testbeds", json=build_payload(), headers=rec_auth_headers
    ).json()["id"]

    eventos = list(db_session.scalars(select(TestbedEvent).where(TestbedEvent.testbed_id == tb_id)))
    assert [(e.from_state, e.to_state, e.detail) for e in eventos] == [(None, "PENDING", None)]


def test_rejected_post_writes_no_event(
    recording_client: TestClient, rec_auth_headers: dict[str, str], db_session: Session,
    seeded: Seeded,
) -> None:
    _insertar(db_session, seeded, "ERROR", name="lab-uno")

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409
    assert db_session.scalars(select(TestbedEvent)).all() == []
