"""Flujos de despliegue y eliminación (ejecutados como BackgroundTasks) y Reconciler."""

import json
import logging
import threading
from collections.abc import Callable

from kubernetes.client import V1NetworkPolicy
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Flavor, Template, Testbed
from app.orchestration.fsm import State, transition
from app.orchestration.helm_client import HelmClient, HelmError
from app.orchestration.isolation import (
    build_limit_range,
    build_network_policies,
    build_resource_quota,
)
from app.orchestration.k8s_client import ClusterUnavailable, K8sClient, NamespaceNotFound
from app.orchestration.values_builder import build_values
from app.schemas.testbed import NetworkConfig, Subscriber

logger = logging.getLogger(__name__)

_REASON_MAX = 1000
INTERRUPTED_REASON = "interrupted by restart"

# Limita los helm installs simultáneos (doc maestro 6.1). Vive a nivel de módulo porque
# OrchestrationService se construye por request; el proceso es único (arranque).
DEPLOY_SEMAPHORE = threading.Semaphore(get_settings().MAX_CONCURRENT_DEPLOYS)


class PodsNotReady(Exception):
    """Tras ``helm --wait`` algún pod no quedó en el estado esperado."""


def _truncate(exc: Exception) -> str:
    # Solo el mensaje de la excepción: nunca values ni claves K/OPc.
    if isinstance(exc, ValidationError):  # su mensaje repite el input (incluye K/OPc)
        return "Configuración de red inválida al construir los values"
    text = f"{type(exc).__name__}: {exc}"
    return text[:_REASON_MAX]


