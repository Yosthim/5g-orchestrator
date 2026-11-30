"""isolation: constructores puros comparados con los goldens aplicados en el gate F4a."""

from pathlib import Path
from string import Template as Plantilla
from typing import Any

import yaml
from kubernetes.client import ApiClient

from app.db.models import Flavor
from app.orchestration.isolation import (
    build_limit_range,
    build_network_policies,
    build_resource_quota,
)

GATE = Path(__file__).resolve().parents[1] / "chart" / "gate"
NS = "tb-1-abcd1234"
VARS = {
    "ALLOWED_RAN_CIDR": "10.99.0.0/24",
    "POD_CIDR": "10.42.0.0/16",
    "SERVICE_CIDR": "10.43.0.0/16",
    "NODE_IP": "10.20.11.9",
}
SMALL = Flavor(id="small", cpu="2", memory="4Gi", max_pods=15)


def _golden(nombre: str, variables: dict[str, str] | None = None) -> list[dict[str, Any]]:
    texto = (GATE / nombre).read_text(encoding="utf-8")
    if variables:
        texto = Plantilla(texto).substitute(variables)
    docs = [d for d in yaml.safe_load_all(texto) if d]
    for d in docs:  # el golden se aplica con -n <ns>; el motor fija metadata.namespace
        d["metadata"]["namespace"] = NS
    return docs


def _serializar(obj: Any) -> dict[str, Any]:
    return ApiClient().sanitize_for_serialization(obj)


def test_quota_object_from_flavor() -> None:
    quota, _ = _golden("quota-small.yaml")

    assert _serializar(build_resource_quota(NS, SMALL)) == quota


def test_quota_follows_flavor() -> None:
    medium = Flavor(id="medium", cpu="4", memory="8Gi", max_pods=20)

    hard = build_resource_quota(NS, medium).spec.hard

    assert hard == {
        "requests.cpu": "4", "limits.cpu": "4",
        "requests.memory": "8Gi", "limits.memory": "8Gi",
        "pods": "20", "persistentvolumeclaims": "2", "requests.storage": "5Gi",
    }


def test_limitrange_defaults() -> None:
    _, limit_range = _golden("quota-small.yaml")

    assert _serializar(build_limit_range(NS)) == limit_range


def test_netpols_np1_to_np5() -> None:
    golden = _golden("np.yaml", VARS)

    policies = build_network_policies(
        NS, VARS["ALLOWED_RAN_CIDR"], VARS["POD_CIDR"], VARS["SERVICE_CIDR"], VARS["NODE_IP"]
    )

    assert [p.metadata.name for p in policies] == [
        "default-deny", "allow-intra-namespace", "allow-dns",
        "allow-external-ran", "allow-upf-n6-egress",
    ]
    assert all(p.spec.policy_types for p in policies)
    assert [_serializar(p) for p in policies] == golden


def test_netpols_np4_uses_allowed_cidr() -> None:
    policies = build_network_policies(
        NS, "172.16.5.0/24", "10.42.0.0/16", "10.43.0.0/16", "1.2.3.4"
    )

    np4 = _serializar(policies[3])["spec"]["ingress"][0]
    assert np4["from"] == [{"ipBlock": {"cidr": "172.16.5.0/24"}}]
    assert np4["ports"] == [{"protocol": "SCTP", "port": 38412}, {"protocol": "UDP", "port": 2152}]


def test_netpols_np5_excludes_node_ip() -> None:
    policies = build_network_policies(
        NS, "10.99.0.0/24", "10.42.0.0/16", "10.43.0.0/16", "10.20.11.9"
    )

    np5 = _serializar(policies[4])["spec"]
    assert np5["podSelector"] == {"matchLabels": {"app.kubernetes.io/name": "upf"}}
    assert np5["egress"][0]["to"][0]["ipBlock"] == {
        "cidr": "0.0.0.0/0",
        "except": ["10.42.0.0/16", "10.43.0.0/16", "10.20.11.9/32"],
    }
