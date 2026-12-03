"""Escenarios E2E-1…E2E-6 contra el slice (spec-fase-6 §1.1).

Cada escenario limpia lo que crea dentro de :class:`~tests.integration.e2e_lib.Cleanup`.
Las acciones se ejecutan en orden inverso al registro: se registra primero la de los
testbeds para que los namespaces de RAN y sondas se borren antes.
"""

import math
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.integration import e2e_lib as lib

pytestmark = pytest.mark.integration


def _cleanup(evidence: Path) -> lib.Cleanup:
    return lib.Cleanup(on_error=lambda msg: lib.append_artifact(evidence, "limpieza.txt", msg))


def _guard(
    cleanup: lib.Cleanup, api: httpx.Client, k8s: lib.K8sHandles, helm_timeout: int
) -> lib.TestbedGuard:
    guard = lib.TestbedGuard(api, k8s, deploy_timeout_s=helm_timeout + 120)
    cleanup.add("testbeds creados", guard.cleanup)
    return guard


def _ran_namespace(cleanup: lib.Cleanup, k8s: lib.K8sHandles, ns: str) -> str:
    """Registra el borrado ANTES de crear: también limpia un despliegue a medias."""

    cleanup.add(f"namespace {ns}", lambda: lib.delete_namespace(k8s, ns))
    return ns


def _connection_info(api: httpx.Client, auth: lib.Auth, tb_id: str) -> dict[str, Any]:
    return lib.api_json(api, auth, "GET", f"/testbeds/{tb_id}/connection-info", 200)


def _save_ran_logs(k8s: lib.K8sHandles, evidence: Path, ran: lib.RanHandle) -> None:
    for name in ("gnb", *ran.ue_by_imsi.values()):
        lib.save_artifact(
            evidence, f"{ran.ns}-{name}.log", lib.pod_logs(k8s, ran.ns, lib.ran_selector(name))
        )


def _save_core_logs(k8s: lib.K8sHandles, evidence: Path, tag: str, ns: str) -> None:
    for cnf in ("amf", "smf"):
        lib.save_artifact(
            evidence, f"{tag}-{cnf}.log", lib.pod_logs(k8s, ns, lib.testbed_selector(cnf))
        )


def _assert_healthy(detail: dict[str, Any]) -> None:
    assert detail["health"] == "HEALTHY", detail["unhealthy_pods"]
    cnfs = [p for p in detail["pods"] if p["kind"] == "cnf"]
    assert cnfs and all(p["ready"] for p in cnfs)


# ------------------------------------------------------------------ E2E-1


