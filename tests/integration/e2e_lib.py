"""Helpers compartidos por los escenarios E2E y por ``scripts/`` (spec-fase-6 §4).

La parte pura (redacción, parseo, cálculo) se prueba sin clúster en
``tests/unit/test_e2e_helpers.py``. El cliente oficial de Kubernetes se importa en
diferido: solo lo usan las funciones que hablan con el slice (spec-fase-6 §0 #1).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from app.core.config import Settings
from app.orchestration.endpoints import IPAllocator
from app.orchestration.k8s_client import K8sClient, parse_k8s_quantity
from app.services.admission import format_cpu, format_memory

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"
GEN_UERANSIM = REPO_ROOT / "tests" / "chart" / "gate" / "gen_ueransim.py"
SONDA = Path(__file__).resolve().parent / "sonda.py"

RAN_POOL = "ran-emu"
GNB_A, GNB_B = "10.99.0.10", "10.99.0.20"
PROBE_IMAGE = "docker.io/library/python:3.12-alpine"
NAMESPACE_PREFIXES = ("tb-", "ran-", "e2e-")
HEARTBEAT_NS = "e2e-latido"
MAX_GAP_MS = 3000
API_TIMEOUT_S = 30
K8S_TIMEOUT_S = 30

LOG_NG_SETUP = "NG Setup procedure is successful"
LOG_REGISTRATION = "Initial Registration is successful"
LOG_PDU = "PDU Session establishment is successful"
LOG_TUN = "TUN interface[uesimtun0"


def utf8_console() -> None:
    """La consola de Windows (cp1252) no codifica ``→``: los scripts escriben en UTF-8."""

    for flujo in (sys.stdout, sys.stderr):
        if hasattr(flujo, "reconfigure"):
            flujo.reconfigure(encoding="utf-8", errors="replace")


# ================================================================ configuración


class E2EConfig(BaseSettings):
    """Variables ``E2E_*`` (bloque F6 de ``.env.example``). El entorno gana sobre ``.env``."""

    E2E_API_URL: str = ""
    E2E_KUBECONFIG: str = ""
    E2E_DB_PATH: str = ""
    E2E_USER1_EMAIL: str = ""
    E2E_USER2_EMAIL: str = ""
    E2E_PASSWORD: str = ""
    E2E_TEMPLATE_ID: int = 1
    E2E_EVIDENCE_DIR: str = ""

    model_config = SettingsConfigDict(env_file=str(ENV_FILE), extra="ignore")

    def missing(self) -> list[str]:
        obligatorias = (
            "E2E_API_URL", "E2E_KUBECONFIG", "E2E_DB_PATH",
            "E2E_USER1_EMAIL", "E2E_USER2_EMAIL", "E2E_PASSWORD",
        )
        return [n for n in obligatorias if not getattr(self, n)]

    @property
    def db_path(self) -> Path:
        ruta = Path(self.E2E_DB_PATH)
        return ruta if ruta.is_absolute() else REPO_ROOT / ruta

    def evidence_root(self) -> Path:
        if self.E2E_EVIDENCE_DIR:
            ruta = Path(self.E2E_EVIDENCE_DIR)
            return ruta if ruta.is_absolute() else REPO_ROOT / ruta
        return REPO_ROOT / "results" / f"e2e-{datetime.now():%Y%m%d-%H%M%S}"


class _MotorEnvFile(Settings):
    """``Settings`` leídas SOLO del archivo ``.env``, ignorando las variables de entorno.

    ``tests/conftest.py`` fija ``NODE_IP``/``JWT_SECRET`` en el entorno (y también aplica
    a ``tests/integration/``): con la precedencia normal de pydantic-settings taparían los
    valores con los que arrancó el motor.
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, dotenv_settings


def load_motor_settings(env_file: Path | str = ENV_FILE) -> Settings:
    """Config del motor tal como está en su ``.env`` (sin ``get_settings()`` ni su caché)."""

    if not Path(env_file).is_file():
        raise FileNotFoundError(f"no existe el archivo de configuración del motor: {env_file}")
    return _MotorEnvFile(_env_file=str(env_file))  # type: ignore[call-arg]


# ================================================================ redacción de claves

REDACTED = "<redactado>"
_SECRETS: set[str] = set()
_SECRET_CONTEXT = re.compile(
    r"""(?ix)
    ((?:(?<![\w-])|(?<=\\n))(?:k|opc|op|key)(?![\w-])   # nombre del campo
     \\?["']?\s*[:=]\s*\\?["']?)                        # separador (JSON, YAML, k=…)
    [0-9a-f]{32}(?![0-9a-f])
    """
)


def register_secret(*values: str | None) -> None:
    """Anota claves K/OPc generadas o recibidas para taparlas donde aparezcan."""

    _SECRETS.update(v for v in values if v)


def redact(text: str) -> str:
    """Sustituye K/OPc por ``<redactado>``: claves registradas y valores en campos de clave."""

    for secreto in _SECRETS:
        text = re.sub(re.escape(secreto), REDACTED, text, flags=re.IGNORECASE)
    return _SECRET_CONTEXT.sub(lambda m: m.group(1) + REDACTED, text)


def save_artifact(directory: Path, name: str, content: Any) -> Path:
    """Única vía de escritura de evidencia: todo pasa por :func:`redact`."""

    if not isinstance(content, str):
        content = json.dumps(content, indent=2, ensure_ascii=False, default=str)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(redact(content), encoding="utf-8")
    return path


