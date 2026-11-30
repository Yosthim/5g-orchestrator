"""Objetos de aislamiento por testbed (doc maestro §7.1–§7.2, spec F4 §4.3).

Constructores puros de objetos ``kubernetes.client``: no hablan con el clúster.
Goldens: ``tests/chart/gate/quota-small.yaml`` y ``tests/chart/gate/np.yaml``.
"""

from kubernetes.client import (
    V1IPBlock,
    V1LabelSelector,
    V1LimitRange,
    V1LimitRangeItem,
    V1LimitRangeSpec,
    V1NetworkPolicy,
    V1NetworkPolicyEgressRule,
    V1NetworkPolicyIngressRule,
    V1NetworkPolicyPeer,
    V1NetworkPolicyPort,
    V1NetworkPolicySpec,
    V1ObjectMeta,
    V1ResourceQuota,
    V1ResourceQuotaSpec,
)

from app.db.models import Flavor

QUOTA_NAME = "testbed-quota"
LIMIT_RANGE_NAME = "testbed-limits"
# Fijos por diseño (doc maestro §7.1), iguales para todo flavor.
QUOTA_MAX_PVCS = "2"
QUOTA_MAX_STORAGE = "5Gi"
LR_DEFAULT_REQUEST = {"cpu": "100m", "memory": "128Mi"}
LR_DEFAULT_LIMIT = {"cpu": "250m", "memory": "256Mi"}

NGAP_PORT = 38412
GTPU_PORT = 2152
DNS_PORT = 53
UPF_SELECTOR = {"app.kubernetes.io/name": "upf"}  # obligación P10 del contrato v1.1


def build_resource_quota(ns: str, flavor: Flavor) -> V1ResourceQuota:
    """ResourceQuota del TOTAL del namespace derivada del flavor (requests = limits)."""

    return V1ResourceQuota(
        api_version="v1",
        kind="ResourceQuota",
        metadata=V1ObjectMeta(name=QUOTA_NAME, namespace=ns),
        spec=V1ResourceQuotaSpec(
            hard={
                "requests.cpu": flavor.cpu,
                "limits.cpu": flavor.cpu,
                "requests.memory": flavor.memory,
                "limits.memory": flavor.memory,
                "pods": str(flavor.max_pods),
                "persistentvolumeclaims": QUOTA_MAX_PVCS,
                "requests.storage": QUOTA_MAX_STORAGE,
            }
        ),
    )


def build_limit_range(ns: str) -> V1LimitRange:
    """Defaults por contenedor para pods que no declaren requests/limits."""

    return V1LimitRange(
        api_version="v1",
        kind="LimitRange",
        metadata=V1ObjectMeta(name=LIMIT_RANGE_NAME, namespace=ns),
        spec=V1LimitRangeSpec(
            limits=[
                V1LimitRangeItem(
                    type="Container",
                    default_request=dict(LR_DEFAULT_REQUEST),
                    default=dict(LR_DEFAULT_LIMIT),
                )
            ]
        ),
    )


def _netpol(ns: str, name: str, step: int, spec: V1NetworkPolicySpec) -> V1NetworkPolicy:
    return V1NetworkPolicy(
        api_version="networking.k8s.io/v1",
        kind="NetworkPolicy",
        metadata=V1ObjectMeta(name=name, namespace=ns, labels={"step": str(step)}),
        spec=spec,
    )


def build_network_policies(
    ns: str, allowed_ran_cidr: str, pod_cidr: str, service_cidr: str, node_ip: str
) -> list[V1NetworkPolicy]:
    """NP-1…NP-5 con ``policyTypes`` explícito en las cinco.

    NP-5 excluye ``NODE_IP/32`` además de las redes del clúster (Q-7).
    """

    todos = V1LabelSelector()
    return [
        _netpol(ns, "default-deny", 1, V1NetworkPolicySpec(
            pod_selector=todos, policy_types=["Ingress", "Egress"],
        )),
        _netpol(ns, "allow-intra-namespace", 2, V1NetworkPolicySpec(
            pod_selector=todos,
            policy_types=["Ingress", "Egress"],
            ingress=[V1NetworkPolicyIngressRule(
                _from=[V1NetworkPolicyPeer(pod_selector=V1LabelSelector())]
            )],
            egress=[V1NetworkPolicyEgressRule(
                to=[V1NetworkPolicyPeer(pod_selector=V1LabelSelector())]
            )],
        )),
        _netpol(ns, "allow-dns", 3, V1NetworkPolicySpec(
            pod_selector=todos,
            policy_types=["Egress"],
            egress=[V1NetworkPolicyEgressRule(
                to=[V1NetworkPolicyPeer(namespace_selector=V1LabelSelector(
                    match_labels={"kubernetes.io/metadata.name": "kube-system"}
                ))],
                ports=[
                    V1NetworkPolicyPort(protocol="UDP", port=DNS_PORT),
                    V1NetworkPolicyPort(protocol="TCP", port=DNS_PORT),
                ],
            )],
        )),
        _netpol(ns, "allow-external-ran", 4, V1NetworkPolicySpec(
            pod_selector=todos,
            policy_types=["Ingress"],
            ingress=[V1NetworkPolicyIngressRule(
                _from=[V1NetworkPolicyPeer(ip_block=V1IPBlock(cidr=allowed_ran_cidr))],
                ports=[
                    V1NetworkPolicyPort(protocol="SCTP", port=NGAP_PORT),
                    V1NetworkPolicyPort(protocol="UDP", port=GTPU_PORT),
                ],
            )],
        )),
        _netpol(ns, "allow-upf-n6-egress", 5, V1NetworkPolicySpec(
            pod_selector=V1LabelSelector(match_labels=dict(UPF_SELECTOR)),
            policy_types=["Egress"],
            egress=[V1NetworkPolicyEgressRule(
                to=[V1NetworkPolicyPeer(ip_block=V1IPBlock(
                    cidr="0.0.0.0/0", _except=[pod_cidr, service_cidr, f"{node_ip}/32"],
                ))],
            )],
        )),
    ]
