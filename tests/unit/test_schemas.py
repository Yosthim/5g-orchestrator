"""Validación de ``TestbedCreate``/``NetworkConfig`` vía API (422 con formato unificado)."""

import copy
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import build_payload

K = "465B5CE8B199B49FAA5F0A2EE238A6BC"
OPC = "E8ED289DEBA952E4283B54E88E6183CA"


def _post(client: TestClient, headers: dict[str, str], body: dict[str, Any]) -> Any:
    return client.post("/testbeds", json=body, headers=headers)


def _con_cfg(**cambios: Any) -> dict[str, Any]:
    body = copy.deepcopy(build_payload())
    body["network_config"].update(cambios)
    return body


def _assert_422(resp: Any, code: str = "VALIDATION_ERROR") -> None:
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == code
    assert isinstance(body["detail"], str)


@pytest.mark.parametrize(
    "cambios",
    [{"mcc": "99"}, {"mcc": "9999"}, {"mnc": "7"}, {"mnc": "7000"}, {"mcc": "abc"}],
)
def test_schema_invalid_mcc_mnc_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], cambios: dict[str, str]
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(**cambios)))


def test_schema_imsi_plmn_mismatch_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    body = _con_cfg(subscribers=[{"imsi": "716010000000001"}])
    _assert_422(_post(recording_client, rec_auth_headers, body))


@pytest.mark.parametrize(
    "sub",
    [
        {"imsi": "999700000000001", "k": "XYZ", "opc": OPC},
        {"imsi": "999700000000001", "k": K[:-1], "opc": OPC},
        {"imsi": "999700000000001", "k": "G" * 32, "opc": OPC},
    ],
)
def test_schema_k_opc_format_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], sub: dict[str, str]
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(subscribers=[sub])))


@pytest.mark.parametrize(
    "sub",
    [{"imsi": "999700000000001", "k": K}, {"imsi": "999700000000001", "opc": OPC}],
)
def test_schema_partial_keys_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], sub: dict[str, str]
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(subscribers=[sub])))


def test_schema_422_does_not_echo_keys(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    sub = {"imsi": "999700000000001", "k": K}
    resp = _post(recording_client, rec_auth_headers, _con_cfg(subscribers=[sub]))

    assert K not in resp.text


def test_schema_max_subscribers_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    subs = [{"imsi": f"99970{i:010d}"} for i in range(1, 12)]
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(subscribers=subs)))


@pytest.mark.parametrize("name", ["ab", "Mayus", "con_guion_bajo", "x" * 31, ""])
def test_schema_bad_name_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], name: str
) -> None:
    body = build_payload(name=name)
    _assert_422(_post(recording_client, rec_auth_headers, body))


@pytest.mark.parametrize("subnet", ["no-es-cidr", "10.45.0.0", "fd00::/64"])
def test_schema_bad_ue_subnet_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], subnet: str
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(ue_subnet=subnet)))


def test_schema_ue_subnet_host_bits_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(ue_subnet="10.45.0.1/16")))


@pytest.mark.parametrize("subnet", ["10.42.0.0/16", "10.43.0.0/24", "10.0.0.0/8"])
def test_schema_ue_subnet_overlaps_cluster_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], subnet: str
) -> None:
    resp = _post(recording_client, rec_auth_headers, _con_cfg(ue_subnet=subnet))

    _assert_422(resp, "INVALID_NETWORK_CONFIG")


def test_schema_duplicate_imsi_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    subs = [{"imsi": "999700000000001"}, {"imsi": "999700000000001"}]
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(subscribers=subs)))


@pytest.mark.parametrize("sd", ["1", "GGGGGG", "0000001"])
def test_schema_sd_format_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], sd: str
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(slices=[{"sst": 1, "sd": sd}])))


def test_schema_sst_range_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(slices=[{"sst": 0}])))


# ------------------------------------------------------------- F4: allowed_ran_cidr


@pytest.mark.parametrize("cidr", ["no-es-cidr", "192.168.1.0", "fd00::/64", "300.1.1.0/24"])
def test_schema_bad_allowed_cidr_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], cidr: str
) -> None:
    _assert_422(_post(recording_client, rec_auth_headers, _con_cfg(allowed_ran_cidr=cidr)))


def test_schema_allowed_cidr_host_bits_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    body = _con_cfg(allowed_ran_cidr="192.168.1.5/24")

    _assert_422(_post(recording_client, rec_auth_headers, body))


@pytest.mark.parametrize(
    "cidr", ["10.42.1.0/24", "10.43.0.0/16", "10.0.0.0/8", "0.0.0.0/0"]
)
def test_schema_allowed_cidr_overlaps_cluster_422(
    recording_client: TestClient, rec_auth_headers: dict[str, str], recorder: Any, cidr: str
) -> None:
    resp = _post(recording_client, rec_auth_headers, _con_cfg(allowed_ran_cidr=cidr))

    _assert_422(resp, "INVALID_NETWORK_CONFIG")
    assert recorder.deploys == []


def test_schema_allowed_cidr_valid_is_echoed(
    recording_client: TestClient, rec_auth_headers: dict[str, str]
) -> None:
    resp = _post(recording_client, rec_auth_headers, _con_cfg(allowed_ran_cidr="10.99.0.0/24"))
    assert resp.status_code == 202

    detail = recording_client.get(f"/testbeds/{resp.json()['id']}", headers=rec_auth_headers)

    assert detail.json()["network_config"]["allowed_ran_cidr"] == "10.99.0.0/24"