def append_artifact(directory: Path, name: str, line: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / name).open("a", encoding="utf-8") as fh:
        fh.write(redact(line).rstrip("\n") + "\n")


# ================================================================ API del motor


@dataclass
class Auth:
    email: str
    password: str = field(repr=False)
    user_id: int = 0
    headers: dict[str, str] = field(default_factory=dict, repr=False)


def login(api: httpx.Client, auth: Auth) -> Auth:
    resp = api.post("/auth/login", data={"username": auth.email, "password": auth.password})
    if resp.status_code != 200:
        raise AssertionError(f"login de {auth.email} falló: {resp.status_code} {resp.text}")
    auth.headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return auth


def ensure_user(api: httpx.Client, email: str, password: str) -> Auth:
    """Registra el usuario si no existe, hace login y completa su ``user_id``."""

    resp = api.post("/auth/register", json={"email": email, "password": password})
    if resp.status_code not in (201, 409):
        raise AssertionError(f"registro de {email} falló: {resp.status_code} {resp.text}")
    auth = login(api, Auth(email=email, password=password))
    auth.user_id = api_json(api, auth, "GET", "/users/me", 200)["id"]
    return auth


def api_request(
    api: httpx.Client, auth: Auth, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """Petición autenticada; ante un 401 (token vencido) renueva el login una vez (R-3)."""

    resp = api.request(method, url, headers=auth.headers, **kwargs)
    if resp.status_code == 401:
        login(api, auth)
        resp = api.request(method, url, headers=auth.headers, **kwargs)
    return resp


def api_json(
    api: httpx.Client, auth: Auth, method: str, url: str, expected: int, **kwargs: Any
) -> Any:
    resp = api_request(api, auth, method, url, **kwargs)
    if resp.status_code != expected:
        raise AssertionError(
            redact(f"{method} {url}: esperaba {expected}, llegó {resp.status_code} {resp.text}")
        )
    return resp.json()


def list_testbeds(api: httpx.Client, auth: Auth) -> list[dict[str, Any]]:
    return api_json(api, auth, "GET", "/testbeds", 200)


def live_testbeds(api: httpx.Client, auth: Auth) -> list[dict[str, Any]]:
    return [t for t in list_testbeds(api, auth) if t["state"] != "TERMINATED"]


def get_detail(api: httpx.Client, auth: Auth, tb_id: str) -> dict[str, Any]:
    return api_json(api, auth, "GET", f"/testbeds/{tb_id}", 200)


def wait_for_state(
    api: httpx.Client,
    auth: Auth,
    tb_id: str,
    state: str,
    timeout_s: float = 600,
    poll_s: float = 1.0,
    on_poll: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Sondea el testbed hasta ``state`` y devuelve su detalle.

    Corta enseguida si cae en ``ERROR``/``TERMINATED`` sin ser el estado esperado.
    Los cortes de transporte (túnel) se reintentan hasta agotar el timeout.
    """

    fin = time.monotonic() + timeout_s
    ultimo = "sin respuesta"
    while True:
        try:
            detail = get_detail(api, auth, tb_id)
        except httpx.TransportError as exc:
            ultimo = f"sin respuesta ({type(exc).__name__})"
        else:
            ultimo = detail["state"]
            if on_poll:
                on_poll(detail)
            if ultimo == state:
                return detail
            if ultimo in ("ERROR", "TERMINATED"):
                raise AssertionError(redact(
                    f"testbed {tb_id}: esperaba {state} y quedó en {ultimo}: "
                    f"{detail.get('state_reason')}"
                ))
        if time.monotonic() >= fin:
            raise AssertionError(
                f"testbed {tb_id}: no llegó a {state} en {timeout_s:.0f} s (último: {ultimo})"
            )
        time.sleep(poll_s)


# ================================================================ payloads y suscriptores


def new_key_pair() -> tuple[str, str]:
    k, opc = secrets.token_hex(16).upper(), secrets.token_hex(16).upper()
    register_secret(k, opc)
    return k, opc


@dataclass
class TestbedRequest:
    """Cuerpo del ``POST /testbeds`` y claves conocidas por el cliente."""

    __test__ = False

    body: dict[str, Any] = field(repr=False)
    keys: dict[str, tuple[str, str]] = field(repr=False)
    keyless_imsis: list[str]


def build_testbed_request(
    name: str,
    template_id: int,
    *,
    flavor_id: str = "small",
    allowed_ran_cidr: str = "10.99.0.0/24",
    keyless: int = 1,
) -> TestbedRequest:
    """PLMN 999/70: un suscriptor con claves aleatorias y ``keyless`` sin claves."""

    k, opc = new_key_pair()
    primero = "999700000000001"
    sin_claves = [f"99970000000000{i}" for i in range(2, 2 + keyless)]
    body = {
        "name": name,
        "template_id": template_id,
        "flavor_id": flavor_id,
        "network_config": {
            "mcc": "999",
            "mnc": "70",
            "tac": 1,
            "slices": [{"sst": 1, "sd": "000001"}, {"sst": 1}],
            "dnn": "internet",
            "ue_subnet": "10.45.0.0/16",
            "allowed_ran_cidr": allowed_ran_cidr,
            "subscribers": [{"imsi": primero, "k": k, "opc": opc}]
            + [{"imsi": i} for i in sin_claves],
        },
    }
    return TestbedRequest(body=body, keys={primero: (k, opc)}, keyless_imsis=sin_claves)


def absorb_generated_keys(request: TestbedRequest, accepted: dict[str, Any]) -> None:
    """Incorpora las K/OPc del ``202`` (``generated: true``) y las registra para redactar."""

    for sub in accepted.get("subscribers", []):
        register_secret(sub["k"], sub["opc"])
        request.keys[sub["imsi"]] = (sub["k"], sub["opc"])


def short_id() -> str:
    return f"{datetime.now():%H%M%S}{secrets.token_hex(2)}"


# ================================================================ UERANSIM


def ran_values(
    conn_info: dict[str, Any], detail: dict[str, Any], keys: dict[str, tuple[str, str]]
) -> dict[str, Any]:
    """Values para ``gen_ueransim.py`` armados con connection-info + GET + claves conocidas."""

    subs = []
    for sub in conn_info["subscribers"]:
        if sub["imsi"] not in keys:
            raise ValueError(f"no hay claves conocidas para el IMSI {sub['imsi']}")
        k, opc = keys[sub["imsi"]]
        subs.append({"imsi": sub["imsi"], "k": k, "opc": opc})
    return {
        "global": {
            "plmn": conn_info["plmn"],
            "tac": conn_info["tac"],
            "slices": conn_info["slices"],
            "dnn": conn_info["dnn"],
            "ueSubnet": detail["network_config"]["ue_subnet"],
            "exposure": {"mode": "dedicated-ip", "address": conn_info["amf_ngap"]["host"]},
        },
        "subscribers": subs,
    }


def render_ueransim(
    values: dict[str, Any], *, ns: str, gnb_ip: str, ip_pool: str = RAN_POOL
) -> list[dict[str, Any]]:
    """Ejecuta el ``gen_ueransim.py`` del gate (sin modificarlo) y devuelve los manifiestos."""

    with tempfile.TemporaryDirectory() as tmp:  # los values llevan K/OPc: se borran al salir
        ruta = Path(tmp) / "values.yaml"
        ruta.write_text(yaml.safe_dump(values), encoding="utf-8")
        orden = [
            sys.executable, str(GEN_UERANSIM), str(ruta),
            "--namespace", ns, "--ip-pool", ip_pool, "--gnb-ip", gnb_ip,
        ]
        proc = subprocess.run(
            orden, capture_output=True, encoding="utf-8", timeout=60,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    if proc.returncode != 0:
        raise AssertionError(redact(f"gen_ueransim.py falló: {proc.stderr}"))
    return [d for d in yaml.safe_load_all(proc.stdout) if d]


def gnb_only_docs(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Solo el Namespace y los objetos del gNB (pruebas negativas de NG Setup)."""

    return [d for d in docs if d["kind"] == "Namespace" or d["metadata"]["name"] == "gnb"]


@dataclass
class RanHandle:
    ns: str
    gnb_ip: str
    ue_by_imsi: dict[str, str]  # imsi → nombre del Deployment (ue1, ue2…)
    docs: list[dict[str, Any]] = field(default_factory=list, repr=False)


# ================================================================ Kubernetes


@dataclass
class K8sHandles:
    motor: K8sClient  # lecturas que el motor ya implementa
    core: Any
    apps: Any
    custom: Any
    api_client: Any
    kubeconfig: str

    def new_api_client(self) -> Any:
        from kubernetes import config

        return config.new_client_from_config(config_file=self.kubeconfig)


def build_k8s_handles(kubeconfig: str) -> K8sHandles:
    from kubernetes import client, config

    api_client = config.new_client_from_config(config_file=kubeconfig)
    return K8sHandles(
        motor=K8sClient(kubeconfig),
        core=client.CoreV1Api(api_client),
        apps=client.AppsV1Api(api_client),
        custom=client.CustomObjectsApi(api_client),
        api_client=api_client,
        kubeconfig=kubeconfig,
    )


def wait_until(
    condition: Callable[[], Any], timeout_s: float, what: str, poll_s: float = 2.0
) -> Any:
    """Espera a que ``condition()`` devuelva algo verdadero; ``AssertionError`` si no."""

    fin = time.monotonic() + timeout_s
    while True:
        valor = condition()
        if valor:
            return valor
        if time.monotonic() >= fin:
            raise AssertionError(f"tiempo agotado ({timeout_s:.0f} s) esperando: {what}")
        time.sleep(poll_s)


def apply_docs(k8s: K8sHandles, docs: list[dict[str, Any]]) -> None:
    from kubernetes import utils

    utils.create_from_yaml(k8s.api_client, yaml_objects=docs)


def list_namespaces(k8s: K8sHandles) -> list[str]:
    return [n.metadata.name for n in k8s.core.list_namespace(_request_timeout=K8S_TIMEOUT_S).items]


def delete_namespace(k8s: K8sHandles, name: str, timeout_s: float = 180) -> None:
    """Borra el namespace y espera a que desaparezca (libera las IPs fijas de Calico)."""

    k8s.motor.delete_namespace(name)
    wait_until(
        lambda: not k8s.motor.namespace_exists(name), timeout_s, f"borrado del namespace {name}"
    )


def wait_deployments(
    k8s: K8sHandles, ns: str, names: Iterable[str], timeout_s: float = 180
) -> None:
    for name in names:
        wait_until(
            lambda n=name: (
                k8s.apps.read_namespaced_deployment(
                    n, ns, _request_timeout=K8S_TIMEOUT_S
                ).status.available_replicas
                or 0
            ) >= 1,
            timeout_s,
            f"deployment {ns}/{name} disponible",
        )


def deploy_ueransim(
    k8s: K8sHandles,
    testbed_values: dict[str, Any],
    *,
    ns: str,
    gnb_ip: str,
    ip_pool: str = RAN_POOL,
    ue_keys: dict[str, tuple[str, str]] | None = None,
) -> RanHandle:
    """Despliega gNB + un UE por suscriptor en ``ns`` y espera a que estén disponibles.

    ``ue_keys`` sustituye las K/OPc de los suscriptores indicados (p. ej. las del ``202``).
    El namespace lo borra quien llama (registrarlo en :class:`Cleanup` ANTES de llamar).
    """

    values = dict(testbed_values)
    subs = [dict(s) for s in values["subscribers"]]
    for sub in subs:
        if ue_keys and sub["imsi"] in ue_keys:
            sub["k"], sub["opc"] = ue_keys[sub["imsi"]]
        register_secret(sub.get("k"), sub.get("opc"))
    values["subscribers"] = subs
    docs = render_ueransim(values, ns=ns, gnb_ip=gnb_ip, ip_pool=ip_pool)
    apply_docs(k8s, docs)
    ue_by_imsi = {s["imsi"]: f"ue{i}" for i, s in enumerate(subs, 1)}
    wait_deployments(k8s, ns, ["gnb", *ue_by_imsi.values()])
    return RanHandle(ns=ns, gnb_ip=gnb_ip, ue_by_imsi=ue_by_imsi, docs=docs)


def find_pod(k8s: K8sHandles, ns: str, selector: str) -> Any | None:
    """Primer pod vivo (no en borrado) que cumple el selector."""

    pods = k8s.core.list_namespaced_pod(
        ns, label_selector=selector, _request_timeout=K8S_TIMEOUT_S
    ).items
    vivos = [p for p in pods if p.metadata.deletion_timestamp is None]
    return vivos[0] if vivos else None


def testbed_selector(cnf: str, release: str = "core") -> str:
    return f"app.kubernetes.io/name={cnf},app.kubernetes.io/instance={release}"


def ran_selector(name: str) -> str:
    return f"app.kubernetes.io/name={name}"


def pod_logs(k8s: K8sHandles, ns: str, selector: str, since_seconds: int | None = None) -> str:
    from kubernetes.client.rest import ApiException

    pod = find_pod(k8s, ns, selector)
    if pod is None:
        return ""
    kwargs: dict[str, Any] = {"container": pod.spec.containers[0].name}
    if since_seconds:
        kwargs["since_seconds"] = since_seconds
    try:
        resp = k8s.core.read_namespaced_pod_log(
            pod.metadata.name, ns, _preload_content=False,
            _request_timeout=K8S_TIMEOUT_S, **kwargs,
        )
    except ApiException as exc:
        if exc.status in (400, 404):  # contenedor aún sin arrancar
            return ""
        raise
    return strip_ansi(resp.data.decode("utf-8", "replace"))


def wait_log(
    k8s: K8sHandles, ns: str, selector: str, pattern: str, timeout_s: float = 180
) -> str:
    """Espera a que ``pattern`` (texto literal) aparezca en los logs del pod."""

    visto = [""]

    def buscar() -> bool:
        visto[0] = pod_logs(k8s, ns, selector)
        return pattern in visto[0]

    try:
        wait_until(buscar, timeout_s, f"{pattern!r} en los logs de {ns} ({selector})", 3)
    except AssertionError as exc:
        cola = "\n".join(visto[0].splitlines()[-25:])
        raise AssertionError(redact(f"{exc}\n--- últimas líneas ---\n{cola}")) from None
    return visto[0]


def pod_exec(
    k8s: K8sHandles, ns: str, selector: str, command: list[str], timeout_s: int = 60
) -> tuple[int | None, str]:
    """``exec`` en el primer pod del selector; devuelve ``(código, salida combinada)``."""

    from kubernetes import client
    from kubernetes.stream import stream

    pod = find_pod(k8s, ns, selector)
    if pod is None:
        raise AssertionError(f"no hay pod en {ns} con {selector}")
    # ``stream`` parchea el ApiClient mientras dura: uno propio por llamada.
    core = client.CoreV1Api(k8s.new_api_client())
    ws = stream(
        core.connect_get_namespaced_pod_exec, pod.metadata.name, ns,
        container=pod.spec.containers[0].name, command=command,
        stderr=True, stdin=False, stdout=True, tty=False, _preload_content=False,
    )
    try:
        ws.run_forever(timeout=timeout_s)
        salida = ws.read_all()
        try:
            codigo = ws.returncode
        except Exception:  # el contenedor murió antes de informar el estado
            codigo = None
    finally:
        ws.close()
    return codigo, salida


# ================================================================ parseo de logs

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def amf_accepted_ips(log: str) -> list[str]:
    """IPs de origen con las que el AMF aceptó gNBs (evidencia de ausencia de SNAT)."""

    return re.findall(r"gNB-N2 accepted\[([0-9.]+)\]", strip_ansi(log))


def amf_registration_complete(log: str, imsi: str) -> bool:
    return f"[imsi-{imsi}] Registration complete" in strip_ansi(log)


def ping_loss(output: str) -> float | None:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)% packet loss", output)
    return float(m.group(1)) if m else None


def tun_ip(ip_br_output: str, ue_subnet: str) -> str:
    """IP de ``uesimtun0`` (salida de ``ip -br addr``), verificada dentro de ``ue_subnet``."""

    for linea in ip_br_output.splitlines():
        partes = linea.split()
        if len(partes) >= 3 and partes[0].startswith("uesimtun0"):
            ip = partes[2].split("/")[0]
            if ipaddress.ip_address(ip) not in ipaddress.ip_network(ue_subnet):
                raise AssertionError(f"la IP {ip} de uesimtun0 está fuera de {ue_subnet}")
            return ip
    raise AssertionError(f"no hay IP en uesimtun0: {ip_br_output!r}")


def ue_ping(k8s: K8sHandles, ns: str, ue: str, target: str, count: int = 4) -> tuple[float, str]:
    """Ping por el túnel del UE; devuelve ``(% de pérdida, salida)``."""

    _, salida = pod_exec(
        k8s, ns, ran_selector(ue),
        ["ping", "-I", "uesimtun0", "-c", str(count), "-W", "3", target],
    )
    perdida = ping_loss(salida)
    return (100.0 if perdida is None else perdida), salida


def verify_ue_attached(
    k8s: K8sHandles, ran: RanHandle, ue: str, ue_subnet: str, timeout_s: float = 180
) -> str:
    """Registro, sesión PDU, ``uesimtun0`` y ping al gateway del UPF. Devuelve la IP del UE."""

    for patron in (LOG_REGISTRATION, LOG_PDU, LOG_TUN):
        wait_log(k8s, ran.ns, ran_selector(ue), patron, timeout_s)
    _, salida = pod_exec(k8s, ran.ns, ran_selector(ue), ["ip", "-br", "addr", "show", "uesimtun0"])
    ip = tun_ip(salida, ue_subnet)
    gateway = str(ipaddress.ip_network(ue_subnet).network_address + 1)
    perdida, salida = ue_ping(k8s, ran.ns, ue, gateway)
    if perdida != 0:
        raise AssertionError(f"{ran.ns}/{ue}: ping al gateway {gateway} con pérdida:\n{salida}")
    return ip


# ================================================================ aislamiento (E2E-2)

BLOCKED_VERDICT, FAIL_VERDICT, INCONCLUSIVE_VERDICT = "BLOQUEADO", "FALLO", "NO CONCLUYENTE"


@dataclass
class ProbeRow:
    source: str
    target: str
    proto: str
    host: str
    port: int
    results: list[str]
    verdict: str = ""


def classify_probe(output: str) -> str:
    """Primer término de la última línea de ``sonda.py``; cualquier otra cosa es ``ERROR``."""

    lineas = [ln for ln in output.strip().splitlines() if ln.strip()]
    estado = lineas[-1].split()[0] if lineas else ""
    return estado if estado in ("OPEN", "BLOCKED", "REFUSED") else "ERROR"


def judge_rows(rows: list[ProbeRow], pfcp_control_ok: bool) -> list[ProbeRow]:
    """Veredicto por fila. Solo PFCP puede quedar ``NO CONCLUYENTE`` (control sin respuesta).

    Un ``OPEN``/``REFUSED``/``ERROR`` es ``FALLO`` siempre, haya o no control.
    """

    for row in rows:
        if not row.results or any(r != "BLOCKED" for r in row.results):
            row.verdict = FAIL_VERDICT
        elif row.proto == "pfcp" and not pfcp_control_ok:
            row.verdict = INCONCLUSIVE_VERDICT
        else:
            row.verdict = BLOCKED_VERDICT
    return rows


def format_rows(rows: list[ProbeRow]) -> str:
    return "\n".join(
        f"{r.verdict:15s} {r.source:12s} → {r.target:18s} {r.proto:5s} {r.host}:{r.port} "
        f"{r.results}"
        for r in rows
    )


SERVICE_LABELS_FORBIDDEN = ("app.kubernetes.io/instance", "o5gs-contract/exposed")


def probe_pod_manifests(ns: str, name: str, app_name: str) -> list[dict[str, Any]]:
    """ConfigMap con ``sonda.py`` y pod de sonda (20m/32Mi).

    Los Services del chart 1.1.0 seleccionan por ``app.kubernetes.io/instance`` (todos) y
    ``o5gs-contract/exposed`` (NGAP y GTP-U): la sonda no lleva ninguna de las dos, así
    que nunca es endpoint de un Service del testbed. ``name: upf`` sí la mete en NP-5.
    """

    recursos = {"cpu": "20m", "memory": "32Mi"}
    configmap = {
        "apiVersion": "v1", "kind": "ConfigMap",
        "metadata": {"name": "sonda", "namespace": ns},
        "data": {"sonda.py": SONDA.read_text(encoding="utf-8")},
    }
    pod = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {
            "name": name, "namespace": ns,
            "labels": {"app.kubernetes.io/name": app_name, "app.kubernetes.io/part-of": "e2e"},
        },
        "spec": {
            "containers": [{
                "name": "sonda", "image": PROBE_IMAGE, "imagePullPolicy": "IfNotPresent",
                "command": ["sleep", "3600"],
                "resources": {"requests": recursos, "limits": recursos},
                "volumeMounts": [{"name": "t", "mountPath": "/t"}],
            }],
            "volumes": [{"name": "t", "configMap": {"name": "sonda"}}],
            "terminationGracePeriodSeconds": 1,
        },
    }
    return [configmap, pod]