@pytest.mark.usefixtures("clean_slate")
def test_e2e_1_concurrent_deploys(api, two_users, k8s, heartbeat, e2e_env, motor_settings,
                                  evidence):
    sufijo = lib.short_id()
    requests = [
        lib.build_testbed_request(f"e2e1-{t}-{sufijo}", e2e_env.E2E_TEMPLATE_ID) for t in "ab"
    ]
    with _cleanup(evidence) as cleanup:
        guard = _guard(cleanup, api, k8s, motor_settings.HELM_TIMEOUT)
        barrera = threading.Barrier(2)

        def crear(i: int) -> tuple[dict[str, Any], float, float]:
            barrera.wait(timeout=30)
            inicio = time.monotonic()
            accepted = guard.create(two_users[i], requests[i])
            return accepted, time.monotonic() - inicio, inicio

        with ThreadPoolExecutor(2) as pool:
            creados = list(pool.map(crear, range(2)))

        def esperar(i: int) -> tuple[dict[str, Any], float]:
            accepted, _, inicio = creados[i]
            detail = lib.wait_for_state(api, two_users[i], accepted["id"], "ACTIVE", 600)
            return detail, time.monotonic() - inicio

        with ThreadPoolExecutor(2) as pool:
            activos = list(pool.map(esperar, range(2)))

        lib.save_artifact(
            evidence, "tiempos.csv",
            "testbed,post_202_s,hasta_active_s\n" + "".join(
                f"{creados[i][0]['id']},{creados[i][1]:.3f},{activos[i][1]:.1f}\n"
                for i in range(2)
            ),
        )
        infos = []
        for i, tag in enumerate("ab"):
            accepted, latencia, _ = creados[i]
            detail, hasta_active = activos[i]
            assert latencia < 2, f"C1: el POST tardó {latencia:.2f} s"
            assert [s["imsi"] for s in accepted["subscribers"]] == requests[i].keyless_imsis
            assert all(s["generated"] is True for s in accepted["subscribers"])
            assert hasta_active <= 600, "C3"
            _assert_healthy(detail)
            net = detail["network_config"]
            assert all(set(s) == {"imsi"} for s in net["subscribers"])
            info = _connection_info(api, two_users[i], accepted["id"])
            ip = detail["external_ip"]
            assert info["amf_ngap"] == {"host": ip, "port": 38412, "protocol": "SCTP"}
            assert info["upf_gtpu"] == {"host": ip, "port": 2152, "protocol": "UDP"}
            assert all(set(s) == {"imsi"} for s in info["subscribers"])
            lib.save_artifact(evidence, f"{tag}-detail.json", detail)
            lib.save_artifact(evidence, f"{tag}-connection-info.json", info)
            infos.append(info)
        assert activos[0][0]["external_ip"] != activos[1][0]["external_ip"], "A4-3"
        assert (
            activos[0][0]["network_config"]["ue_subnet"]
            == activos[1][0]["network_config"]["ue_subnet"]
        )

        espacios = [
            _ran_namespace(cleanup, k8s, f"ran-e2e1-{tag}") for tag in "ab"
        ]
        inicio_ran = time.monotonic()

        def desplegar(i: int) -> lib.RanHandle:
            return lib.deploy_ueransim(
                k8s,
                lib.ran_values(infos[i], activos[i][0], requests[i].keys),
                ns=espacios[i],
                gnb_ip=(lib.GNB_A, lib.GNB_B)[i],
            )

        with ThreadPoolExecutor(2) as pool:
            rans = list(pool.map(desplegar, range(2)))

        for i, tag in enumerate("ab"):
            ran, detail = rans[i], activos[i][0]
            tb_ns = detail["namespace"]
            try:
                lib.wait_log(k8s, ran.ns, lib.ran_selector("gnb"), lib.LOG_NG_SETUP)
                amf = lib.pod_logs(
                    k8s, tb_ns, lib.testbed_selector("amf"),
                    since_seconds=int(time.monotonic() - inicio_ran) + 30,
                )
                assert ran.gnb_ip in lib.amf_accepted_ips(amf), "el AMF no ve la IP real del gNB"
                for imsi, ue in ran.ue_by_imsi.items():
                    ip = lib.verify_ue_attached(k8s, ran, ue, detail["network_config"]["ue_subnet"])
                    lib.append_artifact(evidence, "ues.txt", f"{tag} {ue} imsi-{imsi} ip={ip}")
                for imsi in requests[i].keyless_imsis:  # claves del 202 (spec §0 #10)
                    lib.wait_until(
                        lambda s=imsi, n=tb_ns: lib.amf_registration_complete(
                            lib.pod_logs(k8s, n, lib.testbed_selector("amf")), s
                        ),
                        60, f"Registration complete de imsi-{imsi} en el AMF",
                    )
            finally:
                _save_ran_logs(k8s, evidence, ran)
                _save_core_logs(k8s, evidence, tag, tb_ns)


# ------------------------------------------------------------------ E2E-2


def _pod_ip(detail: dict[str, Any], cnf: str) -> str:
    return next(p["pod_ip"] for p in detail["pods"] if p["cnf"] == cnf and p["kind"] == "cnf")


