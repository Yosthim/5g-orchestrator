"""OrchestrationService: flujos deploy/delete con FakeK8sClient y FakeHelmClient."""

import json
import threading
import time
from collections.abc import Callable

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.orchestration.service as service_module
from app.core.config import Settings, get_settings
from app.db.models import Testbed, TestbedEvent
from app.orchestration.fsm import State
from app.orchestration.isolation import build_network_policies
from app.orchestration.service import OrchestrationService
from app.schemas.testbed import Subscriber
from tests.conftest import (
    RAN_DEFAULT,
    FakeHelmClient,
    FakeK8sClient,
    Seeded,
    insert_testbed,
    seed_basic,
)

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
    assert call_log == [
        "create_namespace", "apply_resource_quota", "apply_limit_range",
        "helm.install", "get_pods_status",
    ]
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


# ---------------------------------------------------------------- F4: aislamiento


@pytest.fixture
def tb_dedicated(db_session: Session, seeded: Seeded) -> Testbed:
    return _tb_dedicated(db_session, seeded, CFG)


def _tb_dedicated(db: Session, seeded: Seeded, cfg: dict) -> Testbed:
    row = Testbed(
        id="tb-id-1", user_id=seeded.user.id, template_id=seeded.template.id,
        flavor_id="small", name="uno", namespace="tb-1-aaaa", helm_release="core",
        state=State.PENDING.value, network_config=json.dumps(cfg),
        external_ip="192.168.10.60",
    )
    db.add(row)
    db.commit()
    return row


def _np4_cidr(fake_k8s: FakeK8sClient) -> str:
    (np4,) = [p for p in fake_k8s.netpols["tb-1-aaaa"] if p.metadata.name == "allow-external-ran"]
    return np4.spec.ingress[0]._from[0].ip_block.cidr


def test_deploy_order_isolation_before_helm(
    orchestration_dedicated: OrchestrationService, db_session: Session,
    tb_dedicated: Testbed, call_log: list[str],
) -> None:
    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    assert _estado(db_session).state == "ACTIVE"
    assert call_log[:5] == [
        "create_namespace", "apply_resource_quota", "apply_limit_range",
        "apply_network_policies", "helm.install",
    ]


def test_deploy_hostport_quota_without_netpols(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_k8s: FakeK8sClient, call_log: list[str],
) -> None:
    """hostport: quota + limitrange sí, NetworkPolicies no (decisión A-5)."""

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert _estado(db_session).state == "ACTIVE"
    assert "apply_network_policies" not in call_log and fake_k8s.netpols == {}
    assert fake_k8s.quotas["tb-1-aaaa"].metadata.name == "testbed-quota"
    assert fake_k8s.limit_ranges["tb-1-aaaa"].metadata.name == "testbed-limits"
    assert call_log.index("apply_limit_range") < call_log.index("helm.install")


def test_deploy_quota_from_selected_flavor(
    orchestration_dedicated: OrchestrationService, tb_dedicated: Testbed,
    fake_k8s: FakeK8sClient,
) -> None:
    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    hard = fake_k8s.quotas["tb-1-aaaa"].spec.hard
    assert (hard["limits.cpu"], hard["limits.memory"], hard["pods"]) == ("2", "4Gi", "15")


@pytest.mark.parametrize(
    "paso", ["apply_resource_quota", "apply_limit_range", "apply_network_policies"]
)
def test_deploy_isolation_failure_no_helm(
    orchestration_dedicated: OrchestrationService, db_session: Session,
    tb_dedicated: Testbed, fake_k8s: FakeK8sClient, call_log: list[str], paso: str,
) -> None:
    fake_k8s.fail_on = {paso}

    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    row = _estado(db_session)
    assert row.state == "ERROR"
    assert row.state_reason.startswith("ApiException")
    assert "helm.install" not in call_log
    assert call_log[-2:] == ["helm.uninstall", "delete_namespace"]  # rollback
    assert "tb-1-aaaa" not in fake_k8s.namespaces


def test_netpol_default_cidr_when_absent(
    orchestration_dedicated: OrchestrationService, tb_dedicated: Testbed,
    fake_k8s: FakeK8sClient,
) -> None:
    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    assert _np4_cidr(fake_k8s) == RAN_DEFAULT