def namespace_manifest(name: str) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name}}


def wait_pod_ready(k8s: K8sHandles, ns: str, name: str, timeout_s: float = 120) -> str:
    """Espera el pod ``Ready`` y devuelve su IP."""

    def listo() -> str | None:
        pod = k8s.core.read_namespaced_pod(name, ns, _request_timeout=K8S_TIMEOUT_S)
        estados = pod.status.container_statuses or []
        return pod.status.pod_ip if estados and all(c.ready for c in estados) else None

    return wait_until(listo, timeout_s, f"pod {ns}/{name} listo")


def endpoint_ips(k8s: K8sHandles, ns: str) -> set[str]:
    ips: set[str] = set()
    for ep in k8s.core.list_namespaced_endpoints(ns, _request_timeout=K8S_TIMEOUT_S).items:
        for subset in ep.subsets or []:
            for addr in (subset.addresses or []) + (subset.not_ready_addresses or []):
                ips.add(addr.ip)
    return ips


def run_probe(k8s: K8sHandles, ns: str, app_name: str, proto: str, host: str, port: int) -> str:
    _, salida = pod_exec(
        k8s, ns, f"app.kubernetes.io/part-of=e2e,app.kubernetes.io/name={app_name}",
        ["python3", "/t/sonda.py", "cli", proto, host, str(port)],
    )
    return classify_probe(salida)