def _gnb_probe(
    k8s: lib.K8sHandles, cleanup: lib.Cleanup, evidence: Path, *, ns: str, gnb_ip: str,
    values: dict[str, Any], target_ns: str, expect_ng_setup: bool, wait_s: int = 60,
) -> None:
    """Un gNB solo contra un testbed; el namespace se borra al terminar (IP fija libre)."""

    _ran_namespace(cleanup, k8s, ns)
    inicio = time.monotonic()
    lib.apply_docs(k8s, lib.gnb_only_docs(lib.render_ueransim(values, ns=ns, gnb_ip=gnb_ip)))
    lib.wait_deployments(k8s, ns, ["gnb"])
    pod = lib.find_pod(k8s, ns, lib.ran_selector("gnb"))
    assert pod is not None and pod.status.pod_ip == gnb_ip
    if expect_ng_setup:
        gnb = lib.wait_log(k8s, ns, lib.ran_selector("gnb"), lib.LOG_NG_SETUP, 90)
    else:
        time.sleep(wait_s)
        gnb = lib.pod_logs(k8s, ns, lib.ran_selector("gnb"))
    amf = lib.pod_logs(
        k8s, target_ns, lib.testbed_selector("amf"),
        since_seconds=int(time.monotonic() - inicio) + 10,
    )
    lib.save_artifact(evidence, f"{ns}-gnb.log", gnb)
    lib.save_artifact(evidence, f"{ns}-amf.log", amf)
    assert "SCTP" in gnb.upper(), "el gNB no llegó a intentar la asociación: prueba vacía"
    if expect_ng_setup:
        assert gnb_ip in lib.amf_accepted_ips(amf)
    else:
        assert lib.LOG_NG_SETUP not in gnb, f"NP-4 no rechazó al gNB {gnb_ip}"
        assert gnb_ip not in lib.amf_accepted_ips(amf)
    lib.delete_namespace(k8s, ns)


@pytest.mark.usefixtures("clean_slate")
def test_e2e_2_network_isolation(api, two_users, k8s, heartbeat, e2e_env, motor_settings,
                                 evidence):
    sufijo = lib.short_id()
    cidrs = ("10.99.0.0/28", "10.99.0.16/28")
    requests = [
        lib.build_testbed_request(
            f"e2e2-{t}-{sufijo}", e2e_env.E2E_TEMPLATE_ID, allowed_ran_cidr=cidr
        )
        for t, cidr in zip("ab", cidrs, strict=True)
    ]
    with _cleanup(evidence) as cleanup:
        guard = _guard(cleanup, api, k8s, motor_settings.HELM_TIMEOUT)
        creados = [guard.create(two_users[i], requests[i]) for i in range(2)]
        a, b = (
            lib.wait_for_state(api, two_users[i], creados[i]["id"], "ACTIVE", 600)
            for i in range(2)
        )
        details = (a, b)
        values = [
            lib.ran_values(
                _connection_info(api, two_users[i], creados[i]["id"]), details[i],
                requests[i].keys,
            )
            for i in range(2)
        ]
        lib.save_artifact(evidence, "a-detail.json", a)
        lib.save_artifact(evidence, "b-detail.json", b)

        # (b) rechazo por allowed_ran_cidr; en secuencia porque las IPs de gNB son fijas
        _gnb_probe(k8s, cleanup, evidence, ns="ran-e2e2-x", gnb_ip=lib.GNB_B,
                   values=values[0], target_ns=a["namespace"], expect_ng_setup=False)
        _gnb_probe(k8s, cleanup, evidence, ns="ran-e2e2-y", gnb_ip=lib.GNB_A,
                   values=values[1], target_ns=b["namespace"], expect_ng_setup=False)
        _gnb_probe(k8s, cleanup, evidence, ns="ran-e2e2-z", gnb_ip=lib.GNB_B,
                   values=values[1], target_ns=b["namespace"], expect_ng_setup=True)

        # (a) sondas
        _isolation_probes(k8s, cleanup, evidence, a, b, sufijo)

        # (c) tráfico propio de A y salida N6
        ns = _ran_namespace(cleanup, k8s, "ran-e2e2-a")
        ran = lib.deploy_ueransim(k8s, values[0], ns=ns, gnb_ip=lib.GNB_A)
        try:
            lib.wait_log(k8s, ns, lib.ran_selector("gnb"), lib.LOG_NG_SETUP)
            lib.verify_ue_attached(k8s, ran, "ue1", a["network_config"]["ue_subnet"])
            perdida, salida = lib.ue_ping(k8s, ns, "ue1", "8.8.8.8")
            lib.save_artifact(evidence, "ping-n6.txt", salida)
            assert perdida < 100, "sin salida N6 desde el UE de A"
        finally:
            _save_ran_logs(k8s, evidence, ran)
            _save_core_logs(k8s, evidence, "a", a["namespace"])


