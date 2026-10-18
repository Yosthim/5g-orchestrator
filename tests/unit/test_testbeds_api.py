"""API de testbeds: creación, consulta, eliminación y connection-info."""

import json
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Testbed
from app.schemas.testbed import PodStatus, ServiceInfo, ServicePort
from tests.conftest import (
    FakeHelmClient,
    FakeK8sClient,
    RecordingOrchestration,
    Seeded,
    build_payload,
)

K = "465B5CE8B199B49FAA5F0A2EE238A6BC"
OPC = "E8ED289DEBA952E4283B54E88E6183CA"
HEX32 = re.compile(r"^[0-9A-F]{32}$")


def _insertar(db: Session, seeded: Seeded, state: str, name: str = "uno", ip: str | None = None):
    tb = Testbed(
        id=f"id-{name}", user_id=seeded.user.id, template_id=seeded.template.id,
        flavor_id="small", name=name, namespace=f"tb-1-{name}", state=state,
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