def test_netpol_uses_testbed_cidr(
    orchestration_dedicated: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient,
) -> None:
    _tb_dedicated(db_session, seeded, {**CFG, "allowed_ran_cidr": "10.99.0.8/29"})

    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    assert _np4_cidr(fake_k8s) == "10.99.0.8/29"


def test_deploy_netpols_match_builder(
    orchestration_dedicated: OrchestrationService, tb_dedicated: Testbed,
    fake_k8s: FakeK8sClient,
) -> None:
    """El servicio pasa a ``build_network_policies`` los parámetros de Settings."""

    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    esperado = build_network_policies(
        "tb-1-aaaa", RAN_DEFAULT, "10.42.0.0/16", "10.43.0.0/16", "10.0.2.15"
    )
    assert [p.to_dict() for p in fake_k8s.netpols["tb-1-aaaa"]] == [
        p.to_dict() for p in esperado
    ]


def test_deploy_dedicated_values_use_assigned_ip(
    orchestration_dedicated: OrchestrationService, tb_dedicated: Testbed,
    fake_helm: FakeHelmClient,
) -> None:
    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    assert fake_helm.last_values["global"]["exposure"] == {
        "mode": "dedicated-ip", "address": "192.168.10.60",
    }


# ================================================================ F5


def test_state_reason_lb_without_ip(
    orchestration_dedicated: OrchestrationService, db_session: Session, tb_dedicated: Testbed,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient, call_log: list[str],
) -> None:
    """helm falla en dedicated-ip con un Service LB sin IP → el state_reason lo nombra."""

    fake_helm.install_result = "timeout"
    fake_k8s.lb_without_ip_by_ns["tb-1-aaaa"] = ["core-amf-ngap"]

    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    row = _estado(db_session)
    assert row.state == "ERROR"
    assert row.state_reason.startswith("Service core-amf-ngap sin IP externa; HelmError")
    assert "timed out" in row.state_reason
    # el diagnóstico se toma antes del rollback (que borra el namespace)
    assert call_log.index("get_services_without_external_ip") < call_log.index(
        "delete_namespace"
    )


def test_state_reason_lb_diagnosis_is_best_effort(
    orchestration_dedicated: OrchestrationService, db_session: Session, tb_dedicated: Testbed,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient,
) -> None:
    fake_helm.install_result = "error"
    fake_k8s.fail_on.add("get_services_without_external_ip")

    orchestration_dedicated.deploy_testbed("tb-id-1", SUBS)

    row = _estado(db_session)
    assert row.state == "ERROR" and row.state_reason.startswith("HelmError")


def test_state_reason_no_lb_diagnosis_in_hostport(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient, call_log: list[str],
) -> None:
    fake_helm.install_result = "timeout"
    fake_k8s.lb_without_ip_by_ns["tb-1-aaaa"] = ["core-amf-ngap"]

    orchestration.deploy_testbed("tb-id-1", SUBS)

    assert "get_services_without_external_ip" not in call_log
    assert "sin IP externa" not in _estado(db_session).state_reason


def test_deploy_writes_fsm_events(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed,
    fake_helm: FakeHelmClient,
) -> None:
    """A5-5: el despliegue deja PENDING→CREATING→ERROR con el motivo del rollback."""

    fake_helm.install_result = "error"

    orchestration.deploy_testbed("tb-id-1", SUBS)

    eventos = list(db_session.scalars(select(TestbedEvent).order_by(TestbedEvent.id)))
    assert [(e.from_state, e.to_state) for e in eventos] == [
        ("PENDING", "CREATING"), ("CREATING", "ERROR"),
    ]
    assert eventos[-1].detail == _estado(db_session).state_reason


# ---------------------------------------------------------------- semáforo (hilos)

_BLOQUE = [
    "create_namespace", "apply_resource_quota", "apply_limit_range",
    "helm.install", "get_pods_status",
]


@pytest.fixture
def dos_pendientes(
    file_session_factory: sessionmaker[Session],
) -> tuple[sessionmaker[Session], list[str]]:
    with file_session_factory() as s:
        seeded = seed_basic(s)
        ids = [
            insert_testbed(s, seeded.user.id, seeded.template.id, "PENDING", name=n).id
            for n in ("a", "b")
        ]
    return file_session_factory, ids