def _isolation_probes(
    k8s: lib.K8sHandles, cleanup: lib.Cleanup, evidence: Path,
    a: dict[str, Any], b: dict[str, Any], sufijo: str,
) -> None:
    ns_a, ns_libre = a["namespace"], f"e2e-sonda-{sufijo}"
    _ran_namespace(cleanup, k8s, ns_libre)
    lib.apply_docs(k8s, [lib.namespace_manifest(ns_libre)])

    def borrar_sonda_a() -> None:
        from kubernetes.client.rest import ApiException

        for borrar, name in (
            (k8s.core.delete_namespaced_pod, "sonda-upf"),
            (k8s.core.delete_namespaced_config_map, "sonda"),
        ):
            try:
                borrar(name, ns_a, _request_timeout=lib.K8S_TIMEOUT_S)
            except ApiException as exc:
                if exc.status != 404:
                    raise
        lib.wait_until(
            lambda: lib.find_pod(k8s, ns_a, "app.kubernetes.io/part-of=e2e") is None,
            60, "borrado de la sonda en el namespace de A",
        )

    cleanup.add("sonda-upf en el namespace de A", borrar_sonda_a)
    lib.apply_docs(k8s, lib.probe_pod_manifests(ns_a, "sonda-upf", "upf"))
    lib.apply_docs(k8s, lib.probe_pod_manifests(ns_libre, "sonda-libre", "sonda"))
    ip_sonda = lib.wait_pod_ready(k8s, ns_a, "sonda-upf")
    lib.wait_pod_ready(k8s, ns_libre, "sonda-libre")
    time.sleep(5)  # que Calico programe las políticas del pod nuevo y se publiquen endpoints
    assert ip_sonda not in lib.endpoint_ips(k8s, ns_a), (
        "la sonda quedó como endpoint de un Service del testbed"
    )

    # Controles positivos del método (intra-namespace de A)
    def control(proto: str, host: str, port: int) -> bool:
        resultados = []
        for _ in range(3):
            resultados.append(lib.run_probe(k8s, ns_a, "upf", proto, host, port))
            if resultados[-1] == "OPEN":
                break
        lib.append_artifact(evidence, "controles.txt", f"{proto} {host}:{port} {resultados}")
        return resultados[-1] == "OPEN"

    assert control("gtpu", _pod_ip(a, "upf"), 2152), "control GTP-U sin respuesta: método inválido"
    assert control("tcp", _pod_ip(a, "nrf"), 7777), "control SBI sin respuesta: método inválido"
    assert control("sctp", _pod_ip(a, "amf"), 38412), "control SCTP sin respuesta: método inválido"
    pfcp_ok = control("pfcp", _pod_ip(a, "upf"), 8805)

    destinos = [
        ("NRF B (pod)", "tcp", _pod_ip(b, "nrf"), 7777),
        ("UPF B (pod)", "pfcp", _pod_ip(b, "upf"), 8805),
        ("UPF B (pod)", "gtpu", _pod_ip(b, "upf"), 2152),
        ("B (IP externa)", "sctp", b["external_ip"], 38412),
        ("B (IP externa)", "gtpu", b["external_ip"], 2152),
    ]
    filas = [
        lib.ProbeRow(
            source, target, proto, host, port,
            [lib.run_probe(k8s, ns, app, proto, host, port) for _ in range(3)],
        )
        for source, ns, app in (("sonda-libre", ns_libre, "sonda"), ("sonda-upf", ns_a, "upf"))
        for target, proto, host, port in destinos
    ]
    tabla = lib.format_rows(lib.judge_rows(filas, pfcp_ok))
    lib.save_artifact(evidence, "sondas.txt", tabla + "\n")
    if any(f.verdict == lib.INCONCLUSIVE_VERDICT for f in filas):
        warnings.warn(
            "E2E-2(a): 8805/UDP NO CONCLUYENTE (el UPF de A no respondió al Heartbeat PFCP de "
            "control); el bloqueo de 8805 queda cubierto por el tcpdump del gate F4a",
            UserWarning, stacklevel=1,
        )
    assert not [f for f in filas if f.verdict == lib.FAIL_VERDICT], f"aislamiento roto:\n{tabla}"
    borrar_sonda_a()


