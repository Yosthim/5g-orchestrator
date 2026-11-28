"""OrchestrationService: flujos deploy/delete con FakeK8sClient y FakeHelmClient."""

import json

import pytest
from sqlalchemy.orm import Session

from app.db.models import Testbed
from app.orchestration.fsm import State
from app.orchestration.service import OrchestrationService
from app.schemas.testbed import Subscriber
from tests.conftest import FakeHelmClient, FakeK8sClient, Seeded

K, OPC = "465B5CE8B199B49FAA5F0A2EE238A6BC", "E8ED289DEBA952E4283B54E88E6183CA"
SUBS = [Subscriber(imsi="999700000000001", k=K, opc=OPC)]
CFG = {
    "mcc": "999", "mnc": "70", "tac": 1,
    "slices": [{"sst": 1, "sd": "000001"}], "dnn": "internet",
    "ue_subnet": "10.45.0.0/16", "subscribers": [{"imsi": "999700000000001"}],
}


@pytest.fixture
def tb(db_session: Session, seeded: Seeded) -> Testbed:
    row = Testbed(
        id="tb-id-1", user_id=seeded.user.id, template_id=seeded.template.id,
        flavor_id="small", name="uno", namespace="tb-1-aaaa", helm_release="core",
        state=State.PENDING.value, network_config=json.dumps(CFG), external_ip="10.0.2.15",
    )
    db_session.add(row)
    db_session.commit()
    return row


def _estado(db: Session) -> Testbed:
    db.expire_all()
    return db.get(Testbed, "tb-id-1")


def test_deploy_happy_path_active(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient, call_log: list[str],
) -> None:
    orchestration.deploy_testbed("tb-id-1", SUBS)

    row = _estado(db_session)
    assert row.state == "ACTIVE" and row.state_reason is None
    assert call_log == ["create_namespace", "helm.install", "get_pods_status"]
    assert fake_k8s.namespaces["tb-1-aaaa"] == {
        "managed-by": "5g-orchestrator", "testbed-id": "tb-id-1", "owner-id": str(tb.user_id),
    }
    assert (fake_helm.last_release, fake_helm.last_namespace) == ("core", "tb-1-aaaa")
    assert fake_helm.last_chart == "charts/open5gs-core-full-1.1.0.tgz"


def test_deploy_order_ns_before_helm(
    orchestration: OrchestrationService, tb: Testbed, call_log: list[str]
) -> None:
    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert call_log.index("create_namespace") < call_log.index("helm.install")


def test_deploy_receives_full_values(
    orchestration: OrchestrationService, tb: Testbed, fake_helm: FakeHelmClient
) -> None:
    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert fake_helm.last_values["subscribers"] == [{"imsi": "999700000000001", "k": K, "opc": OPC}]
    assert fake_helm.last_values["global"]["exposure"] == {
        "mode": "hostport", "address": "10.0.2.15", "ngapNodePort": 30412,
    }


def test_deploy_pods_not_ready_error(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_k8s: FakeK8sClient, call_log: list[str],
) -> None:
    fake_k8s.default_pods[0].ready = False

    orchestration.deploy_testbed("tb-id-1", SUBS)

    row = _estado(db_session)
    assert row.state == "ERROR" and "pods no listos" in row.state_reason
    assert "helm.uninstall" in call_log and "delete_namespace" in call_log
    assert "tb-1-aaaa" not in fake_k8s.namespaces


def test_deploy_accepts_succeeded_job_pods(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, fake_k8s: FakeK8sClient
) -> None:
    jobs = [p for p in fake_k8s.default_pods if p.kind == "job"]
    assert jobs and all(p.phase == "Succeeded" and not p.ready for p in jobs)

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert _estado(db_session).state == "ACTIVE"