def _estado_de(factory: sessionmaker[Session], tb_id: str) -> str:
    with factory() as s:
        return s.get(Testbed, tb_id).state


def _en_hilo(orch: OrchestrationService, tb_id: str) -> threading.Thread:
    h = threading.Thread(target=orch.deploy_testbed, args=(tb_id, SUBS))
    h.start()
    return h


def _esperar(cond: Callable[[], bool], timeout: float = 5.0) -> bool:
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_deploy_semaphore_limits(
    dos_pendientes: tuple[sessionmaker[Session], list[str]], fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient, settings: Settings, call_log: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con Semaphore(1) dos deploys no se solapan: el call_log no se intercala."""

    factory, (a, b) = dos_pendientes
    monkeypatch.setattr(service_module, "DEPLOY_SEMAPHORE", threading.Semaphore(1))
    fake_helm.install_gate = threading.Event()
    orch = OrchestrationService(fake_k8s, fake_helm, factory, settings)  # type: ignore[arg-type]

    h1 = _en_hilo(orch, a)
    assert fake_helm.install_started.wait(timeout=5)  # A dentro de helm (semáforo tomado)
    h2 = _en_hilo(orch, b)
    time.sleep(0.2)  # margen para que B intente entrar
    assert call_log == _BLOQUE[:4]  # B no avanzó: sigue esperando el semáforo

    fake_helm.install_gate.set()
    h1.join(timeout=10)
    h2.join(timeout=10)

    assert call_log == _BLOQUE * 2
    assert {_estado_de(factory, a), _estado_de(factory, b)} == {"ACTIVE"}


def test_deploy_stays_pending_while_waiting(
    dos_pendientes: tuple[sessionmaker[Session], list[str]], fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient, settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mientras espera el semáforo el testbed sigue en PENDING; al adquirirlo, CREATING."""

    factory, (a, b) = dos_pendientes
    monkeypatch.setattr(service_module, "DEPLOY_SEMAPHORE", threading.Semaphore(1))
    fake_helm.install_gate = threading.Event()
    orch = OrchestrationService(fake_k8s, fake_helm, factory, settings)  # type: ignore[arg-type]

    h1 = _en_hilo(orch, a)
    assert fake_helm.install_started.wait(timeout=5)
    h2 = _en_hilo(orch, b)
    time.sleep(0.2)

    assert _estado_de(factory, a) == "CREATING"
    assert _estado_de(factory, b) == "PENDING"

    fake_helm.install_gate.set()
    h1.join(timeout=10)
    h2.join(timeout=10)
    assert _esperar(lambda: _estado_de(factory, b) == "ACTIVE")
    with factory() as s:
        eventos_b = [
            (e.from_state, e.to_state)
            for e in s.scalars(
                select(TestbedEvent).where(TestbedEvent.testbed_id == b).order_by(TestbedEvent.id)
            )
        ]
    assert eventos_b == [("PENDING", "CREATING"), ("CREATING", "ACTIVE")]


def test_deploy_semaphore_sized_from_settings() -> None:
    """El semáforo del módulo admite MAX_CONCURRENT_DEPLOYS adquisiciones y ni una más."""

    n = get_settings().MAX_CONCURRENT_DEPLOYS
    sem = service_module.DEPLOY_SEMAPHORE
    adquiridos = [sem.acquire(blocking=False) for _ in range(n)]
    try:
        assert all(adquiridos)
        assert sem.acquire(blocking=False) is False
    finally:
        for ok in adquiridos:
            if ok:
                sem.release()


def test_deploy_validation_error_reason_has_no_keys(
    orchestration: OrchestrationService, db_session: Session, tb: Testbed, call_log: list[str]
) -> None:
    """D#9: el mensaje de un ValidationError repite su input; no puede llegar a state_reason."""

    k_mala, opc_mala = K + "Z", OPC + "Z"
    invalido = Subscriber.model_construct(imsi="999700000000001", k=k_mala, opc=opc_mala)

    orchestration.deploy_testbed("tb-id-1", [invalido])

    fila = _estado(db_session)
    assert fila.state == "ERROR"
    assert fila.state_reason == "Configuración de red inválida al construir los values"
    assert "helm.install" not in call_log
    eventos = db_session.scalars(select(TestbedEvent)).all()
    assert all(K not in (e.detail or "") and OPC not in (e.detail or "") for e in eventos)