# ------------------------------------------------------------------ E2E-3


@pytest.mark.e2e_quota
@pytest.mark.usefixtures("clean_slate", "quota_env")
def test_e2e_3_quota_enforcement(api, two_users, k8s, heartbeat, e2e_env, motor_settings,
                                 evidence):
    sufijo = lib.short_id()
    sano = lib.build_testbed_request(f"e2e3-s-{sufijo}", e2e_env.E2E_TEMPLATE_ID)
    chico = lib.build_testbed_request(
        f"e2e3-t-{sufijo}", e2e_env.E2E_TEMPLATE_ID, flavor_id="tiny"
    )
    auth_s, auth_t = two_users
    with _cleanup(evidence) as cleanup:
        guard = _guard(cleanup, api, k8s, motor_settings.HELM_TIMEOUT)
        s_id = guard.create(auth_s, sano)["id"]
        s = lib.wait_for_state(api, auth_s, s_id, "ACTIVE", 600)
        ns = _ran_namespace(cleanup, k8s, "ran-e2e3-s")
        ran = lib.deploy_ueransim(
            k8s, lib.ran_values(_connection_info(api, auth_s, s_id), s, sano.keys),
            ns=ns, gnb_ip=lib.GNB_A,
        )
        subnet = s["network_config"]["ue_subnet"]
        lib.verify_ue_attached(k8s, ran, "ue1", subnet)

        t = guard.create(auth_t, chico)
        eventos: dict[str, str] = {}
        salud_s: list[str] = []

        def observar(_: dict[str, Any]) -> None:
            # Antes del rollback: después el namespace (y sus eventos) ya no existe.
            for ev in k8s.core.list_namespaced_event(
                t["namespace"], _request_timeout=lib.K8S_TIMEOUT_S
            ).items:
                eventos[ev.metadata.name] = f"{ev.reason}: {ev.message}"
            salud_s.append(lib.get_detail(api, auth_s, s_id)["health"])

        try:
            fallido = lib.wait_for_state(
                api, auth_t, t["id"], "ERROR", timeout_s=120 + 60 + 120, poll_s=2,
                on_poll=observar,
            )
        except AssertionError as exc:
            raise AssertionError(f"{exc} — ¿el motor se arrancó sin HELM_TIMEOUT=120?") from exc
        finally:
            lib.save_artifact(evidence, "eventos-tiny.txt", "\n".join(eventos.values()))
            lib.save_artifact(evidence, "salud-small.txt", "\n".join(map(str, salud_s)))
        lib.save_artifact(evidence, "tiny-detail.json", fallido)
        assert any("exceeded quota" in m for m in eventos.values()), "sin eventos 'exceeded quota'"
        assert fallido["state_reason"]
        lib.wait_until(
            lambda: not k8s.motor.namespace_exists(t["namespace"]), 120,
            "rollback: borrado del namespace del testbed tiny",
        )
        assert salud_s and set(salud_s) == {"HEALTHY"}, f"salud del testbed small: {set(salud_s)}"
        _assert_healthy(lib.get_detail(api, auth_s, s_id))

        # flujo nuevo en el testbed sano: UE recreado → registro + sesión PDU + ping
        anterior = lib.find_pod(k8s, ns, lib.ran_selector("ue1"))
        assert anterior is not None
        k8s.core.delete_namespaced_pod(
            anterior.metadata.name, ns, _request_timeout=lib.K8S_TIMEOUT_S
        )

        def recreado() -> bool:
            pod = lib.find_pod(k8s, ns, lib.ran_selector("ue1"))
            return pod is not None and pod.metadata.name != anterior.metadata.name

        lib.wait_until(recreado, 120, "pod nuevo de ue1")
        try:
            lib.verify_ue_attached(k8s, ran, "ue1", subnet)
        finally:
            _save_ran_logs(k8s, evidence, ran)
            _save_core_logs(k8s, evidence, "small", s["namespace"])


