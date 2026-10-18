"""Adaptador del API de Kubernetes.

Wrapper fino sobre el cliente oficial ``kubernetes``. Toda interacción real con
el clúster vive en ``app/orchestration/``; ningún otro paquete importa
``kubernetes``.
"""

from __future__ import annotations

from typing import Any

from app.schemas.testbed import PodStatus, ServiceInfo, ServicePort

_PING_TIMEOUT_S = 3
_REQUEST_TIMEOUT_S = 30


class NamespaceNotFound(Exception):
    """El namespace consultado no existe."""


class K8sClient:
    """Adaptador del API de Kubernetes."""

    def __init__(self, kubeconfig_path: str) -> None:
        self._kubeconfig_path = kubeconfig_path
        self._core: Any = None

    def _core_api(self) -> Any:
        """``CoreV1Api`` creada en lazy: construir el cliente no debe fallar sin kubeconfig."""

        if self._core is None:
            from kubernetes import client, config

            api_client = config.new_client_from_config(config_file=self._kubeconfig_path)
            self._core = client.CoreV1Api(api_client)
        return self._core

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
        """Idempotente: 404 se ignora."""

        from kubernetes.client.rest import ApiException

        try:
            self._core_api().delete_namespace(name, _request_timeout=_REQUEST_TIMEOUT_S)
        except ApiException as exc:
            if exc.status != 404:
                raise

    def namespace_exists(self, name: str) -> bool:
        from kubernetes.client.rest import ApiException

        try:
            self._core_api().read_namespace(name, _request_timeout=_REQUEST_TIMEOUT_S)
            return True
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise

    def get_pods_status(self, namespace: str) -> list[PodStatus]:
        from kubernetes.client.rest import ApiException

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
        from kubernetes.client.rest import ApiException

        try:
            services = self._core_api().list_namespaced_service(
                namespace, _request_timeout=_REQUEST_TIMEOUT_S
            )
        except ApiException as exc:
            if exc.status == 404:
                raise NamespaceNotFound(namespace) from exc
            raise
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
