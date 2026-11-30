"""Validación de arranque de ``Settings`` (spec F4 §4.3): si falla, el motor no arranca."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import check_single_process, create_app, startup_sequence

BASE: dict[str, Any] = {
    "JWT_SECRET": "secreto-de-pruebas-no-usar-en-produccion",
    "NODE_IP": "10.20.11.9",
    "EXPOSURE_MODE": "dedicated-ip",
    "EXTERNAL_IP_POOL": "172.30.11.10-172.30.11.29",
    "RAN_DEFAULT_CIDR": "10.99.0.0/24",
    "POD_CIDR": "10.42.0.0/16",
    "SERVICE_CIDR": "10.43.0.0/16",
}


def _settings(**cambios: Any) -> Settings:
    return Settings(_env_file=None, **{**BASE, **cambios})  # type: ignore[call-arg]


def test_settings_dedicated_ip_valid() -> None:
    s = _settings()

    assert s.EXPOSURE_MODE == "dedicated-ip" and s.EXTERNAL_IP_POOL


@pytest.mark.parametrize(
    "cambios",
    [
        {"EXTERNAL_IP_POOL": ""},  # pool vacío
        {"EXTERNAL_IP_POOL": "172.30.11.10"},  # no parseable
        {"EXTERNAL_IP_POOL": "172.30.11.29-172.30.11.10"},  # rango invertido
        {"EXTERNAL_IP_POOL": "10.42.0.10-10.42.0.20"},  # solapa POD_CIDR
        {"EXTERNAL_IP_POOL": "10.43.255.250-10.44.0.5"},  # solapa SERVICE_CIDR
        {"RAN_DEFAULT_CIDR": "10.42.0.0/24"},  # RAN solapa POD_CIDR
        {"RAN_DEFAULT_CIDR": "10.0.0.0/8"},  # RAN contiene ambas redes
        {"RAN_DEFAULT_CIDR": "10.99.0.5/24"},  # bits de host
        {"NODE_IP": "no-es-ip"},  # NODE_IP inválido
        {"NODE_IP": "172.30.11.15"},  # NODE_IP dentro del pool
        {"NODE_IP": "10.99.0.7"},  # NODE_IP dentro de RAN_DEFAULT_CIDR
    ],
)
def test_settings_dedicated_ip_requires_pool(cambios: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        _settings(**cambios)


def test_settings_hostport_does_not_require_pool() -> None:
    s = _settings(EXPOSURE_MODE="hostport", EXTERNAL_IP_POOL="", NODE_IP="10.0.2.15")

    assert s.EXTERNAL_IP_POOL == ""


def test_settings_hostport_still_rejects_overlapping_ran_default() -> None:
    with pytest.raises(ValidationError):
        _settings(EXPOSURE_MODE="hostport", EXTERNAL_IP_POOL="", RAN_DEFAULT_CIDR="10.43.0.0/16")


# ================================================================ F5 — proceso único (A5-6)


class _Espia:
    def __init__(self) -> None:
        self.reconciliado = False

    def reconcile(self) -> None:
        self.reconciliado = True


@pytest.mark.parametrize(
    ("entorno", "argv"),
    [
        ({"WORKERS": "2"}, []),
        ({"WEB_CONCURRENCY": "2"}, []),
        ({"UVICORN_WORKERS": "2"}, []),
        ({}, ["uvicorn", "app.main:app", "--workers", "2"]),
        ({}, ["uvicorn", "app.main:app", "--workers=4"]),
    ],
)
def test_startup_workers_guard(
    monkeypatch: pytest.MonkeyPatch, entorno: dict[str, str], argv: list[str]
) -> None:
    """Cualquier indicio de >1 worker → RuntimeError en el lifespan, antes del Reconciler."""

    for var in ("WORKERS", "WEB_CONCURRENCY", "UVICORN_WORKERS"):
        monkeypatch.delenv(var, raising=False)
    for var, valor in entorno.items():
        monkeypatch.setenv(var, valor)
    settings = _settings()
    espia = _Espia()

    with pytest.raises(RuntimeError, match="único proceso"):
        check_single_process(settings, argv)

    app = create_app(startup=lambda: startup_sequence(settings, espia, argv))
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass  # pragma: no cover — el arranque lanza antes
    assert espia.reconciliado is False  # proceso único se verifica ANTES de reconcile()


@pytest.mark.parametrize(
    ("entorno", "argv"),
    [
        ({}, []),
        ({"WORKERS": "1", "WEB_CONCURRENCY": "1", "UVICORN_WORKERS": "1"}, []),
        ({}, ["uvicorn", "app.main:app", "--workers", "1"]),
        ({}, ["uvicorn", "app.main:app", "--workers=1", "--reload"]),
    ],
)
def test_startup_single_process_ok(
    monkeypatch: pytest.MonkeyPatch, entorno: dict[str, str], argv: list[str]
) -> None:
    for var in ("WORKERS", "WEB_CONCURRENCY", "UVICORN_WORKERS"):
        monkeypatch.delenv(var, raising=False)
    for var, valor in entorno.items():
        monkeypatch.setenv(var, valor)
    espia = _Espia()

    app = create_app(startup=lambda: startup_sequence(_settings(), espia, argv))
    with TestClient(app):
        assert espia.reconciliado is True


@pytest.mark.parametrize(
    "cambios",
    [{"SYSTEM_RESERVE_CPU": "dos"}, {"SYSTEM_RESERVE_MEM": "3GB!"}, {"MAX_CONCURRENT_DEPLOYS": 0}],
)
def test_settings_f5_invalid(cambios: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _settings(**cambios)