class ReconcileAborted(RuntimeError):
    """El Reconciler no pudo completar porque el clúster no responde: el motor no arranca."""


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
            if tb is None or tb.state != State.PENDING.value:
                logger.warning("deploy %s: ya no está en PENDING; se omite", testbed_id)
                return
            db.rollback()  # no retener transacción de lectura mientras se espera
            # El semáforo se adquiere ANTES de pasar a CREATING: mientras espera, el
            # usuario ve PENDING (spec F5 rev. 1 #6). Se lee el global en cada llamada.
            with DEPLOY_SEMAPHORE:
                self._deploy(db, testbed_id, subscribers)
        finally:
            db.close()

    def _deploy(self, db: Session, testbed_id: str, subscribers: list[Subscriber]) -> None:
        """Cuerpo del despliegue, con el semáforo ya adquirido."""

        if not transition(db, testbed_id, State.PENDING, State.CREATING):
            logger.warning("deploy %s: ya no está en PENDING; se omite", testbed_id)
            return
        tb = db.get(Testbed, testbed_id)
        if tb is None:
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
            quota = build_resource_quota(namespace, flavor)
            limit_range = build_limit_range(namespace)
            policies = self._network_policies(namespace, cfg)
            self._k8s.create_namespace(
                namespace,
                {
                    "managed-by": "5g-orchestrator",
                    "testbed-id": tb.id,
                    "owner-id": str(tb.user_id),
                },
            )
            # Aislamiento ANTES de helm: la quota debe existir antes de crear pods.
            self._k8s.apply_resource_quota(namespace, quota)
            self._k8s.apply_limit_range(namespace, limit_range)
            if policies:
                self._k8s.apply_network_policies(namespace, policies)
            self._helm.install(release, template.chart_path, namespace, values)
            self._verify_pods(namespace)
        except Exception as exc:
            logger.error("deploy %s falló: %s", testbed_id, type(exc).__name__)
            # El diagnóstico se toma ANTES del rollback (que borra el namespace) y va
            # delante del error de helm para que el truncado no lo corte.
            diagnostico = self._diagnostico_lb(namespace, exc)
            reason = _truncate(exc)
            if diagnostico:
                reason = f"{diagnostico}; {reason}"[:_REASON_MAX]
            self._rollback(namespace, release)
            transition(db, testbed_id, State.CREATING, State.ERROR, reason)
            return
        transition(db, testbed_id, State.CREATING, State.ACTIVE)

    def _diagnostico_lb(self, namespace: str, exc: Exception) -> str | None:
        """«Service <x> sin IP externa» si helm falló en dedicated-ip con un LB ``<pending>``.

        Best-effort: cualquier fallo al consultar se ignora (no tapa el error original).
        """

        if self._settings.EXPOSURE_MODE != "dedicated-ip" or not isinstance(exc, HelmError):
            return None
        try:
            sin_ip = self._k8s.get_services_without_external_ip(namespace)
        except Exception:
            logger.warning("deploy: no se pudo diagnosticar los Services de %s", namespace)
            return None
        if not sin_ip:
            return None
        return "; ".join(f"Service {nombre} sin IP externa" for nombre in sin_ip)

    def _network_policies(self, namespace: str, cfg: NetworkConfig) -> list[V1NetworkPolicy]:
        """NP-1…NP-5 solo en ``dedicated-ip``.

        En ``hostport`` no se aplican: la RAN del MVP está en ``POD_CIDR`` (NP-5 cortaría
        la bajada GTP-U) y el NodePort del NGAP no preserva el origen (NP-4 no filtraría).
        """

        if self._settings.EXPOSURE_MODE != "dedicated-ip":
            return []
        return build_network_policies(
            namespace,
            allowed_ran_cidr=cfg.allowed_ran_cidr or self._settings.RAN_DEFAULT_CIDR,
            pod_cidr=self._settings.POD_CIDR,
            service_cidr=self._settings.SERVICE_CIDR,
            node_ip=self._settings.NODE_IP,
        )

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

    def _rollback(self, namespace: str, release: str, strict: bool = False) -> None:
        """Best-effort e idempotente: cada paso se intenta aunque el anterior falle.

        Con ``strict`` (Reconciler) un clúster inalcanzable al borrar el namespace se
        propaga: no se marca ERROR un testbed cuyo namespace no se pudo limpiar por eso.
        """

        try:
            self._helm.uninstall(release, namespace)
        except Exception:
            logger.warning("rollback: uninstall falló en %s", namespace)
        try:
            self._k8s.delete_namespace(namespace)
        except ClusterUnavailable:
            if strict:
                raise
            logger.warning("rollback: clúster inalcanzable al borrar %s", namespace)
        except Exception:
            logger.warning("rollback: delete_namespace falló en %s", namespace)

    # ------------------------------------------------------------------ Reconciler

    def reconcile(self) -> None:
        """Resuelve al arrancar los testbeds que un reinicio dejó a medias (doc maestro 6.3).

        Primero comprueba que el clúster responde; si no, lanza :class:`ReconcileAborted`
        (``RuntimeError``) sin cambiar ningún estado y el motor no arranca. Por estado:

        - ``PENDING`` → rollback idempotente → ``ERROR("interrupted by restart")``. Nunca
          llegó al clúster (el semáforo se adquiere antes de ``CREATING``).
        - ``CREATING`` → ``ACTIVE`` si el namespace existe, ``helm status`` es
          ``deployed`` y los pods están listos (CNF Ready; pods de Jobs hook, label
          ``job-name``, en Succeeded). Si no → rollback → ``ERROR("interrupted by
          restart")``. No se reintenta: las K/OPc vivían en memoria y se perdieron.
        - ``DELETING`` → re-ejecuta uninstall + delete namespace (idempotentes) →
          ``TERMINATED``. Si el borrado falla, termina en ``ERROR`` con el motivo, igual
          que un ``DELETE`` normal (``DELETING → ERROR``), y NO en ``TERMINATED``; el
          usuario puede reintentar el ``DELETE`` desde ``ERROR``.
        - ``ACTIVE``, ``ERROR``, ``TERMINATED``: no se tocan (ninguna llamada al clúster).

        Solo usa transiciones de la tabla de la FSM. Si el clúster deja de responder a
        mitad, lanza :class:`ReconcileAborted`: lo ya resuelto queda resuelto y el resto
        no se toca (se resolverá en el siguiente arranque).
        """

        if not self._k8s.ping():
            raise ReconcileAborted(
                "Reconciler: el API de Kubernetes no responde (¿túnel al clúster caído?); "
                "el motor no arranca y ningún testbed cambió de estado"
            )
        db = self._session_factory()
        try:
            pendientes = [
                (tb.id, State(tb.state), tb.namespace, tb.helm_release)
                for tb in db.scalars(
                    select(Testbed)
                    .where(
                        Testbed.state.in_(
                            [State.PENDING.value, State.CREATING.value, State.DELETING.value]
                        )
                    )
                    .order_by(Testbed.created_at)
                )
            ]
        finally:
            db.close()

        for testbed_id, estado, namespace, release in pendientes:
            try:
                self._reconciliar(testbed_id, estado, namespace, release)
            except ClusterUnavailable as exc:
                raise ReconcileAborted(
                    f"Reconciler: el clúster dejó de responder al resolver {testbed_id}; "
                    "el motor no arranca"
                ) from exc
            logger.info("reconcile %s (%s) resuelto", testbed_id, estado.value)

    def _reconciliar(
        self, testbed_id: str, estado: State, namespace: str, release: str
    ) -> None:
        if estado is State.DELETING:
            self.delete_testbed(testbed_id)
            return
        if estado is State.CREATING and self._creating_completo(namespace, release):
            self._transicion(testbed_id, State.CREATING, State.ACTIVE)
            return
        self._rollback(namespace, release, strict=True)
        self._transicion(testbed_id, estado, State.ERROR, INTERRUPTED_REASON)

    def _creating_completo(self, namespace: str, release: str) -> bool:
        """¿El despliegue interrumpido llegó a completarse? ``ClusterUnavailable`` se propaga."""

        if not self._k8s.namespace_exists(namespace):
            return False
        try:
            if self._helm.status(release, namespace) != "deployed":
                return False
        except HelmError:
            return False
        try:
            self._verify_pods(namespace)
        except (PodsNotReady, NamespaceNotFound):
            return False
        return True

    def _transicion(
        self, testbed_id: str, origen: State, destino: State, reason: str | None = None
    ) -> None:
        db = self._session_factory()
        try:
            transition(db, testbed_id, origen, destino, reason)
        finally:
            db.close()