# ------------------------------------------------------------------ E2E-4


@pytest.mark.usefixtures("clean_slate")
def test_e2e_4_admission_rejection(api, two_users, k8s, e2e_env, motor_settings, evidence):
    flavor = next(
        f for f in lib.api_json(api, two_users[0], "GET", "/flavors", 200) if f["id"] == "small"
    )
    pedido = (flavor["cpu"], flavor["memory"])
    reserva = (motor_settings.SYSTEM_RESERVE_CPU, motor_settings.SYSTEM_RESERVE_MEM)
    alloc = k8s.motor.get_cluster_allocatable()
    n = lib.admission_n(alloc, reserva, pedido)
    if n < 1:
        pytest.skip("no cabe ni un testbed small en el clúster")
    if lib.pool_size(motor_settings) < n + 1:
        pytest.skip(f"EXTERNAL_IP_POOL tiene menos de {n + 1} IPs: agotaría antes que la admisión")
    usuarios = list(two_users)
    for i in range(len(usuarios), lib.users_needed(n + 1, motor_settings.MAX_TESTBEDS_PER_USER)):
        local, _, dominio = e2e_env.E2E_USER1_EMAIL.partition("@")
        extra = lib.ensure_user(api, f"{local}.extra{i}@{dominio}", e2e_env.E2E_PASSWORD)
        assert not lib.live_testbeds(api, extra)
        usuarios.append(extra)

    sufijo = lib.short_id()
    peticiones = [
        lib.build_testbed_request(f"e2e4-{i}-{sufijo}", e2e_env.E2E_TEMPLATE_ID)
        for i in range(n + 1)
    ]
    with _cleanup(evidence) as cleanup:
        guard = _guard(cleanup, api, k8s, motor_settings.HELM_TIMEOUT)
        creados = [
            (usuarios[i % len(usuarios)], guard.create(usuarios[i % len(usuarios)], peticiones[i]))
            for i in range(n)
        ]
        limite = 600 * math.ceil(n / motor_settings.MAX_CONCURRENT_DEPLOYS)
        fin = time.monotonic() + limite
        for auth, accepted in creados:
            lib.wait_for_state(
                api, auth, accepted["id"], "ACTIVE", max(fin - time.monotonic(), 1), poll_s=2
            )

        auth = usuarios[n % len(usuarios)]
        antes = {t["id"] for t in lib.list_testbeds(api, auth)}
        ns_antes = {x for x in lib.list_namespaces(k8s) if x.startswith("tb-")}
        desde = datetime.utcnow() - timedelta(seconds=5)
        resp = lib.api_request(api, auth, "POST", "/testbeds", json=peticiones[n].body)
        if resp.status_code == 202:  # no debía admitirse: que la limpieza lo elimine
            guard.register(auth, resp.json())
        lib.save_artifact(
            evidence, "rechazo.json",
            {
                "n": n, "allocatable": [str(alloc[0]), alloc[1]], "reserva": reserva,
                "status": resp.status_code, "body": resp.text,
            },
        )
        assert resp.status_code == 409, f"el testbed {n + 1} no fue rechazado: {resp.status_code}"
        body = resp.json()
        assert body["code"] == "INSUFFICIENT_CLUSTER_CAPACITY"
        assert body["capacity"]["requested"] == {"cpu": pedido[0], "memory": pedido[1]}
        assert body["capacity"]["available"] == lib.expected_available(alloc, reserva, pedido, n)
        assert {t["id"] for t in lib.list_testbeds(api, auth)} == antes
        assert {x for x in lib.list_namespaces(k8s) if x.startswith("tb-")} == ns_antes
        assert lib.count_rejections(e2e_env.db_path, auth.user_id, "small", desde) >= 1


