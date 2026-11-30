"""Adaptador del API de Kubernetes.

Wrapper fino sobre el cliente oficial ``kubernetes``. Toda interacción real con
el clúster vive en ``app/orchestration/``; ningún otro paquete importa
``kubernetes``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from app.schemas.testbed import PodStatus, ServiceInfo, ServicePort

if TYPE_CHECKING:
    from kubernetes.client import V1LimitRange, V1NetworkPolicy, V1ResourceQuota

_PING_TIMEOUT_S = 3
_REQUEST_TIMEOUT_S = 30


class NamespaceNotFound(Exception):
    """El namespace consultado no existe."""


class ClusterUnavailable(Exception):
    """El API de Kubernetes no responde (túnel caído, red, 5xx, kubeconfig ilegible).

    Lo distingue de un error "de negocio" del API (404, 403, 409…), que se propaga tal cual.
    """


_SUFIJOS: dict[str, Decimal] = {
    "": Decimal(1),
    "m": Decimal("0.001"),
    "k": Decimal(10) ** 3,
    "M": Decimal(10) ** 6,
    "G": Decimal(10) ** 9,
    "T": Decimal(10) ** 12,
    "P": Decimal(10) ** 15,
    "E": Decimal(10) ** 18,
    "Ki": Decimal(2) ** 10,
    "Mi": Decimal(2) ** 20,
    "Gi": Decimal(2) ** 30,
    "Ti": Decimal(2) ** 40,
    "Pi": Decimal(2) ** 50,
    "Ei": Decimal(2) ** 60,
}
_QUANTITY = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]{0,2})\s*$")


def parse_k8s_quantity(q: str) -> Decimal | int:
    """Normaliza una cantidad K8s: ``"500m"`` → ``Decimal("0.5")``, ``"4Gi"`` → bytes, ``"2"`` → 2.

    Devuelve ``int`` si el valor es entero y ``Decimal`` si no. ``ValueError`` si no
    se reconoce el formato o el sufijo.
    """

    m = _QUANTITY.match(str(q))
    if m is None or m.group(2) not in _SUFIJOS:
        raise ValueError(f"cantidad de Kubernetes no válida: {q!r}")
    valor = Decimal(m.group(1)) * _SUFIJOS[m.group(2)]
    if valor == valor.to_integral_value():
        return int(valor)
    return valor.normalize()


def _es_indisponibilidad(exc: BaseException) -> bool:
    """¿El fallo significa "no se pudo hablar con el clúster"?"""

    from kubernetes.client.rest import ApiException
    from kubernetes.config.config_exception import ConfigException
    from urllib3.exceptions import HTTPError as Urllib3Error

    if isinstance(exc, ApiException):
        return exc.status is None or exc.status == 0 or exc.status >= 500
    return isinstance(exc, (Urllib3Error, ConfigException, OSError))


@contextmanager
def _llamada_al_cluster() -> Iterator[None]:
    """Traduce los fallos de conexión/5xx a :class:`ClusterUnavailable`."""

    try:
        yield
    except (NamespaceNotFound, ClusterUnavailable):
        raise
    except Exception as exc:
        if _es_indisponibilidad(exc):
            raise ClusterUnavailable(f"{type(exc).__name__}: {exc}") from exc
        raise


class K8sClient:
    """Adaptador del API de Kubernetes."""

    def __init__(self, kubeconfig_path: str) -> None:
        self._kubeconfig_path = kubeconfig_path
        self._core: Any = None
        self._networking: Any = None

    def _core_api(self) -> Any:
        """``CoreV1Api`` creada en lazy: construir el cliente no debe fallar sin kubeconfig."""

        if self._core is None:
            from kubernetes import client, config

            api_client = config.new_client_from_config(config_file=self._kubeconfig_path)
            self._core = client.CoreV1Api(api_client)
        return self._core

    def _networking_api(self) -> Any:
        """``NetworkingV1Api`` creada en lazy (mismo kubeconfig que ``_core_api``)."""

        if self._networking is None:
            from kubernetes import client, config

            api_client = config.new_client_from_config(config_file=self._kubeconfig_path)
            self._networking = client.NetworkingV1Api(api_client)
        return self._networking

    @staticmethod
    def _create_or_replace(
        create: Callable[..., Any], replace: Callable[..., Any], ns: str, body: Any
    ) -> None:
        """Idempotente: ``create``; ante 409 AlreadyExists, ``replace`` por nombre."""

        from kubernetes.client.rest import ApiException

        try:
            create(ns, body, _request_timeout=_REQUEST_TIMEOUT_S)
        except ApiException as exc:
            if exc.status != 409:
                raise
            replace(body.metadata.name, ns, body, _request_timeout=_REQUEST_TIMEOUT_S)

    def apply_resource_quota(self, ns: str, quota: V1ResourceQuota) -> None:
        core = self._core_api()
        self._create_or_replace(
            core.create_namespaced_resource_quota, core.replace_namespaced_resource_quota,
            ns, quota,
        )

    def apply_limit_range(self, ns: str, lr: V1LimitRange) -> None:
        core = self._core_api()
        self._create_or_replace(
            core.create_namespaced_limit_range, core.replace_namespaced_limit_range, ns, lr
        )

    def apply_network_policies(self, ns: str, policies: list[V1NetworkPolicy]) -> None:
        net = self._networking_api()
        for policy in policies:
            self._create_or_replace(
                net.create_namespaced_network_policy, net.replace_namespaced_network_policy,
                ns, policy,
            )

    def ping(self) -> bool:
        """Consulta ``/version``; ``True`` si responde, ``False`` ante cualquier fallo."""

        try:
            from kubernetes import client, config

            api_client = config.new_client_from_config(config_file=self._kubeconfig_path)
            client.VersionApi(api_client).get_code(_request_timeout=_PING_TIMEOUT_S)
            return True
        except Exception:
            return False

    def create_namespace(self, name: str, labels: dict[str, str]) -> None:
        from kubernetes import client

        body = client.V1Namespace(metadata=client.V1ObjectMeta(name=name, labels=labels))
        self._core_api().create_namespace(body, _request_timeout=_REQUEST_TIMEOUT_S)

    def delete_namespace(self, name: str) -> None:
        """Idempotente: 404 se ignora. Clúster inalcanzable → ``ClusterUnavailable``."""

        from kubernetes.client.rest import ApiException

        with _llamada_al_cluster():
            try:
                self._core_api().delete_namespace(name, _request_timeout=_REQUEST_TIMEOUT_S)
            except ApiException as exc:
                if exc.status != 404:
                    raise

    def namespace_exists(self, name: str) -> bool:
        from kubernetes.client.rest import ApiException

        with _llamada_al_cluster():
            try:
                self._core_api().read_namespace(name, _request_timeout=_REQUEST_TIMEOUT_S)
                return True
            except ApiException as exc:
                if exc.status == 404:
                    return False
                raise

    def get_pods_status(self, namespace: str) -> list[PodStatus]:
        from kubernetes.client.rest import ApiException

        with _llamada_al_cluster():
            try:
                pods = self._core_api().list_namespaced_pod(
                    namespace, _request_timeout=_REQUEST_TIMEOUT_S
                )
            except ApiException as exc:
                if exc.status == 404:
                    raise NamespaceNotFound(namespace) from exc
                raise
        result: list[PodStatus] = []
        for pod in pods.items:
            labels = pod.metadata.labels or {}
            statuses = pod.status.container_statuses or []
            es_job = "job-name" in labels
            cnf = (
                labels.get("app.kubernetes.io/name")
                or labels.get("job-name")
                or pod.metadata.name
            )
            result.append(
                PodStatus(
                    name=pod.metadata.name,
                    cnf=cnf,
                    kind="job" if es_job else "cnf",
                    phase=pod.status.phase or "Unknown",
                    ready=bool(statuses) and all(c.ready for c in statuses),
                    pod_ip=pod.status.pod_ip,
                    restart_count=sum(c.restart_count or 0 for c in statuses),
                )
            )
        return result

    def get_services(self, namespace: str) -> list[ServiceInfo]:
        services = self._list_services(namespace)
        result: list[ServiceInfo] = []
        for svc in services.items:
            labels = svc.metadata.labels or {}
            result.append(
                ServiceInfo(
                    cnf=labels.get("app.kubernetes.io/name") or svc.metadata.name,
                    cluster_ip=svc.spec.cluster_ip or "None",
                    ports=[
                        ServicePort(
                            name=p.name,
                            port=p.port,
                            protocol=p.protocol or "TCP",
                            node_port=p.node_port,
                        )
                        for p in (svc.spec.ports or [])
                    ],
                )
            )
        return result

    def _list_services(self, namespace: str) -> Any:
        from kubernetes.client.rest import ApiException

        with _llamada_al_cluster():
            try:
                return self._core_api().list_namespaced_service(
                    namespace, _request_timeout=_REQUEST_TIMEOUT_S
                )
            except ApiException as exc:
                if exc.status == 404:
                    raise NamespaceNotFound(namespace) from exc
                raise

    def get_services_without_external_ip(self, namespace: str) -> list[str]:
        """Nombres de los Services ``LoadBalancer`` del namespace sin IP externa asignada.

        Diagnóstico del ``state_reason`` cuando helm falla en ``dedicated-ip`` (IP fuera
        del pool de MetalLB o ya en uso → Service ``<pending>``).
        """

        result: list[str] = []
        for svc in self._list_services(namespace).items:
            if (svc.spec.type or "") != "LoadBalancer":
                continue
            lb = getattr(svc.status, "load_balancer", None) if svc.status else None
            if not (lb and lb.ingress):
                result.append(svc.metadata.name)
        return sorted(result)

    def get_cluster_allocatable(self) -> tuple[Decimal, int]:
        """``(cpu_cores, memory_bytes)`` sumados de ``status.allocatable`` de todos los nodos.

        Fallo de conexión o del API → :class:`ClusterUnavailable` (también ante cualquier
        error del API: sin allocatable no hay admisión posible).
        """

        try:
            with _llamada_al_cluster():
                nodes = self._core_api().list_node(_request_timeout=_REQUEST_TIMEOUT_S)
        except ClusterUnavailable:
            raise
        except Exception as exc:
            raise ClusterUnavailable(f"{type(exc).__name__}: {exc}") from exc
        cpu, mem = Decimal(0), 0
        for node in nodes.items:
            alloc = (node.status.allocatable if node.status else None) or {}
            cpu += Decimal(parse_k8s_quantity(alloc.get("cpu", "0")))
            mem += int(parse_k8s_quantity(alloc.get("memory", "0")))
        return cpu, mem
