"""K8sClient real con ``CoreV1Api`` simulada (sin clúster)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from kubernetes.client.rest import ApiException

from app.orchestration.k8s_client import K8sClient, NamespaceNotFound


def _pod(
    name: str, labels: dict[str, str], phase: str, ready: bool, ip: str | None
) -> SimpleNamespace:
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels=labels),
        status=SimpleNamespace(
            phase=phase,
            pod_ip=ip,
            container_statuses=[SimpleNamespace(ready=ready, restart_count=2)],
        ),
    )


@pytest.fixture
def api() -> MagicMock:
    return MagicMock()


@pytest.fixture
def k8s(api: MagicMock) -> K8sClient:
    c = K8sClient("/nada")
    c._core = api
    return c


def test_k8s_pod_kind_from_job_label(k8s: K8sClient, api: MagicMock) -> None:
    api.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            _pod("core-amf-1", {"app.kubernetes.io/name": "amf"}, "Running", True, "10.42.0.5"),
            _pod(
                "core-subscribers-x",
                {"app.kubernetes.io/name": "subscribers", "job-name": "core-subscribers"},
                "Succeeded",
                False,
                None,
            ),
        ]
    )

    amf, job = k8s.get_pods_status("ns")

    assert (amf.cnf, amf.kind, amf.ready, amf.pod_ip, amf.restart_count) == (
        "amf", "cnf", True, "10.42.0.5", 2,
    )
    assert (job.kind, job.phase, job.ready) == ("job", "Succeeded", False)


def test_k8s_pods_namespace_missing_raises(k8s: K8sClient, api: MagicMock) -> None:
    api.list_namespaced_pod.side_effect = ApiException(status=404)

    with pytest.raises(NamespaceNotFound):
        k8s.get_pods_status("ns")


def test_k8s_delete_namespace_404_is_ok(k8s: K8sClient, api: MagicMock) -> None:
    api.delete_namespace.side_effect = ApiException(status=404)
    k8s.delete_namespace("ns")  # no lanza

    api.delete_namespace.side_effect = ApiException(status=500)
    with pytest.raises(ApiException):
        k8s.delete_namespace("ns")


def test_k8s_namespace_exists(k8s: K8sClient, api: MagicMock) -> None:
    assert k8s.namespace_exists("ns") is True
    api.read_namespace.side_effect = ApiException(status=404)
    assert k8s.namespace_exists("ns") is False


def test_k8s_create_namespace_labels(k8s: K8sClient, api: MagicMock) -> None:
    labels = {"managed-by": "5g-orchestrator", "testbed-id": "t", "owner-id": "1"}

    k8s.create_namespace("tb-1-aaaa", labels)

    body = api.create_namespace.call_args.args[0]
    assert body.metadata.name == "tb-1-aaaa"
    assert body.metadata.labels == labels


def test_k8s_get_services_headless_and_nodeport(k8s: K8sClient, api: MagicMock) -> None:
    def _port(name: str, port: int, proto: str, node_port: int | None) -> SimpleNamespace:
        return SimpleNamespace(name=name, port=port, protocol=proto, node_port=node_port)

    def _svc(name: str, ip: str | None, ports: list[SimpleNamespace]) -> SimpleNamespace:
        return SimpleNamespace(
            metadata=SimpleNamespace(name=name, labels={"app.kubernetes.io/name": name}),
            spec=SimpleNamespace(cluster_ip=ip, ports=ports),
        )

    api.list_namespaced_service.return_value = SimpleNamespace(
        items=[
            _svc("amf", "10.43.0.4", [_port("ngap", 38412, "SCTP", 30412)]),
            _svc("upf", None, [_port("pfcp", 8805, "UDP", None)]),
        ]
    )

    amf, upf = k8s.get_services("ns")

    assert amf.ports[0].node_port == 30412 and amf.cluster_ip == "10.43.0.4"
    assert upf.cluster_ip == "None"


def test_k8s_client_construction_does_not_need_kubeconfig() -> None:
    assert K8sClient("/no/existe").ping() is False
