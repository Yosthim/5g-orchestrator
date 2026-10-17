"""Flujos de despliegue y eliminación (ejecutados como BackgroundTasks)."""

import json
import logging
from collections.abc import Callable

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Flavor, Template, Testbed
from app.orchestration.fsm import State, transition
from app.orchestration.helm_client import HelmClient
from app.orchestration.k8s_client import K8sClient
from app.orchestration.values_builder import build_values
from app.schemas.testbed import NetworkConfig, Subscriber

logger = logging.getLogger(__name__)

_REASON_MAX = 1000


class PodsNotReady(Exception):
    """Tras ``helm --wait`` algún pod no quedó en el estado esperado."""


def _truncate(exc: Exception) -> str:
    # Solo el mensaje de la excepción: nunca values ni claves K/OPc.
    if isinstance(exc, ValidationError):  # su mensaje repite el input (incluye K/OPc)
        return "Configuración de red inválida al construir los values"
    text = f"{type(exc).__name__}: {exc}"
    return text[:_REASON_MAX]


class OrchestrationService:
    def __init__(
        self,
        k8s: K8sClient,
        helm: HelmClient,
        session_factory: Callable[[], Session],
        settings: Settings,
    ) -> None:
        self._k8s = k8s
        self._helm = helm
        self._session_factory = session_factory
        self._settings = settings

    def deploy_testbed(self, testbed_id: str, subscribers: list[Subscriber]) -> None:
        """PENDING→CREATING→(namespace, helm, verificación)→ACTIVE, o rollback→ERROR.

        ``subscribers`` trae las claves K/OPc en memoria (la DB no las tiene).
        """

        db = self._session_factory()
        try:
            tb = db.get(Testbed, testbed_id)
            if tb is None:
                return
            if not transition(db, testbed_id, State.PENDING, State.CREATING):
                logger.warning("deploy %s: ya no está en PENDING; se omite", testbed_id)
                return
            db.refresh(tb)
            namespace, release = tb.namespace, tb.helm_release
            try:
                template = db.get(Template, tb.template_id)
                flavor = db.get(Flavor, tb.flavor_id)
                cfg = NetworkConfig(
                    **{**json.loads(tb.network_config), "subscribers": [
                        s.model_dump() for s in subscribers
                    ]}
                )
                values = build_values(
                    template, flavor, cfg,
                    external_ip=tb.external_ip or self._settings.NODE_IP,
                    ngap_nodeport=self._settings.NGAP_NODEPORT,
                    exposure_mode=self._settings.EXPOSURE_MODE,
                )
                self._k8s.create_namespace(
                    namespace,
                    {
                        "managed-by": "5g-orchestrator",
                        "testbed-id": tb.id,
                        "owner-id": str(tb.user_id),
                    },
                )
                self._helm.install(release, template.chart_path, namespace, values)
                self._verify_pods(namespace)
            except Exception as exc:
                logger.error("deploy %s falló: %s", testbed_id, type(exc).__name__)
                reason = _truncate(exc)
                self._rollback(namespace, release)
                transition(db, testbed_id, State.CREATING, State.ERROR, reason)
                return
            transition(db, testbed_id, State.CREATING, State.ACTIVE)
        finally:
            db.close()

    def _verify_pods(self, namespace: str) -> None:
        pods = self._k8s.get_pods_status(namespace)
        cnfs = [p for p in pods if p.kind == "cnf"]
        if not cnfs:
            raise PodsNotReady("no hay pods de CNF en el namespace")
        malos = [p.name for p in cnfs if not p.ready]
        malos += [p.name for p in pods if p.kind == "job" and p.phase != "Succeeded"]
        if malos:
            raise PodsNotReady(f"pods no listos: {', '.join(sorted(malos))}")

    def delete_testbed(self, testbed_id: str) -> None:
        """DELETING→uninstall→delete namespace→TERMINATED (o ERROR si falla)."""

        db = self._session_factory()
        try:
            tb = db.get(Testbed, testbed_id)
            if tb is None or tb.state != State.DELETING.value:
                return
            try:
                self._helm.uninstall(tb.helm_release, tb.namespace)
                self._k8s.delete_namespace(tb.namespace)
            except Exception as exc:
                logger.error("delete %s falló: %s", testbed_id, type(exc).__name__)
                transition(db, testbed_id, State.DELETING, State.ERROR, _truncate(exc))
                return
            transition(db, testbed_id, State.DELETING, State.TERMINATED)
        finally:
            db.close()

    def _rollback(self, namespace: str, release: str) -> None:
        """Best-effort e idempotente: cada paso se intenta aunque el anterior falle."""

        try:
            self._helm.uninstall(release, namespace)
        except Exception:
            logger.warning("rollback: uninstall falló en %s", namespace)
        try:
            self._k8s.delete_namespace(namespace)
        except Exception:
            logger.warning("rollback: delete_namespace falló en %s", namespace)
