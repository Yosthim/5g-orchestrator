"""F5 — Reconciler de arranque (A5-4) y su ejecución en el lifespan."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Testbed, TestbedEvent
from app.orchestration.k8s_client import ClusterUnavailable
from app.orchestration.service import (
    INTERRUPTED_REASON,
    OrchestrationService,
    ReconcileAborted,
)
from tests.conftest import (
    FakeHelmClient,
    FakeK8sClient,
    RecordingOrchestration,
    Seeded,
    _build_client,
    default_pods,
    insert_testbed,
)


def _fila(db: Session, tb_id: str) -> Testbed:
    db.expire_all()
    return db.get(Testbed, tb_id)


def _eventos(db: Session, tb_id: str) -> list[tuple[str | None, str, str | None]]:
    return [
        (e.from_state, e.to_state, e.detail)
        for e in db.scalars(
            select(TestbedEvent).where(TestbedEvent.testbed_id == tb_id).order_by(TestbedEvent.id)
        )
    ]


def _en_cluster(k8s: FakeK8sClient, helm: FakeHelmClient, ns: str, status: str | None) -> None:
    k8s.namespaces[ns] = {}
    k8s.pods_by_ns[ns] = default_pods()
    helm.status_by_ns[ns] = status


@pytest.mark.parametrize("caso", ["sin_namespace", "helm_failed", "helm_ausente", "pods_no_listos"])
def test_reconciler_creating_to_error(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient, call_log: list[str], caso: str,
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "CREATING")
    if caso != "sin_namespace":
        status = {"helm_failed": "failed", "helm_ausente": None}.get(caso, "deployed")
        _en_cluster(fake_k8s, fake_helm, tb.namespace, status)
    if caso == "pods_no_listos":
        fake_k8s.pods_by_ns[tb.namespace][0].ready = False

    orchestration.reconcile()

    fila = _fila(db_session, tb.id)
    assert (fila.state, fila.state_reason) == ("ERROR", INTERRUPTED_REASON)
    assert call_log[-2:] == ["helm.uninstall", "delete_namespace"]  # rollback
    assert tb.namespace not in fake_k8s.namespaces  # sin namespace residual
    assert _eventos(db_session, tb.id)[-1] == ("CREATING", "ERROR", INTERRUPTED_REASON)


def test_reconciler_creating_deployed_to_active(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient, call_log: list[str],
) -> None:
    """ns existe, helm deployed, CNF Ready y pods de Jobs en Succeeded → ACTIVE."""

    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "CREATING")
    _en_cluster(fake_k8s, fake_helm, tb.namespace, "deployed")
    assert any(p.kind == "job" and not p.ready for p in fake_k8s.pods_by_ns[tb.namespace])

    orchestration.reconcile()

    assert _fila(db_session, tb.id).state == "ACTIVE"
    assert call_log == ["ping", "namespace_exists", "helm.status", "get_pods_status"]
    assert _eventos(db_session, tb.id) == [("CREATING", "ACTIVE", None)]


def test_reconciler_pending_to_error(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_helm: FakeHelmClient, call_log: list[str],
) -> None:
    """Un PENDING nunca empezó: ERROR (las K/OPc en memoria se perdieron; no se reintenta)."""

    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "PENDING")

    orchestration.reconcile()

    fila = _fila(db_session, tb.id)
    assert (fila.state, fila.state_reason) == ("ERROR", INTERRUPTED_REASON)
    assert "helm.install" not in call_log
    assert _eventos(db_session, tb.id) == [("PENDING", "ERROR", INTERRUPTED_REASON)]


@pytest.mark.parametrize("ns_existe", [True, False])
def test_reconciler_deleting_to_terminated(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient, call_log: list[str], ns_existe: bool,
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "DELETING")
    if ns_existe:
        _en_cluster(fake_k8s, fake_helm, tb.namespace, "deployed")

    orchestration.reconcile()  # idempotente: también si el borrado ya había terminado

    fila = _fila(db_session, tb.id)
    assert fila.state == "TERMINATED" and fila.deleted_at is not None
    assert call_log == ["ping", "helm.uninstall", "delete_namespace"]
    assert tb.namespace not in fake_k8s.namespaces


def test_reconciler_deleting_failure_goes_to_error(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient,
) -> None:
    """Mismo camino que un DELETE normal: DELETING → ERROR (no TERMINATED)."""

    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "DELETING")
    fake_k8s.fail_on.add("delete_namespace")

    orchestration.reconcile()

    fila = _fila(db_session, tb.id)
    assert fila.state == "ERROR" and "delete_namespace" in fila.state_reason


def test_reconciler_leaves_active_untouched(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    call_log: list[str],
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "ACTIVE")

    orchestration.reconcile()

    assert call_log == ["ping"]  # 0 llamadas por el testbed
    assert _fila(db_session, tb.id).state == "ACTIVE"
    assert _eventos(db_session, tb.id) == []


@pytest.mark.parametrize("estado", ["ERROR", "TERMINATED"])
def test_reconciler_leaves_error_untouched(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    call_log: list[str], estado: str,
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, estado)

    orchestration.reconcile()

    assert call_log == ["ping"]
    assert _fila(db_session, tb.id).state == estado
    assert _eventos(db_session, tb.id) == []


def _todos_los_estados(db: Session, seeded: Seeded) -> dict[str, str]:
    return {
        insert_testbed(db, seeded.user.id, seeded.template.id, e, name=e.lower()).id: e
        for e in ("PENDING", "CREATING", "DELETING", "ACTIVE", "ERROR")
    }


def test_reconciler_cluster_unreachable(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, call_log: list[str],
) -> None:
    """Clúster inalcanzable → reconcile() lanza y ningún estado cambia (F5 §0 #4)."""

    antes = _todos_los_estados(db_session, seeded)
    fake_k8s.unreachable = True

    with pytest.raises(RuntimeError, match="no responde"):
        orchestration.reconcile()

    assert {i: _fila(db_session, i).state for i in antes} == antes
    assert call_log == ["ping"]


def test_reconciler_cluster_drops_midway(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El clúster cae tras el ping: se aborta sin marcar ERROR lo que no se pudo verificar."""

    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "CREATING")

    def _caido(_: str) -> bool:
        raise ClusterUnavailable("túnel caído")

    monkeypatch.setattr(fake_k8s, "namespace_exists", _caido)

    with pytest.raises(ReconcileAborted):
        orchestration.reconcile()

    assert _fila(db_session, tb.id).state == "CREATING"


def test_reconciler_strict_rollback_when_cluster_drops(
    orchestration: OrchestrationService, db_session: Session, seeded: Seeded,
    fake_k8s: FakeK8sClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si no se pudo borrar el namespace por clúster caído, el PENDING no pasa a ERROR."""

    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "PENDING")

    def _caido(_: str) -> None:
        raise ClusterUnavailable("túnel caído")

    monkeypatch.setattr(fake_k8s, "delete_namespace", _caido)

    with pytest.raises(ReconcileAborted):
        orchestration.reconcile()

    assert _fila(db_session, tb.id).state == "PENDING"


# ---------------------------------------------------------------- lifespan


def test_lifespan_runs_reconciler_before_serving(
    session_factory: sessionmaker[Session], settings: Settings, db_session: Session,
    seeded: Seeded, fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient,
    recorder: RecordingOrchestration,
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "PENDING")

    with _build_client(session_factory, settings, fake_k8s, fake_helm, recorder) as c:
        assert _fila(db_session, tb.id).state == "ERROR"
        assert c.get("/healthz").status_code == 200


def test_lifespan_aborts_when_cluster_unreachable(
    session_factory: sessionmaker[Session], settings: Settings, db_session: Session,
    seeded: Seeded, fake_k8s: FakeK8sClient, fake_helm: FakeHelmClient,
    recorder: RecordingOrchestration,
) -> None:
    tb = insert_testbed(db_session, seeded.user.id, seeded.template.id, "CREATING")
    fake_k8s.unreachable = True

    with pytest.raises(RuntimeError):
        with _build_client(session_factory, settings, fake_k8s, fake_helm, recorder):
            pass  # pragma: no cover — el arranque lanza antes

    assert _fila(db_session, tb.id).state == "CREATING"
