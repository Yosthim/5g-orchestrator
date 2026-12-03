"""Fixtures de los escenarios E2E (spec-fase-6 §4). Aquí no hay fakes: todo es el slice.

Las precondiciones que faltan terminan en ``skip`` con el motivo y cómo resolverlo.
"""

import contextlib
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from tests.integration import e2e_lib as lib
from tests.integration.e2e_lib import (  # noqa: F401  (nombres de la spec §4)
    Auth,
    Heartbeat,
    K8sHandles,
    RanHandle,
    deploy_ueransim,
    redact,
    wait_for_state,
)

TINY_SQL = (
    "INSERT INTO flavors (id, cpu, memory, max_pods, is_active) "
    "VALUES ('tiny', '1', '2Gi', 15, 1);"
)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Redacta K/OPc en trazas y salida capturada: la salida de pytest es evidencia."""

    outcome = yield
    report = outcome.get_result()
    if report.failed and report.longrepr is not None:
        report.longrepr = redact(str(report.longrepr))
    report.sections = [(titulo, redact(texto)) for titulo, texto in report.sections]


@pytest.fixture(scope="session")
def e2e_cfg() -> lib.E2EConfig:
    return lib.E2EConfig()


@pytest.fixture(scope="session")
def e2e_env(e2e_cfg: lib.E2EConfig) -> lib.E2EConfig:
    problemas = lib.check_environment(e2e_cfg)
    if problemas:
        pytest.skip("entorno E2E no disponible: " + " | ".join(problemas))
    return e2e_cfg


@pytest.fixture(scope="session")
def motor_settings(e2e_env: lib.E2EConfig):
    return lib.load_motor_settings()


@pytest.fixture(scope="session")
def api(e2e_env: lib.E2EConfig) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=e2e_env.E2E_API_URL, timeout=lib.API_TIMEOUT_S) as client:
        yield client


@pytest.fixture(scope="session")
def k8s(e2e_env: lib.E2EConfig) -> K8sHandles:
    return lib.build_k8s_handles(e2e_env.E2E_KUBECONFIG)


@pytest.fixture
def two_users(api: httpx.Client, e2e_env: lib.E2EConfig) -> tuple[Auth, Auth]:
    """Registra si no existen y hace login (por escenario: el token dura 1 h, R-3)."""

    usuarios = tuple(
        lib.ensure_user(api, email, e2e_env.E2E_PASSWORD)
        for email in (e2e_env.E2E_USER1_EMAIL, e2e_env.E2E_USER2_EMAIL)
    )
    for auth in usuarios:
        vivos = lib.live_testbeds(api, auth)
        if vivos:
            pytest.skip(f"{auth.email} tiene testbeds sin terminar: {[t['id'] for t in vivos]}")
    return usuarios  # type: ignore[return-value]


@pytest.fixture
def clean_slate(e2e_env: lib.E2EConfig, k8s: K8sHandles) -> None:
    """Sin testbeds no terminados ni namespaces de prueba (E2E-4 calcula N; E2E-5, la IP)."""

    restos = lib.leftovers(e2e_env.db_path, lib.list_namespaces(k8s))
    if restos:
        pytest.skip("limpia antes de correr: " + "; ".join(restos))


@pytest.fixture
def quota_env(api: httpx.Client, e2e_env: lib.E2EConfig, k8s: K8sHandles, motor_settings) -> None:
    """Precondiciones de la sesión aparte de E2E-3 (spec-fase-6 §0 #7)."""

    problemas = []
    auth = lib.ensure_user(api, e2e_env.E2E_USER1_EMAIL, e2e_env.E2E_PASSWORD)
    flavors = {f["id"]: f for f in lib.api_json(api, auth, "GET", "/flavors", 200)}
    tiny = flavors.get("tiny")
    if tiny is None or (tiny["cpu"], tiny["memory"], tiny["max_pods"]) != ("1", "2Gi", 15):
        problemas.append(f"falta el flavor 'tiny' (1 / 2Gi / 15). En la DB del motor: {TINY_SQL}")
    if motor_settings.HELM_TIMEOUT != 120:
        problemas.append("pon HELM_TIMEOUT=120 en .env y reinicia el motor")
    if not problemas:
        cabe = lib.admission_n(
            k8s.motor.get_cluster_allocatable(),
            (motor_settings.SYSTEM_RESERVE_CPU, motor_settings.SYSTEM_RESERVE_MEM),
            ("3", "6Gi"),  # small + tiny
            (Decimal(0), 0),
        )
        if cabe < 1:
            problemas.append("el clúster no tiene capacidad para un testbed small + uno tiny")
    if problemas:
        pytest.skip("sesión E2E-3 no preparada: " + " | ".join(problemas))


@pytest.fixture(scope="session")
def heartbeat(k8s: K8sHandles) -> Iterator[Heartbeat]:
    latido = Heartbeat(k8s)
    try:
        latido.start()
    except Exception as exc:
        with contextlib.suppress(Exception):
            latido.stop()
        pytest.skip(f"no se pudo arrancar el pod de latido: {redact(str(exc))}")
    yield latido
    latido.stop()


@pytest.fixture(scope="session")
def evidence_root(e2e_cfg: lib.E2EConfig) -> Path:
    return e2e_cfg.evidence_root()


@pytest.fixture
def evidence(evidence_root: Path, request: pytest.FixtureRequest) -> Path:
    return evidence_root / request.node.name


@pytest.fixture(autouse=True)
def heartbeat_validity(request: pytest.FixtureRequest) -> Iterator[None]:
    """Toda corrida contra el slice lleva latido: un hueco > 3000 ms la invalida."""

    if "api" not in request.fixturenames:  # E2E-6: skip documental, sin entorno
        yield
        return
    latido: Heartbeat = request.getfixturevalue("heartbeat")
    carpeta: Path = request.getfixturevalue("evidence")
    marca = latido.mark()
    yield
    try:
        pod_ms, local_ms = latido.gaps_since(marca)
    except Exception as exc:
        pytest.fail(f"CORRIDA INVÁLIDA: no se pudo leer el latido ({redact(str(exc))}); repetir")
    resumen = f"latido: hueco máximo pod={pod_ms:.0f} ms local={local_ms:.0f} ms (umbral 3000)"
    lib.save_artifact(carpeta, "latido.txt", resumen + "\n")
    if max(pod_ms, local_ms) > lib.MAX_GAP_MS:
        pytest.fail(f"CORRIDA INVÁLIDA: {resumen}; repetir")
