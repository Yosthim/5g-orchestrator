"""K8sClient real con ``CoreV1Api`` simulada (sin clúster)."""

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from kubernetes.client.rest import ApiException
from urllib3.exceptions import MaxRetryError

from app.orchestration.k8s_client import ClusterUnavailable, K8sClient, NamespaceNotFound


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

    # F5 (A-6): un 5xx es indisponibilidad del clúster; otros errores del API se propagan.
    api.delete_namespace.side_effect = ApiException(status=500)
    with pytest.raises(ClusterUnavailable):
        k8s.delete_namespace("ns")

    api.delete_namespace.side_effect = ApiException(status=403)
    with pytest.raises(ApiException) as exc:
        k8s.delete_namespace("ns")
    assert not isinstance(exc.value, ClusterUnavailable)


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


# ---------------------------------------------------------------- F4: aislamiento


@pytest.fixture
def net_api(k8s: K8sClient) -> MagicMock:
    api = MagicMock()
    k8s._networking = api
    return api


def _obj(name: str) -> SimpleNamespace:
    return SimpleNamespace(metadata=SimpleNamespace(name=name))


def test_k8s_apply_quota_and_limitrange_create(k8s: K8sClient, api: MagicMock) -> None:
    quota, lr = _obj("testbed-quota"), _obj("testbed-limits")

    k8s.apply_resource_quota("ns1", quota)
    k8s.apply_limit_range("ns1", lr)

    assert api.create_namespaced_resource_quota.call_args.args == ("ns1", quota)
    assert api.create_namespaced_limit_range.call_args.args == ("ns1", lr)
    api.replace_namespaced_resource_quota.assert_not_called()


def test_k8s_apply_quota_already_exists_replaces(k8s: K8sClient, api: MagicMock) -> None:
    quota = _obj("testbed-quota")
    api.create_namespaced_resource_quota.side_effect = ApiException(status=409)

    k8s.apply_resource_quota("ns1", quota)

    assert api.replace_namespaced_resource_quota.call_args.args == ("testbed-quota", "ns1", quota)


def test_k8s_apply_limitrange_other_error_propagates(k8s: K8sClient, api: MagicMock) -> None:
    api.create_namespaced_limit_range.side_effect = ApiException(status=403)

    with pytest.raises(ApiException):
        k8s.apply_limit_range("ns1", _obj("testbed-limits"))
    api.replace_namespaced_limit_range.assert_not_called()


def test_k8s_apply_network_policies_each_idempotent(k8s: K8sClient, net_api: MagicMock) -> None:
    pols = [_obj("default-deny"), _obj("allow-dns")]
    net_api.create_namespaced_network_policy.side_effect = [None, ApiException(status=409)]

    k8s.apply_network_policies("ns1", pols)

    assert net_api.create_namespaced_network_policy.call_count == 2
    assert net_api.replace_namespaced_network_policy.call_args.args == ("allow-dns", "ns1", pols[1])


# ================================================================ F5


def _node(cpu: str, memory: str) -> SimpleNamespace:
    return SimpleNamespace(status=SimpleNamespace(allocatable={"cpu": cpu, "memory": memory}))


def test_k8s_cluster_allocatable_sums_nodes(k8s: K8sClient, api: MagicMock) -> None:
    api.list_node.return_value = SimpleNamespace(
        items=[_node("4", "8Gi"), _node("3500m", "4096Mi"), _node("2", "16318412Ki")]
    )

    cpu, mem = k8s.get_cluster_allocatable()

    assert cpu == Decimal("9.5")
    assert mem == 8 * 2**30 + 4096 * 2**20 + 16318412 * 1024


@pytest.mark.parametrize(
    "fallo",
    [
        MaxRetryError(None, "/api/v1/nodes"),  # type: ignore[arg-type]
        ConnectionRefusedError("túnel caído"),
        ApiException(status=503),
        ApiException(status=403),  # sin allocatable no hay admisión posible
    ],
)
def test_k8s_cluster_allocatable_unavailable(
    k8s: K8sClient, api: MagicMock, fallo: Exception
) -> None:
    api.list_node.side_effect = fallo

    with pytest.raises(ClusterUnavailable):
        k8s.get_cluster_allocatable()


def test_k8s_unreadable_kubeconfig_is_unavailable(tmp_path: Path) -> None:
    c = K8sClient(str(tmp_path / "no-existe.yaml"))

    with pytest.raises(ClusterUnavailable):
        c.get_cluster_allocatable()
    with pytest.raises(ClusterUnavailable):
        c.get_pods_status("ns")


@pytest.mark.parametrize(
    "fallo", [MaxRetryError(None, "/api"), ApiException(status=500)]  # type: ignore[arg-type]
)
def test_k8s_reads_map_unavailable(k8s: K8sClient, api: MagicMock, fallo: Exception) -> None:
    api.list_namespaced_pod.side_effect = fallo
    api.list_namespaced_service.side_effect = fallo
    api.read_namespace.side_effect = fallo

    with pytest.raises(ClusterUnavailable):
        k8s.get_pods_status("ns")
    with pytest.raises(ClusterUnavailable):
        k8s.get_services("ns")
    with pytest.raises(ClusterUnavailable):
        k8s.namespace_exists("ns")


def test_k8s_404_still_namespace_not_found(k8s: K8sClient, api: MagicMock) -> None:
    api.list_namespaced_service.side_effect = ApiException(status=404)

    with pytest.raises(NamespaceNotFound):
        k8s.get_services("ns")


def _svc(name: str, tipo: str, ingress: list[object] | None) -> SimpleNamespace:
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels={}),
        spec=SimpleNamespace(type=tipo, cluster_ip="10.43.0.9", ports=[]),
        status=SimpleNamespace(load_balancer=SimpleNamespace(ingress=ingress)),
    )


def test_k8s_services_without_external_ip(k8s: K8sClient, api: MagicMock) -> None:
    api.list_namespaced_service.return_value = SimpleNamespace(items=[
        _svc("core-upf-gtpu", "LoadBalancer", None),
        _svc("core-amf-ngap", "LoadBalancer", []),
        _svc("core-amf-ok", "LoadBalancer", [SimpleNamespace(ip="172.30.11.10")]),
        _svc("core-nrf-sbi", "ClusterIP", None),
    ])

    assert k8s.get_services_without_external_ip("ns") == ["core-amf-ngap", "core-upf-gtpu"]
