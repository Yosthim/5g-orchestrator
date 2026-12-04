"""Pruebas sin clúster de los helpers E2E (spec-fase-6): redacción, parseo, cálculo y métricas."""

import csv
import socket
import sqlite3
import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.schemas.testbed import ConnectionInfo, TestbedCreate
from scripts import collect_metrics as metrics
from tests.integration import e2e_lib as lib
from tests.integration import sonda

K = "465B5CE8B199B49FAA5F0A2EE238A6BC"
OPC = "E8ED289DEBA952E4283B54E88E6183CA"
UUID = "3f2b8c1a-9d4e-4f6a-8b2c-1e5d7a9c0f33"


@pytest.fixture(autouse=True)
def _registro_de_claves_aislado(monkeypatch):
    monkeypatch.setattr(lib, "_SECRETS", set())


# ------------------------------------------------------------------ configuración


def test_motor_settings_salen_del_env_file_y_no_del_entorno(tmp_path, monkeypatch):
    """Ni el entorno (que fija tests/conftest.py) ni get_settings() tapan el .env."""

    env = tmp_path / ".env"
    env.write_text(
        "JWT_SECRET=secreto-del-archivo\nNODE_IP=10.20.11.9\nHELM_TIMEOUT=120\n"
        "EXPOSURE_MODE=dedicated-ip\nEXTERNAL_IP_POOL=172.30.11.10-172.30.11.29\n"
        "RAN_DEFAULT_CIDR=10.99.0.0/24\nE2E_API_URL=http://otro\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("NODE_IP", "10.0.2.15")
    monkeypatch.setenv("JWT_SECRET", "secreto-del-entorno")
    monkeypatch.setenv("HELM_TIMEOUT", "600")
    monkeypatch.setenv("EXPOSURE_MODE", "hostport")
    from app.core.config import get_settings

    antes = get_settings.cache_info()
    settings = lib.load_motor_settings(env)

    assert settings.NODE_IP == "10.20.11.9"
    assert settings.JWT_SECRET == "secreto-del-archivo"
    assert settings.HELM_TIMEOUT == 120
    assert settings.EXPOSURE_MODE == "dedicated-ip"
    assert lib.pool_size(settings) == 20
    assert get_settings.cache_info() == antes


def test_motor_settings_sin_archivo_falla(tmp_path):
    with pytest.raises(FileNotFoundError):
        lib.load_motor_settings(tmp_path / "no-existe.env")


def test_entorno_sin_variables_no_intenta_conectar(monkeypatch):
    for nombre in lib.E2EConfig.model_fields:
        monkeypatch.delenv(nombre, raising=False)
    cfg = lib.E2EConfig(_env_file=None)

    problemas = lib.check_environment(cfg)

    assert len(problemas) == 1
    assert "E2E_API_URL" in problemas[0] and "E2E_KUBECONFIG" in problemas[0]


# ------------------------------------------------------------------ redacción


def test_redact_claves_registradas_en_cualquier_caja():
    lib.register_secret(K, OPC)

    salida = lib.redact(f"error con {K} y {OPC.lower()} suelto")

    assert K not in salida and OPC.lower() not in salida
    assert salida.count(lib.REDACTED) == 2


@pytest.mark.parametrize(
    "texto",
    [
        f'{{"imsi": "999700000000001", "k": "{K}", "opc": "{OPC}"}}',
        f"key: {K}\nop: '{OPC}'\nopType: OPC",
        f"    - k: {K}\n      opc: {OPC}",
        f"fallo k={K} opc={OPC}",
        f'{{"ue.yaml": "supi: imsi-999\\nkey: {K}\\nop: {OPC}\\n"}}',
        f'"body": "{{\\"k\\":\\"{K}\\",\\"opc\\":\\"{OPC}\\"}}"',
    ],
)
def test_redact_por_contexto_sin_registro(texto):
    salida = lib.redact(texto)

    assert K not in salida and OPC not in salida


def test_redact_no_toca_identificadores():
    hexa = "0123456789abcdef0123456789abcdef"
    texto = f"testbed {UUID} imsi-999700000000001 sha: {hexa} network: {hexa}"

    assert lib.redact(texto) == texto


def test_save_artifact_nunca_escribe_claves(tmp_path):
    lib.register_secret(K)

    ruta = lib.save_artifact(tmp_path / "e", "a.json", {"nota": K, "k": OPC})
    lib.append_artifact(tmp_path / "e", "b.txt", f"línea {K}")

    for archivo in (ruta, tmp_path / "e" / "b.txt"):
        contenido = archivo.read_text(encoding="utf-8")
        assert K not in contenido and OPC not in contenido


def test_las_claves_no_aparecen_en_repr():
    request = lib.build_testbed_request("e2e", 1)
    k, opc = next(iter(request.keys.values()))
    auth = lib.Auth(email="a@example.com", password="clave-secreta")

    assert k not in repr(request) and opc not in repr(request)
    assert "clave-secreta" not in repr(auth)
    assert k not in lib.redact(str(request.body))


@pytest.mark.parametrize("flavor", ["small", "tiny"])
def test_el_cuerpo_del_post_cumple_el_schema_del_motor(flavor):
    request = lib.build_testbed_request(
        f"e2e2-a-{lib.short_id()}", 1, flavor_id=flavor, allowed_ran_cidr="10.99.0.16/28"
    )

    creado = TestbedCreate(**request.body)

    assert [s.imsi for s in creado.network_config.subscribers if s.k is None] == (
        request.keyless_imsis
    )


# ------------------------------------------------------------------ UERANSIM


def _conn_info(ip="172.30.11.10"):
    return {
        "amf_ngap": {"host": ip, "port": 38412, "protocol": "SCTP"},
        "upf_gtpu": {"host": ip, "port": 2152, "protocol": "UDP"},
        "plmn": {"mcc": "999", "mnc": "70"},
        "tac": 1,
        "slices": [{"sst": 1, "sd": "000001"}, {"sst": 1}],
        "dnn": "internet",
        "subscribers": [{"imsi": "999700000000001"}, {"imsi": "999700000000002"}],
    }


def _render():
    request = lib.build_testbed_request("e2e", 1)
    lib.absorb_generated_keys(
        request, {"subscribers": [{"imsi": "999700000000002", "k": K, "opc": OPC}]}
    )
    values = lib.ran_values(
        _conn_info(), {"network_config": {"ue_subnet": "10.45.0.0/16"}}, request.keys
    )
    return lib.render_ueransim(values, ns="ran-x", gnb_ip=lib.GNB_A)


def _doc(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def test_ueransim_con_el_generador_real_del_gate():
    import yaml

    docs = _render()
    ns = _doc(docs, "Namespace", "ran-x")
    gnb = yaml.safe_load(_doc(docs, "ConfigMap", "gnb")["data"]["gnb.yaml"])
    ue2 = yaml.safe_load(_doc(docs, "ConfigMap", "ue2")["data"]["ue.yaml"])
    pod = _doc(docs, "Deployment", "gnb")["spec"]["template"]

    assert ns["metadata"]["annotations"]["cni.projectcalico.org/ipv4pools"] == '["ran-emu"]'
    assert gnb["amfConfigs"] == [{"address": "172.30.11.10", "port": 38412}]
    assert pod["metadata"]["annotations"]["cni.projectcalico.org/ipAddrs"] == '["10.99.0.10"]'
    assert (ue2["supi"], ue2["key"], ue2["op"]) == ("imsi-999700000000002", K, OPC)
    # los ConfigMaps de los UE quedan redactados si se guardan como evidencia
    assert K not in lib.redact(str(docs)) and OPC not in lib.redact(str(docs))


def test_gnb_only_docs():
    docs = lib.gnb_only_docs(_render())

    assert sorted((d["kind"], d["metadata"]["name"]) for d in docs) == [
        ("ConfigMap", "gnb"), ("Deployment", "gnb"), ("Namespace", "ran-x"), ("Service", "gnb"),
    ]


def test_ran_values_exige_claves_de_todos():
    with pytest.raises(ValueError, match="999700000000001"):
        lib.ran_values(_conn_info(), {"network_config": {"ue_subnet": "10.45.0.0/16"}}, {})


# ------------------------------------------------------------------ parseo


def test_amf_accepted_ips_con_ansi():
    log = (
        "\x1b[32m11/18 10:00:00\x1b[0m: [\x1b[33mamf\x1b[0m] INFO: "
        "gNB-N2 accepted[10.99.0.10]:38412 in ng-path module\n"
        "[amf] INFO: [imsi-999700000000002] Registration complete\n"
    )

    assert lib.amf_accepted_ips(log) == ["10.99.0.10"]
    assert lib.amf_registration_complete(log, "999700000000002")
    assert not lib.amf_registration_complete(log, "999700000000001")


@pytest.mark.parametrize(
    ("salida", "perdida"),
    [
        ("4 packets transmitted, 4 received, 0% packet loss, time 3004ms", 0.0),
        ("4 packets transmitted, 0 packets received, 100% packet loss", 100.0),
        ("20 packets transmitted, 19 received, 5.5% packet loss", 5.5),
        ("ping: SO_BINDTODEVICE: No such device", None),
    ],
)
def test_ping_loss(salida, perdida):
    assert lib.ping_loss(salida) == perdida


def test_tun_ip():
    salida = "uesimtun0        UNKNOWN        10.45.0.2/32 fe80::1/64\n"

    assert lib.tun_ip(salida, "10.45.0.0/16") == "10.45.0.2"
    with pytest.raises(AssertionError, match="fuera"):
        lib.tun_ip(salida, "10.46.0.0/16")
    with pytest.raises(AssertionError, match="no hay IP"):
        lib.tun_ip('Device "uesimtun0" does not exist.', "10.45.0.0/16")


# ------------------------------------------------------------------ aislamiento


def test_sonda_upf_no_es_endpoint_de_ningun_service_del_chart():
    """Selectores renderizados del chart 1.1.0: todos exigen ``instance``; N2/N3, ``exposed``."""

    selectores = [
        {"app.kubernetes.io/name": "upf", "app.kubernetes.io/instance": "core"},  # upf-pfcp
        {"app.kubernetes.io/instance": "core", "o5gs-contract/exposed": "true"},  # upf-gtpu
    ]
    _, pod = lib.probe_pod_manifests("tb-1-abc", "sonda-upf", "upf")
    labels = pod["metadata"]["labels"]

    assert labels["app.kubernetes.io/name"] == "upf"  # NP-5
    assert not set(labels) & set(lib.SERVICE_LABELS_FORBIDDEN)
    for selector in selectores:
        assert not selector.items() <= labels.items()
    recursos = pod["spec"]["containers"][0]["resources"]
    assert recursos["requests"] == recursos["limits"] == {"cpu": "20m", "memory": "32Mi"}


@pytest.mark.parametrize(
    ("salida", "estado"),
    [
        ("OPEN gtpu 10.0.0.1:2152", "OPEN"),
        ("aviso\nBLOCKED tcp 10.0.0.1:7777\n", "BLOCKED"),
        ("REFUSED sctp 10.0.0.1:38412", "REFUSED"),
        ("ERROR sctp 10.0.0.1:38412 OSError: no soportado", "ERROR"),
        ("python3: can't open file", "ERROR"),
        ("", "ERROR"),
    ],
)
def test_classify_probe(salida, estado):
    assert lib.classify_probe(salida) == estado


def _fila(proto, results):
    return lib.ProbeRow("s", "t", proto, "h", 1, results)


def test_judge_rows_solo_pfcp_puede_ser_no_concluyente():
    filas = [
        _fila("pfcp", ["BLOCKED"] * 3),
        _fila("gtpu", ["BLOCKED"] * 3),
        _fila("tcp", ["BLOCKED", "OPEN", "BLOCKED"]),
        _fila("pfcp", ["BLOCKED", "REFUSED", "BLOCKED"]),
        _fila("sctp", ["ERROR"] * 3),
        _fila("gtpu", []),
    ]

    sin_control = [f.verdict for f in lib.judge_rows(filas, pfcp_control_ok=False)]

    assert sin_control == [
        lib.INCONCLUSIVE_VERDICT, lib.BLOCKED_VERDICT,
        lib.FAIL_VERDICT, lib.FAIL_VERDICT, lib.FAIL_VERDICT, lib.FAIL_VERDICT,
    ]
    assert lib.judge_rows(filas[:1], pfcp_control_ok=True)[0].verdict == lib.BLOCKED_VERDICT


def test_mensajes_de_la_sonda():
    assert sonda.gtpu_echo_request(1) == bytes.fromhex("320100040000000000010000")
    assert sonda.pfcp_heartbeat_request(1, recovery=0x01020304) == bytes.fromhex(
        "2001000c000001000060000401020304"
    )
    assert sonda.is_gtpu_echo_response(bytes.fromhex("320200060000000000010000" "0e00"))
    assert not sonda.is_gtpu_echo_response(sonda.gtpu_echo_request())
    assert sonda.is_pfcp_heartbeat_response(bytes.fromhex("2002000c000001000060000401020304"))
    assert not sonda.is_pfcp_heartbeat_response(sonda.pfcp_heartbeat_request())


def test_sonda_udp_en_loopback():
    servidor = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    servidor.bind(("127.0.0.1", 0))
    servidor.settimeout(5)
    puerto = servidor.getsockname()[1]

    def responder():
        _, origen = servidor.recvfrom(2048)
        servidor.sendto(bytes.fromhex("320200060000000000010000" "0e00"), origen)

    hilo = threading.Thread(target=responder, daemon=True)
    hilo.start()
    try:
        assert sonda.probe("gtpu", "127.0.0.1", puerto, timeout=3) == "OPEN"
        hilo.join(timeout=5)
        # el puerto sigue abierto pero mudo → sin respuesta
        assert sonda.probe("gtpu", "127.0.0.1", puerto, timeout=0.3) == "BLOCKED"
    finally:
        servidor.close()


def test_sonda_tcp_en_loopback():
    with socket.socket() as servidor:
        servidor.bind(("127.0.0.1", 0))
        servidor.listen(1)
        assert sonda.probe("tcp", "127.0.0.1", servidor.getsockname()[1], timeout=3) == "OPEN"


# ------------------------------------------------------------------ admisión, salud, latido


@pytest.mark.parametrize(
    ("cpu", "mem_gi", "usado", "n"),
    [
        (8, 64, (Decimal(0), 0), 3),  # limita la CPU: (8-2)/2
        (64, 15, (Decimal(0), 0), 3),  # limita la memoria: (15-3)/4
        (9, 64, (Decimal(0), 0), 3),  # el resto no cuenta
        (8, 64, (Decimal(4), 8 * 2**30), 1),
        (3, 64, (Decimal(0), 0), 0),
        (1, 1, (Decimal(0), 0), 0),  # menos que la reserva: nunca negativo
    ],
)
def test_admission_n(cpu, mem_gi, usado, n):
    assert lib.admission_n((Decimal(cpu), mem_gi * 2**30), ("2", "3Gi"), ("2", "4Gi"), usado) == n


def test_expected_available_con_el_formato_del_motor():
    alloc = (Decimal("8.5"), 16 * 2**30)

    assert lib.expected_available(alloc, ("2", "3Gi"), ("2", "4Gi"), 3) == {
        "cpu": "500m", "memory": "1Gi",
    }


def test_users_needed():
    assert lib.users_needed(2, 2) == 2
    assert lib.users_needed(4, 2) == 2
    assert lib.users_needed(5, 2) == 3


def _muestra(restarts, health, unhealthy=()):
    return lib.HealthSample(0, restarts, health, list(unhealthy))


def test_liveness_cycle_complete():
    bueno = [
        _muestra(0, "HEALTHY"), _muestra(0, "DEGRADED", ["core-amf-x"]), _muestra(1, "HEALTHY"),
    ]

    assert lib.liveness_cycle_complete(bueno, 0)
    assert not lib.liveness_cycle_complete(bueno[:2], 0)
    assert not lib.liveness_cycle_complete([_muestra(1, "HEALTHY")], 0)  # sin DEGRADED
    otro = [_muestra(1, "DEGRADED", ["core-smf-x"]), _muestra(1, "HEALTHY")]
    assert not lib.liveness_cycle_complete(otro, 0)


def test_latido():
    log = "HB 1 100.000\nruido\nHB 2 101.001\nHB 3 105.501\nHB 4 106.502\n"
    muestras = lib.parse_heartbeat_log(log)

    assert [s for s, _ in muestras] == [1, 2, 3, 4]
    assert lib.window_gap_ms(muestras, 1) == pytest.approx(4500)
    assert lib.window_gap_ms(muestras, 3) == pytest.approx(1001)  # hueco anterior: fuera
    assert lib.max_gap_ms([]) == 0
    with pytest.raises(ValueError):
        lib.window_gap_ms(muestras, 4)
    with pytest.raises(ValueError):  # el pod se reinició: la secuencia vuelve a empezar
        lib.window_gap_ms(muestras, 900)


# ------------------------------------------------------------------ DB, API y limpieza


def test_db_solo_lectura(tmp_path):
    ruta = tmp_path / "motor.db"
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE testbeds (id TEXT, namespace TEXT, state TEXT)")
    con.execute("CREATE TABLE admission_rejections (user_id INT, flavor_id TEXT, created_at TEXT)")
    con.execute("INSERT INTO testbeds VALUES ('a','tb-1-a','ACTIVE'), ('b','tb-1-b','TERMINATED')")
    con.execute("INSERT INTO admission_rejections VALUES (7,'small','2026-12-02 10:00:00.000000')")
    con.commit()
    con.close()

    assert lib.count_rejections(ruta, 7, "small", datetime(2026, 12, 2, 9, 59)) == 1
    assert lib.count_rejections(ruta, 7, "small", datetime(2026, 12, 2, 10, 1)) == 0
    restos = lib.leftovers(ruta, ["default", "ran-1", lib.HEARTBEAT_NS, "e2e-sonda-1"])
    assert len(restos) == 3 and "ACTIVE" in restos[0]
    with pytest.raises(sqlite3.OperationalError):
        lib.db_query(ruta, "DELETE FROM testbeds")


def _api(handler) -> httpx.Client:
    return httpx.Client(base_url="http://motor", transport=httpx.MockTransport(handler))


def _auth():
    return lib.Auth(email="a@example.com", password="x", headers={"Authorization": "Bearer t"})


def _estados(*estados, reason=None):
    cola = list(estados)

    def handler(request):
        estado = cola.pop(0) if len(cola) > 1 else cola[0]
        return httpx.Response(200, json={"state": estado, "state_reason": reason})

    return handler


def test_wait_for_state_transita():
    with _api(_estados("PENDING", "CREATING", "ACTIVE")) as api:
        assert lib.wait_for_state(api, _auth(), "x", "ACTIVE", 5, poll_s=0)["state"] == "ACTIVE"


def test_wait_for_state_corta_en_error_y_redacta():
    lib.register_secret(K)
    with _api(_estados("ERROR", reason=f"fallo {K}")) as api:
        with pytest.raises(AssertionError) as exc:
            lib.wait_for_state(api, _auth(), "x", "ACTIVE", 600, poll_s=0)

    assert "ERROR" in str(exc.value) and K not in str(exc.value)


def test_wait_for_state_timeout():
    with _api(_estados("CREATING")) as api:
        with pytest.raises(AssertionError, match="CREATING"):
            lib.wait_for_state(api, _auth(), "x", "ACTIVE", 0.05, poll_s=0.01)


def test_api_request_renueva_el_token():
    def handler(request):
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": "nuevo"})
        ok = request.headers["Authorization"] == "Bearer nuevo"
        return httpx.Response(200 if ok else 401, json={})

    with _api(handler) as api:
        assert lib.api_request(api, _auth(), "GET", "/flavors").status_code == 200


def test_cleanup_no_tapa_el_error_original():
    hecho, errores = [], []

    def falla():
        raise RuntimeError("limpieza rota")

    with pytest.raises(ValueError, match="original"):
        with lib.Cleanup(on_error=errores.append) as cleanup:
            cleanup.add("primera", lambda: hecho.append(1))
            cleanup.add("rota", falla)
            raise ValueError("original")

    assert hecho == [1] and "limpieza rota" in errores[0]
    with pytest.raises(AssertionError, match="limpieza rota"):
        with lib.Cleanup() as cleanup:
            cleanup.add("rota", falla)


def test_guard_elimina_los_testbeds_registrados():
    estado = {"x": "ACTIVE"}
    borrados = []

    def handler(request):
        if request.method == "DELETE":
            borrados.append(request.url.path)
            estado["x"] = "TERMINATED"
            return httpx.Response(202, json={})
        return httpx.Response(200, json={"state": estado["x"]})

    with _api(handler) as api:
        guard = lib.TestbedGuard(api, None)
        guard.register(_auth(), {"id": "x", "namespace": "tb-1-x"})
        guard.cleanup()

    assert borrados == ["/testbeds/x"]


# ------------------------------------------------------------------ métricas


@pytest.mark.parametrize(
    ("texto", "valor"),
    [
        ("123456789n", Decimal("0.123456789")),
        ("5u", Decimal("0.000005")),
        ("3m", Decimal("0.003")),
        ("2", Decimal(2)),
        ("20480Ki", Decimal(20480 * 1024)),
    ],
)
def test_parse_usage(texto, valor):
    assert metrics.parse_usage(texto) == valor


def test_summarize():
    datos = [float(i) for i in range(1, 101)]

    assert metrics.summarize(datos) == {"media": 50.5, "p50": 50.0, "p95": 95.0}
    assert metrics.summarize([7.0]) == {"media": 7.0, "p50": 7.0, "p95": 7.0}


def test_csv_con_cabecera_estable_y_sin_claves(tmp_path: Path):
    lib.register_secret(K)
    ruta = tmp_path / "results" / "m.csv"

    metrics.write_csv(ruta, [metrics.row("error", "1", "x", 1.234567, "s", nota=f"fallo {K}")])

    with ruta.open(encoding="utf-8") as fh:
        filas = list(csv.DictReader(fh))
    assert tuple(filas[0]) == metrics.CSV_FIELDS
    assert filas[0]["valor"] == "1.2346" and K not in filas[0]["nota"]


def test_api_latency_contra_transporte_falso():
    vistas: list[str] = []

    def handler(request):
        vistas.append(request.url.path)
        return httpx.Response(200 if request.url.path != "/flavors" else 500, json=[])

    res = metrics.api_latency(
        "http://motor", _auth(), "abc", 2, 5, transport=httpx.MockTransport(handler)
    )

    assert len(vistas) == 20
    detalle = res["endpoints"]["GET /testbeds/{id}"]
    assert detalle["ok"] == 10 and detalle["errores"] == 0 and detalle["p95"] >= detalle["p50"]
    assert res["endpoints"]["GET /flavors"] == {"ok": 0, "errores": 10}


def test_measure_provisioning_reparte_usuarios_y_no_lanza():
    def handler(request):
        if request.method == "POST":
            nombre = request.read().decode()
            if "base-1" in nombre:
                return httpx.Response(409, json={"code": "USER_QUOTA_EXCEEDED"})
            return httpx.Response(202, json={"id": "x", "namespace": "tb-1-x", "subscribers": []})
        return httpx.Response(200, json={"state": "ACTIVE"})

    res = metrics.measure_provisioning(
        "http://motor", [_auth(), _auth()], {"name": "base"}, 2,
        transport=httpx.MockTransport(handler),
    )

    assert res[0]["testbed_id"] == "x" and res[0]["active_s"] is not None
    assert res[1]["testbed_id"] is None and "USER_QUOTA_EXCEEDED" in res[1]["error"]


# ------------------------------------------------------------------ ejemplos de docs/ueransim

UERANSIM_DIR = Path(__file__).resolve().parents[2] / "docs" / "ueransim"
REGENERAR_UERANSIM = "uv run python -m tests.unit.test_e2e_helpers"
# Claves de EJEMPLO, reconocibles a simple vista: ningún testbed las usa.
EXAMPLE_K = "000102030405060708090A0B0C0D0E0F"
EXAMPLE_OPC = "F0E0D0C0B0A090807060504030201000"
EXAMPLE_IMSI = "999700000000001"

_CABECERA = """\
# EJEMPLO de configuración de {que} para UERANSIM v3.2.6, testbed en modo dedicated-ip.
# CLAVES E IPs DE EJEMPLO: sustituye los valores por los de tu connection-info.
# Archivo generado; no lo edites a mano. Regenerar:  {regenerar}
# (mismo camino que los E2E: e2e_lib.ran_values + tests/chart/gate/gen_ueransim.py)
{notas}
"""

_NOTAS = {
    "gnb": (
        "# __POD_IP__: IP local del gNB (linkIp, ngapIp, gtpIp). Debe estar dentro del\n"
        "#             allowed_ran_cidr del testbed y fuera de POD_CIDR.\n"
        "# amfConfigs: connection-info.amf_ngap (host y port).\n"
        "# mcc, mnc, tac, slices: connection-info (sd en UERANSIM es un entero)."
    ),
    "ue": (
        "# __GNB_IP__: IP local del gNB.\n"
        "# supi: imsi-<IMSI de connection-info>. key / op (opType OPC): las K/OPc que enviaste\n"
        "#       en el POST, o las que devolvió el 202 (una sola vez).\n"
        "# sessions.apn y slice: dnn y slices de connection-info."
    ),
}


def _ueransim_examples() -> dict[str, str]:
    """``{nombre de archivo: contenido}`` de los ejemplos, a partir de un connection-info."""

    ip = "172.30.11.10"  # primera IP del pool de .env.example
    conn_info = {**_conn_info(ip), "subscribers": [{"imsi": EXAMPLE_IMSI}]}
    ConnectionInfo(**conn_info)  # el ejemplo cumple el schema real de la API
    values = lib.ran_values(
        conn_info,
        {"network_config": {"ue_subnet": "10.45.0.0/16"}},
        {EXAMPLE_IMSI: (EXAMPLE_K, EXAMPLE_OPC)},
    )
    docs = lib.render_ueransim(values, ns="ran-ejemplo", gnb_ip=lib.GNB_A)
    salida = {}
    for tipo, que, configmap in (("gnb", "gNB", "gnb"), ("ue", "UE", "ue1")):
        cabecera = _CABECERA.format(que=que, regenerar=REGENERAR_UERANSIM, notas=_NOTAS[tipo])
        salida[f"{tipo}.example.yaml"] = (
            cabecera + _doc(docs, "ConfigMap", configmap)["data"][f"{tipo}.yaml"]
        )
    return salida


def test_docs_ueransim_examples_match_generator():
    for nombre, contenido in _ueransim_examples().items():
        archivo = UERANSIM_DIR / nombre
        assert archivo.is_file(), f"falta {archivo}; genéralo con: {REGENERAR_UERANSIM}"
        assert archivo.read_text(encoding="utf-8") == contenido, (
            f"{nombre} desactualizado; ejecuta: {REGENERAR_UERANSIM}"
        )


if __name__ == "__main__":
    UERANSIM_DIR.mkdir(parents=True, exist_ok=True)
    for _nombre, _contenido in _ueransim_examples().items():
        (UERANSIM_DIR / _nombre).write_text(_contenido, encoding="utf-8", newline="\n")
        print(f"escrito {UERANSIM_DIR / _nombre}")