# ------------------------------------------------------------------ E2E-5


def _amf(detail: dict[str, Any]) -> dict[str, Any] | None:
    return next((p for p in detail["pods"] if p["cnf"] == "amf" and p["kind"] == "cnf"), None)


KILL_METHODS = (
    ("SIGTERM a PID 1", ["sh", "-c", "kill -TERM 1"]),
    ("SIGKILL a open5gs-amfd", ["sh", "-c", "kill -9 $(pidof open5gs-amfd)"]),
)


def _kill_amf_and_watch(
    api: httpx.Client, auth: lib.Auth, k8s: lib.K8sHandles, detail: dict[str, Any], evidence: Path
) -> None:
    """Mata el proceso del AMF (R-5) y sondea hasta ver restart + DEGRADED → HEALTHY."""

    base = _amf(detail)["restart_count"]  # type: ignore[index]
    muestras: list[lib.HealthSample] = []
    metodos = list(KILL_METHODS)
    usados: list[str] = []
    inicio = time.monotonic()
    siguiente = inicio
    try:
        while time.monotonic() - inicio < 180:
            reiniciado = any(m.restart_count > base for m in muestras)
            if metodos and not reiniciado and time.monotonic() >= siguiente:
                nombre, orden = metodos.pop(0)
                try:
                    codigo, salida = lib.pod_exec(
                        k8s, detail["namespace"], lib.testbed_selector("amf"), orden, 20
                    )
                    usados.append(f"{nombre}: código={codigo} {salida.strip()}")
                except Exception as exc:  # el exec puede cortarse al morir el contenedor
                    usados.append(f"{nombre}: exec interrumpido ({type(exc).__name__})")
                siguiente = time.monotonic() + 60
            actual = lib.get_detail(api, auth, detail["id"])
            amf = _amf(actual)
            muestras.append(lib.HealthSample(
                time.monotonic() - inicio, amf["restart_count"] if amf else base,
                actual["health"], actual["unhealthy_pods"],
            ))
            if lib.liveness_cycle_complete(muestras, base):
                return
            time.sleep(0.5)
        raise AssertionError(
            f"sin ciclo restart + DEGRADED → HEALTHY en 180 s (métodos: {usados}). Si 'kill' no "
            "sirve con esta imagen, usar la alternativa de la liveness probe (spec-fase-6 R-5)"
        )
    finally:
        lib.save_artifact(evidence, "metodo-kill.txt", "\n".join(usados))
        lib.save_artifact(
            evidence, "salud.csv",
            "t_s,restart_count,health,unhealthy\n" + "".join(
                f"{m.t:.1f},{m.restart_count},{m.health},{';'.join(m.unhealthy)}\n"
                for m in muestras
            ),
        )