# ================================================================ admisión y salud


def admission_n(
    alloc: tuple[Decimal, int],
    reserve: tuple[str, str],
    flavor: tuple[str, str],
    used: tuple[Decimal, int] = (Decimal(0), 0),
) -> int:
    """N = ⌊(allocatable − reserva − usado) / flavor⌋, mínimo entre CPU y memoria."""

    libre_cpu = Decimal(alloc[0]) - Decimal(parse_k8s_quantity(reserve[0])) - used[0]
    libre_mem = int(alloc[1]) - int(parse_k8s_quantity(reserve[1])) - used[1]
    cpu = Decimal(parse_k8s_quantity(flavor[0]))
    mem = int(parse_k8s_quantity(flavor[1]))
    return max(min(int(libre_cpu // cpu), libre_mem // mem), 0)


def expected_available(
    alloc: tuple[Decimal, int], reserve: tuple[str, str], flavor: tuple[str, str], n: int
) -> dict[str, str]:
    """``capacity.available`` del 409 tras ``n`` testbeds del flavor (formato del motor)."""

    cpu = (
        Decimal(alloc[0]) - Decimal(parse_k8s_quantity(reserve[0]))
        - n * Decimal(parse_k8s_quantity(flavor[0]))
    )
    mem = (
        int(alloc[1]) - int(parse_k8s_quantity(reserve[1]))
        - n * int(parse_k8s_quantity(flavor[1]))
    )
    return {"cpu": format_cpu(cpu), "memory": format_memory(mem)}


def users_needed(total: int, max_per_user: int) -> int:
    """Usuarios (mínimo dos) para pedir ``total`` testbeds sin ``USER_QUOTA_EXCEEDED``."""

    return max(2, math.ceil(total / max_per_user))


def pool_size(settings: Settings) -> int:
    return len(IPAllocator.parse_pool(settings.EXTERNAL_IP_POOL))


@dataclass
class HealthSample:
    t: float
    restart_count: int
    health: str | None
    unhealthy: list[str]


def liveness_cycle_complete(samples: Sequence[HealthSample], base_restarts: int) -> bool:
    """¿``restart_count`` subió y ``health`` pasó por ``DEGRADED`` (AMF) y volvió a ``HEALTHY``?"""

    if not any(s.restart_count > base_restarts for s in samples):
        return False
    degradado = False
    for s in samples:
        if s.health == "DEGRADED" and any("amf" in p for p in s.unhealthy):
            degradado = True
        elif degradado and s.health == "HEALTHY" and s.restart_count > base_restarts:
            return True
    return False


# ================================================================ DB (solo lectura)


def db_query(db_path: Path, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def live_rows(db_path: Path) -> list[tuple[Any, ...]]:
    return db_query(
        db_path, "SELECT id, namespace, state FROM testbeds WHERE state != 'TERMINATED'"
    )


def count_rejections(db_path: Path, user_id: int, flavor_id: str, since: datetime) -> int:
    """Filas de ``admission_rejections`` desde ``since`` (UTC ingenuo, como las guarda el motor)."""

    return db_query(
        db_path,
        "SELECT COUNT(*) FROM admission_rejections "
        "WHERE user_id = ? AND flavor_id = ? AND created_at >= ?",
        (user_id, flavor_id, since.strftime("%Y-%m-%d %H:%M:%S.%f")),
    )[0][0]


# ================================================================ precondiciones


def check_environment(cfg: E2EConfig) -> list[str]:
    """Problemas que impiden correr contra el slice (lista vacía = todo listo)."""

    faltan = cfg.missing()
    if faltan:
        return [f"faltan variables en .env (bloque F6 de .env.example): {', '.join(faltan)}"]
    try:
        settings = load_motor_settings()
    except Exception as exc:
        return [f"no se pudo leer la configuración del motor desde .env: {type(exc).__name__}"]
    problemas: list[str] = []
    if settings.EXPOSURE_MODE != "dedicated-ip":
        problemas.append("el .env del motor no tiene EXPOSURE_MODE=dedicated-ip")
    try:
        with httpx.Client(base_url=cfg.E2E_API_URL, timeout=API_TIMEOUT_S) as api:
            resp = api.get("/healthz")
            if resp.status_code != 200:
                problemas.append(f"GET /healthz devolvió {resp.status_code}: {resp.text}")
            else:
                auth = ensure_user(api, cfg.E2E_USER1_EMAIL, cfg.E2E_PASSWORD)
                flavors = {f["id"] for f in api_json(api, auth, "GET", "/flavors", 200)}
                if "small" not in flavors:
                    problemas.append("no existe el flavor 'small' (ejecuta scripts/seed.py)")
    except httpx.TransportError as exc:
        problemas.append(f"el motor no responde en E2E_API_URL ({type(exc).__name__})")
    except AssertionError as exc:
        problemas.append(str(exc))
    try:
        tablas = db_query(cfg.db_path, "SELECT name FROM sqlite_master WHERE type='table'")
        if ("admission_rejections",) not in tablas:
            problemas.append("E2E_DB_PATH no tiene la tabla admission_rejections")
    except sqlite3.Error as exc:
        problemas.append(f"E2E_DB_PATH no se puede leer: {exc}")
    problemas += _check_cluster(cfg, settings)
    return problemas


def _check_cluster(cfg: E2EConfig, settings: Settings) -> list[str]:
    if not Path(cfg.E2E_KUBECONFIG).is_file():
        return ["E2E_KUBECONFIG no apunta a un archivo"]
    try:
        k8s = build_k8s_handles(cfg.E2E_KUBECONFIG)
        if not k8s.motor.ping():
            return ["el API de Kubernetes no responde (¿túnel SSH al slice caído?)"]
        problemas: list[str] = []
        pool = k8s.custom.get_cluster_custom_object(
            "crd.projectcalico.org", "v1", "ippools", RAN_POOL, _request_timeout=K8S_TIMEOUT_S
        )
        red = ipaddress.ip_network(pool["spec"]["cidr"])
        if any(ipaddress.ip_address(ip) not in red for ip in (GNB_A, GNB_B)):
            problemas.append(f"el IPPool {RAN_POOL} ({red}) no contiene {GNB_A} y {GNB_B}")
        if red.overlaps(ipaddress.ip_network(settings.POD_CIDR)):
            problemas.append(f"el IPPool {RAN_POOL} ({red}) se solapa con POD_CIDR")
        pools = k8s.custom.list_namespaced_custom_object(
            "metallb.io", "v1beta1", "metallb-system", "ipaddresspools",
            _request_timeout=K8S_TIMEOUT_S,
        )
        if not pools.get("items"):
            problemas.append("no hay ningún IPAddressPool de MetalLB")
        return problemas
    except Exception as exc:
        return [f"comprobación del clúster falló: {type(exc).__name__}: {str(exc)[:300]}"]


def leftovers(db_path: Path, namespaces: Iterable[str]) -> list[str]:
    """Restos que invalidan un escenario: testbeds no terminados y namespaces de prueba."""

    restos = [f"testbed {i} ({ns}) en {estado}" for i, ns, estado in live_rows(db_path)]
    restos += [
        f"namespace {n}" for n in namespaces
        if n.startswith(NAMESPACE_PREFIXES) and n != HEARTBEAT_NS
    ]
    return restos


# ================================================================ limpieza


class Cleanup:
    """``finally`` acumulativo: ejecuta en orden inverso TODAS las acciones registradas.

    Un fallo de limpieza no tapa el error original del test; si el test había pasado,
    lo hace fallar (protege D-4).
    """

    def __init__(self, on_error: Callable[[str], None] | None = None) -> None:
        self._actions: list[tuple[str, Callable[[], None]]] = []
        self._on_error = on_error

    def add(self, what: str, action: Callable[[], None]) -> None:
        self._actions.append((what, action))

    def __enter__(self) -> Cleanup:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        errores = []
        while self._actions:
            what, action = self._actions.pop()
            try:
                action()
            except Exception as err:
                msg = redact(f"limpieza «{what}» falló: {type(err).__name__}: {err}")
                errores.append(msg)
                logger.warning(msg)
                if self._on_error:
                    self._on_error(msg)
        if errores and exc_type is None:
            raise AssertionError("\n".join(errores))


class TestbedGuard:
    """Registra los testbeds creados y los lleva a ``TERMINATED`` con su namespace borrado."""

    __test__ = False

    def __init__(
        self, api: httpx.Client, k8s: K8sHandles | None, deploy_timeout_s: float = 720
    ) -> None:
        self._api = api
        self._k8s = k8s
        self._deploy_timeout_s = deploy_timeout_s
        self._lock = threading.Lock()
        self.testbeds: list[tuple[Auth, str, str]] = []

    def register(self, auth: Auth, accepted: dict[str, Any]) -> None:
        with self._lock:
            self.testbeds.append((auth, accepted["id"], accepted["namespace"]))

    def create(self, auth: Auth, request: TestbedRequest) -> dict[str, Any]:
        """``POST /testbeds`` esperando ``202``; registra el testbed y absorbe sus claves."""

        resp = api_request(self._api, auth, "POST", "/testbeds", json=request.body)
        if resp.status_code != 202:
            raise AssertionError(redact(f"POST /testbeds: {resp.status_code} {resp.text}"))
        accepted = resp.json()
        self.register(auth, accepted)
        absorb_generated_keys(request, accepted)
        return accepted

    def cleanup(self) -> None:
        errores: list[str] = []
        pendientes = list(self.testbeds)
        for auth, tb_id, _ in pendientes:  # primero todos los DELETE, luego las esperas
            try:
                self._request_delete(auth, tb_id)
            except Exception as exc:
                errores.append(f"DELETE {tb_id}: {exc}")
        k8s = self._k8s
        for auth, tb_id, ns in pendientes:
            try:
                wait_for_state(self._api, auth, tb_id, "TERMINATED", 300)
                if k8s:
                    wait_until(
                        lambda n=ns: not k8s.motor.namespace_exists(n), 300,
                        f"borrado del namespace {ns}",
                    )
            except Exception as exc:
                errores.append(f"limpieza de {tb_id}: {exc}")
        if errores:
            raise AssertionError(redact("; ".join(errores)))

    def _request_delete(self, auth: Auth, tb_id: str) -> None:
        fin = time.monotonic() + self._deploy_timeout_s
        while True:
            estado = get_detail(self._api, auth, tb_id)["state"]
            if estado in ("TERMINATED", "DELETING"):
                return
            if estado in ("ACTIVE", "ERROR"):
                api_json(self._api, auth, "DELETE", f"/testbeds/{tb_id}", 202)
                return
            if time.monotonic() >= fin:
                raise AssertionError(f"sigue en {estado}: no se pudo eliminar")
            time.sleep(2)


# ================================================================ latido

_HEARTBEAT_LINE = re.compile(r"^HB (\d+) ([0-9]+\.[0-9]+)$")
_HEARTBEAT_SCRIPT = (
    "import time,itertools\n"
    "for i in itertools.count(1):\n"
    "    print('HB %d %.3f' % (i, time.time()), flush=True)\n"
    "    time.sleep(1)\n"
)


def parse_heartbeat_log(log: str) -> list[tuple[int, float]]:
    return [
        (int(m.group(1)), float(m.group(2)))
        for m in (_HEARTBEAT_LINE.match(ln.strip()) for ln in log.splitlines())
        if m
    ]


def max_gap_ms(timestamps: Sequence[float]) -> float:
    """Mayor separación, en ms, entre marcas consecutivas (0 con menos de dos)."""

    return max((b - a for a, b in zip(timestamps, timestamps[1:], strict=False)), default=0) * 1000


def window_gap_ms(samples: Sequence[tuple[int, float]], from_seq: int) -> float:
    """Hueco máximo desde la muestra ``from_seq`` (incluida, como línea base).

    ``ValueError`` si no hay muestras nuevas: el pod murió, se reinició o dejó de escribir.
    """

    ventana = [t for seq, t in samples if seq >= from_seq]
    if not samples or samples[-1][0] <= from_seq:
        raise ValueError("el latido no produjo muestras nuevas (¿pod reiniciado o detenido?)")
    return max_gap_ms(ventana)


@dataclass
class HeartbeatMark:
    pod_seq: int
    local_index: int


class Heartbeat:
    """Latido de 1 s: un pod en el slice (autoritativo) y un hilo local (pausas de la laptop)."""

    POD = "latido"

    def __init__(self, k8s: K8sHandles) -> None:
        self._k8s = k8s
        self._local: list[float] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._tick, daemon=True)

    def _tick(self) -> None:
        while not self._stop.is_set():
            self._local.append(time.time())
            self._stop.wait(1.0)

    def start(self) -> None:
        if self._k8s.motor.namespace_exists(HEARTBEAT_NS):  # restos de una corrida abortada
            delete_namespace(self._k8s, HEARTBEAT_NS)
        pod = {
            "apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": self.POD, "namespace": HEARTBEAT_NS},
            "spec": {
                "containers": [{
                    "name": self.POD, "image": PROBE_IMAGE, "imagePullPolicy": "IfNotPresent",
                    "command": ["python3", "-u", "-c", _HEARTBEAT_SCRIPT],
                    "resources": {
                        "requests": {"cpu": "10m", "memory": "16Mi"},
                        "limits": {"cpu": "100m", "memory": "64Mi"},
                    },
                }],
                "terminationGracePeriodSeconds": 1,
            },
        }
        apply_docs(self._k8s, [namespace_manifest(HEARTBEAT_NS), pod])
        wait_pod_ready(self._k8s, HEARTBEAT_NS, self.POD)
        wait_until(self._samples, 30, "primeras muestras del latido", 1)
        self._thread.start()

    def _samples(self) -> list[tuple[int, float]]:
        resp = self._k8s.core.read_namespaced_pod_log(
            self.POD, HEARTBEAT_NS, _preload_content=False, _request_timeout=K8S_TIMEOUT_S
        )
        return parse_heartbeat_log(resp.data.decode("utf-8", "replace"))

    def mark(self) -> HeartbeatMark:
        return HeartbeatMark(self._samples()[-1][0], max(len(self._local) - 1, 0))

    def gaps_since(self, mark: HeartbeatMark) -> tuple[float, float]:
        """``(hueco del pod, hueco local)`` en ms desde la marca."""

        time.sleep(2)
        return (
            window_gap_ms(self._samples(), mark.pod_seq),
            max_gap_ms(self._local[mark.local_index:]),
        )

    def stop(self) -> None:
        self._stop.set()
        delete_namespace(self._k8s, HEARTBEAT_NS)