def test_deploy_job_failed_goes_error(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_k8s: FakeK8sClient, call_log: list[str],
) -> None:
    next(p for p in fake_k8s.default_pods if p.kind == "job").phase = "Failed"

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert _estado(db_session).state == "ERROR"
    assert "helm.uninstall" in call_log and "delete_namespace" in call_log


def test_deploy_no_cnf_pods_goes_error(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, fake_k8s: FakeK8sClient
) -> None:
    fake_k8s.default_pods = []

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert _estado(db_session).state == "ERROR"


@pytest.mark.parametrize("resultado", ["error", "timeout"])
def test_deploy_helm_error_rollback(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_helm: FakeHelmClient, call_log: list[str], resultado: str,
) -> None:
    fake_helm.install_result = resultado

    orchestration.deploy_testbed("tb-id-1", SUBS)

    row = _estado(db_session)
    assert row.state == "ERROR"
    assert row.state_reason and len(row.state_reason) <= 1000
    assert call_log[-2:] == ["helm.uninstall", "delete_namespace"]


def test_deploy_reason_truncated_to_1000(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, fake_helm: FakeHelmClient
) -> None:
    def _largo(*_a: object, **_k: object) -> None:
        raise RuntimeError("x" * 5000)

    fake_helm.install = _largo  # type: ignore[method-assign]

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert len(_estado(db_session).state_reason) == 1000


def test_deploy_ns_create_fails_error(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_k8s: FakeK8sClient, call_log: list[str],
) -> None:
    fake_k8s.fail_on = {"create_namespace"}

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert _estado(db_session).state == "ERROR"
    assert "helm.install" not in call_log


def test_deploy_secrets_not_in_reason(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, fake_helm: FakeHelmClient
) -> None:
    fake_helm.install_result = "error"

    orchestration.deploy_testbed("tb-id-1", SUBS)

    reason = _estado(db_session).state_reason
    assert K not in reason and OPC not in reason


def test_deploy_skips_when_not_pending(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, call_log: list[str]
) -> None:
    tb.state = "ACTIVE"
    db_session.commit()

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert call_log == []
    assert _estado(db_session).state == "ACTIVE"


def test_rollback_tolerates_missing_ns(
    orchestration: OrchestrationService, fake_k8s: FakeK8sClient, call_log: list[str]
) -> None:
    orchestration._rollback("no-existe", "core")  # no lanza

    assert call_log == ["helm.uninstall", "delete_namespace"]


def test_rollback_continues_when_uninstall_fails(
    orchestration: OrchestrationService, fake_helm: FakeHelmClient, call_log: list[str]
) -> None:
    def _boom(*_a: object) -> None:
        raise RuntimeError("uninstall roto")

    fake_helm.uninstall = _boom  # type: ignore[method-assign]

    orchestration._rollback("ns", "core")

    assert call_log == ["delete_namespace"]


def test_delete_task_order_and_terminated(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, call_log: list[str]
) -> None:
    tb.state = "DELETING"
    db_session.commit()

    orchestration.delete_testbed("tb-id-1")

    row = _estado(db_session)
    assert row.state == "TERMINATED" and row.deleted_at is not None
    assert call_log == ["helm.uninstall", "delete_namespace"]


def test_delete_from_error_ok(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, fake_k8s: FakeK8sClient
) -> None:
    fake_k8s.namespaces["tb-1-aaaa"] = {}
    tb.state = "DELETING"  # request_delete ya hizo ERROR→DELETING
    db_session.commit()

    orchestration.delete_testbed("tb-id-1")

    assert _estado(db_session).state == "TERMINATED"
    assert "tb-1-aaaa" not in fake_k8s.namespaces


def test_delete_failure_goes_error(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, fake_k8s: FakeK8sClient
) -> None:
    tb.state = "DELETING"
    db_session.commit()
    fake_k8s.fail_on = {"delete_namespace"}

    orchestration.delete_testbed("tb-id-1")

    row = _estado(db_session)
    assert row.state == "ERROR" and row.state_reason