def _wait_deleted(k8s: lib.K8sHandles, ns: str, pvs: list[str], desde: float) -> float:
    from kubernetes.client.rest import ApiException

    lib.wait_until(
        lambda: not k8s.motor.namespace_exists(ns), 300, f"borrado del namespace {ns}", 1
    )
    ns_s = time.monotonic() - desde

    def sin_pv(name: str) -> bool:
        try:
            k8s.core.read_persistent_volume(name, _request_timeout=lib.K8S_TIMEOUT_S)
        except ApiException as exc:
            if exc.status == 404:
                return True
            raise
        return False

    for pv in pvs:
        lib.wait_until(lambda p=pv: sin_pv(p), 300, f"borrado del PV {pv}", 1)
    return ns_s


@pytest.mark.usefixtures("clean_slate")
def test_e2e_5_liveness_and_delete(api, two_users, k8s, heartbeat, e2e_env, motor_settings,
                                   evidence):
    sufijo = lib.short_id()
    auth = two_users[0]
    req_x = lib.build_testbed_request(f"e2e5-x-{sufijo}", e2e_env.E2E_TEMPLATE_ID)
    req_y = lib.build_testbed_request(f"e2e5-y-{sufijo}", e2e_env.E2E_TEMPLATE_ID)
    with _cleanup(evidence) as cleanup:
        guard = _guard(cleanup, api, k8s, motor_settings.HELM_TIMEOUT)
        x_id = guard.create(auth, req_x)["id"]
        x = lib.wait_for_state(api, auth, x_id, "ACTIVE", 600)
        _assert_healthy(x)
        pvcs = k8s.core.list_namespaced_persistent_volume_claim(
            x["namespace"], _request_timeout=lib.K8S_TIMEOUT_S
        ).items
        pvs = [c.spec.volume_name for c in pvcs if c.spec.volume_name]
        assert pvs, "el testbed no tiene PVC/PV que verificar"

        _kill_amf_and_watch(api, auth, k8s, x, evidence)

        t0 = time.monotonic()
        lib.api_json(api, auth, "DELETE", f"/testbeds/{x_id}", 202)
        lib.wait_for_state(api, auth, x_id, "TERMINATED", 300)
        terminado_s = time.monotonic() - t0
        # inmediatamente: la IP debe reutilizarse aunque el namespace de X aún termine (R-1)
        y = guard.create(auth, req_y)
        pendientes: set[str] = set()

        def observar(_: dict[str, Any]) -> None:
            try:
                pendientes.update(k8s.motor.get_services_without_external_ip(y["namespace"]))
            except Exception:  # el namespace aún no existe o ya se hizo rollback
                pass

        with ThreadPoolExecutor(1) as pool:
            borrado = pool.submit(_wait_deleted, k8s, x["namespace"], pvs, t0)
            ip_y = lib.get_detail(api, auth, y["id"])["external_ip"]
            try:
                detail_y = lib.wait_for_state(
                    api, auth, y["id"], "ACTIVE", 600, on_poll=observar
                )
            except AssertionError as exc:
                raise AssertionError(
                    f"R-1: el testbed creado tras el DELETE no llegó a ACTIVE (IP {ip_y}); "
                    f"Services vistos sin IP externa: {sorted(pendientes)}. {exc}"
                ) from exc
            finally:
                lib.save_artifact(
                    evidence, "reutilizacion-ip.txt",
                    f"ip_x={x['external_ip']} ip_y={ip_y} "
                    f"delete_a_terminated_s={terminado_s:.1f} "
                    f"lb_vistos_sin_ip={sorted(pendientes)}\n",
                )
            namespace_s = borrado.result()
        lib.append_artifact(
            evidence, "reutilizacion-ip.txt", f"delete_a_namespace_borrado_s={namespace_s:.1f}"
        )
        assert detail_y["external_ip"] == x["external_ip"], "A4-3: la IP no se reutilizó"


# ------------------------------------------------------------------ E2E-6


def test_e2e_6_reconciler_after_restart():
    pytest.skip(
        "A6-4/A5-4 validado en F5 sobre el slice: evidencia V-2a, V-2b, V-2c y V-6; requiere "
        "matar y relanzar el proceso del motor (spec-fase-6 §0 #5)"
    )
