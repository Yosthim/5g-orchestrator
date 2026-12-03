"""Métricas de la spec-fase-6 §1.2 → ``results/metrics-<ts>.csv``.

Uso (motor arrancado, slice accesible, sin testbeds activos):
    uv run python -m scripts.collect_metrics
"""

import argparse
import csv
import math
import statistics
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from app.orchestration.k8s_client import parse_k8s_quantity
from tests.integration import e2e_lib as lib

CSV_FIELDS = ("metrica", "escenario", "sujeto", "muestra", "valor", "unidad", "nota")
LATENCY_CLIENTS = (1, 5, 10)
LATENCY_REQUESTS = 50


def parse_usage(quantity: str) -> Decimal:
    """Cantidad de ``metrics.k8s.io``: añade ``n`` y ``u`` a lo que entiende el motor."""

    for sufijo, factor in (("n", Decimal("1e-9")), ("u", Decimal("1e-6"))):
        if quantity.endswith(sufijo):
            return Decimal(quantity[:-1]) * factor
    return Decimal(parse_k8s_quantity(quantity))


def percentile(values: Sequence[float], p: float) -> float:
    """Percentil por rango más cercano."""

    ordenados = sorted(values)
    return ordenados[max(math.ceil(p / 100 * len(ordenados)), 1) - 1]


def summarize(values: Sequence[float]) -> dict[str, float]:
    return {
        "media": statistics.fmean(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
    }


def row(
    metrica: str, escenario: str, sujeto: str, valor: Any, unidad: str,
    muestra: int | str = "", nota: str = "",
) -> dict[str, Any]:
    if isinstance(valor, float):
        valor = round(valor, 4)
    return dict(zip(CSV_FIELDS, (metrica, escenario, sujeto, muestra, valor, unidad, nota),
                    strict=True))


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows({k: lib.redact(str(v)) for k, v in r.items()} for r in rows)


def measure_provisioning(
    api_url: str,
    auth: lib.Auth | Sequence[lib.Auth],
    payload: dict[str, Any],
    parallel: int,
    *,
    guard: lib.TestbedGuard | None = None,
    timeout_s: float = 900,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Latencia del ``202`` (C1) y tiempo ``202 → ACTIVE`` (C3) de ``parallel`` despliegues.

    ``payload`` es la plantilla del cuerpo (``name`` recibe un sufijo); varios ``auth``
    reparten los despliegues. No lanza por un testbed fallido: lo informa en ``error``.
    No elimina nada (ver :func:`measure_deletion` y ``guard``).
    """

    auths = [auth] if isinstance(auth, lib.Auth) else list(auth)

    def uno(i: int) -> dict[str, Any]:
        quien = auths[i % len(auths)]
        res: dict[str, Any] = {
            "auth": quien, "testbed_id": None, "namespace": None,
            "post_s": None, "active_s": None, "error": None,
        }
        with httpx.Client(base_url=api_url, timeout=lib.API_TIMEOUT_S, transport=transport) as api:
            body = {**payload, "name": f"{payload['name']}-{i}"}
            inicio = time.monotonic()
            try:
                resp = lib.api_request(api, quien, "POST", "/testbeds", json=body)
                res["post_s"] = time.monotonic() - inicio
                if resp.status_code != 202:
                    res["error"] = lib.redact(f"POST {resp.status_code} {resp.text}")
                    return res
                accepted = resp.json()
                if guard:
                    guard.register(quien, accepted)
                for sub in accepted.get("subscribers", []):
                    lib.register_secret(sub["k"], sub["opc"])
                res.update(
                    testbed_id=accepted["id"], namespace=accepted["namespace"],
                    subscribers=accepted.get("subscribers", []),
                )
                lib.wait_for_state(api, quien, accepted["id"], "ACTIVE", timeout_s)
                res["active_s"] = time.monotonic() - inicio - res["post_s"]
            except (AssertionError, httpx.HTTPError) as exc:
                res["error"] = lib.redact(str(exc))
        return res

    with ThreadPoolExecutor(parallel) as pool:
        return list(pool.map(uno, range(parallel)))


def measure_deletion(
    api_url: str, auth_by_tb: dict[str, lib.Auth], k8s: lib.K8sHandles, timeout_s: float = 300
) -> list[dict[str, Any]]:
    """Tiempo ``DELETE → TERMINATED`` y hasta el borrado del namespace, sondeando cada 1 s."""

    def uno(item: tuple[str, lib.Auth]) -> dict[str, Any]:
        tb_id, auth = item
        res: dict[str, Any] = {
            "testbed_id": tb_id, "terminated_s": None, "namespace_s": None, "error": None,
        }
        with httpx.Client(base_url=api_url, timeout=lib.API_TIMEOUT_S) as api:
            try:
                ns = lib.get_detail(api, auth, tb_id)["namespace"]
                inicio = time.monotonic()
                lib.api_json(api, auth, "DELETE", f"/testbeds/{tb_id}", 202)
                lib.wait_for_state(api, auth, tb_id, "TERMINATED", timeout_s)
                res["terminated_s"] = time.monotonic() - inicio
                lib.wait_until(
                    lambda: not k8s.motor.namespace_exists(ns), timeout_s,
                    f"borrado del namespace {ns}", 1,
                )
                res["namespace_s"] = time.monotonic() - inicio
            except (AssertionError, httpx.HTTPError) as exc:
                res["error"] = lib.redact(str(exc))
        return res

    if not auth_by_tb:
        return []
    with ThreadPoolExecutor(len(auth_by_tb)) as pool:
        return list(pool.map(uno, auth_by_tb.items()))


def _usage(k8s: lib.K8sHandles, namespace: str) -> tuple[Decimal, Decimal, int]:
    data = k8s.custom.list_namespaced_custom_object(
        "metrics.k8s.io", "v1beta1", namespace, "pods", _request_timeout=lib.K8S_TIMEOUT_S
    )
    cpu, mem = Decimal(0), Decimal(0)
    for pod in data.get("items", []):
        for c in pod["containers"]:
            cpu += parse_usage(c["usage"]["cpu"])
            mem += parse_usage(c["usage"]["memory"])
    return cpu, mem, len(data.get("items", []))


def sample_namespace_usage(
    k8s: lib.K8sHandles, namespace: str, seconds: int = 60, every: int = 10
) -> list[dict[str, Any]]:
    """CPU (cores) y memoria (bytes) del namespace: una muestra cada ``every`` s (R-4)."""

    lib.wait_until(lambda: _usage(k8s, namespace)[2], 180, f"primeras métricas de {namespace}", 5)
    muestras = []
    total = max(seconds // every, 1)
    for i in range(total):
        cpu, mem, pods = _usage(k8s, namespace)
        muestras.append({"muestra": i + 1, "cpu_cores": float(cpu), "mem_bytes": int(mem),
                         "pods": pods})
        if i + 1 < total:
            time.sleep(every)
    return muestras


def api_latency(
    api_url: str,
    auth: lib.Auth,
    tb_id: str,
    clients: int,
    requests: int,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """``clients`` concurrentes × ``requests`` peticiones a cada endpoint; media, p50 y p95 (ms)."""

    resultado: dict[str, Any] = {"clients": clients, "requests": requests, "endpoints": {}}
    for nombre, url in (("GET /testbeds/{id}", f"/testbeds/{tb_id}"), ("GET /flavors", "/flavors")):

        def cliente(_: int, url: str = url) -> tuple[list[float], int]:
            tiempos, errores = [], 0
            with httpx.Client(
                base_url=api_url, timeout=lib.API_TIMEOUT_S, transport=transport
            ) as api:
                for _n in range(requests):
                    inicio = time.perf_counter()
                    try:
                        ok = api.get(url, headers=auth.headers).status_code == 200
                    except httpx.HTTPError:
                        ok = False
                    if ok:
                        tiempos.append((time.perf_counter() - inicio) * 1000)
                    else:
                        errores += 1
            return tiempos, errores

        with ThreadPoolExecutor(clients) as pool:
            partes = list(pool.map(cliente, range(clients)))
        tiempos = [t for p, _ in partes for t in p]
        resultado["endpoints"][nombre] = {
            **(summarize(tiempos) if tiempos else {}),
            "ok": len(tiempos),
            "errores": sum(e for _, e in partes),
        }
    return resultado


def _provisioning_rows(escenario: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in results:
        sujeto = r["testbed_id"] or r["auth"].email.split("@")[0]
        if r["post_s"] is not None:
            rows.append(row("post_202", escenario, sujeto, r["post_s"], "s"))
        if r["active_s"] is not None:
            rows.append(row("202_a_active", escenario, sujeto, r["active_s"], "s"))
        if r["error"]:
            rows.append(row("error", escenario, sujeto, "", "", nota=r["error"][:300]))
    return rows


def _deletion_rows(escenario: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in results:
        for clave, metrica in (
            ("terminated_s", "delete_a_terminated"),
            ("namespace_s", "delete_a_namespace_borrado"),
        ):
            if r[clave] is not None:
                rows.append(row(metrica, escenario, r["testbed_id"], r[clave], "s"))
        if r["error"]:
            rows.append(row("error", escenario, r["testbed_id"], "", "", nota=r["error"][:300]))
    return rows


def _preconditions(cfg: lib.E2EConfig) -> tuple[list[str], int, lib.K8sHandles | None]:
    """``(problemas, despliegues simultáneos que caben, handles)``."""

    problemas = lib.check_environment(cfg)
    if problemas:
        return problemas, 0, None
    settings = lib.load_motor_settings()
    k8s = lib.build_k8s_handles(cfg.E2E_KUBECONFIG)
    restos = lib.leftovers(cfg.db_path, lib.list_namespaces(k8s))
    if restos:
        return [f"limpia antes de medir: {'; '.join(restos)}"], 0, None
    try:
        k8s.custom.list_cluster_custom_object(
            "metrics.k8s.io", "v1beta1", "nodes", _request_timeout=lib.K8S_TIMEOUT_S
        )
    except Exception as exc:
        return [f"metrics-server no responde en metrics.k8s.io ({type(exc).__name__})"], 0, None
    caben = lib.admission_n(
        k8s.motor.get_cluster_allocatable(),
        (settings.SYSTEM_RESERVE_CPU, settings.SYSTEM_RESERVE_MEM),
        ("2", "4Gi"),  # flavor small
    )
    paralelo = min(3, caben, lib.pool_size(settings), 2 * settings.MAX_TESTBEDS_PER_USER)
    if paralelo < 1:
        return ["no cabe ni un testbed small"], 0, None
    return [], paralelo, k8s


def _measure_all(
    cfg: lib.E2EConfig, k8s: lib.K8sHandles, paralelo: int, rows: list[dict[str, Any]]
) -> None:
    with httpx.Client(base_url=cfg.E2E_API_URL, timeout=lib.API_TIMEOUT_S) as api:
        auths = [
            lib.ensure_user(api, e, cfg.E2E_PASSWORD)
            for e in (cfg.E2E_USER1_EMAIL, cfg.E2E_USER2_EMAIL)
        ]
        sufijo = lib.short_id()
        with lib.Cleanup() as cleanup:
            latido = lib.Heartbeat(k8s)
            cleanup.add("pod de latido", latido.stop)
            latido.start()
            marca = latido.mark()
            guard = lib.TestbedGuard(api, k8s)
            cleanup.add("testbeds de métricas", guard.cleanup)

            # 1 despliegue: tiempos, consumo en reposo con UEs y latencia de la API
            peticion = lib.build_testbed_request(f"met1-{sufijo}", cfg.E2E_TEMPLATE_ID)
            uno = measure_provisioning(
                cfg.E2E_API_URL, auths[0], peticion.body, 1, guard=guard
            )
            rows += _provisioning_rows("1_simultaneo", uno)
            if uno[0]["error"]:
                raise AssertionError(uno[0]["error"])
            tb_id = uno[0]["testbed_id"]
            lib.absorb_generated_keys(peticion, uno[0])
            detail = lib.get_detail(api, auths[0], tb_id)
            info = lib.api_json(api, auths[0], "GET", f"/testbeds/{tb_id}/connection-info", 200)
            ns_ran = "ran-metricas"
            cleanup.add(f"namespace {ns_ran}", lambda: lib.delete_namespace(k8s, ns_ran))
            ran = lib.deploy_ueransim(
                k8s, lib.ran_values(info, detail, peticion.keys), ns=ns_ran, gnb_ip=lib.GNB_A
            )
            for ue in ran.ue_by_imsi.values():
                lib.verify_ue_attached(k8s, ran, ue, detail["network_config"]["ue_subnet"])
            time.sleep(30)  # reposo tras el registro
            for m in sample_namespace_usage(k8s, detail["namespace"]):
                nota = f"{len(ran.ue_by_imsi)} UEs registrados, {m['pods']} pods"
                for metrica, clave, unidad in (
                    ("cpu_namespace", "cpu_cores", "cores"),
                    ("memoria_namespace", "mem_bytes", "bytes"),
                ):
                    rows.append(row(metrica, "reposo", tb_id, m[clave], unidad, m["muestra"], nota))
            for clientes in LATENCY_CLIENTS:
                lib.login(api, auths[0])
                lat = api_latency(cfg.E2E_API_URL, auths[0], tb_id, clientes, LATENCY_REQUESTS)
                for endpoint, datos in lat["endpoints"].items():
                    nota = f"ok={datos['ok']} errores={datos['errores']}"
                    for estadistico in ("media", "p50", "p95"):
                        if estadistico in datos:
                            rows.append(row(
                                f"latencia_api_{estadistico}", f"{clientes}_clientes", endpoint,
                                datos[estadistico], "ms", nota=nota,
                            ))
            lib.delete_namespace(k8s, ns_ran)
            rows += _deletion_rows(
                "1_simultaneo", measure_deletion(cfg.E2E_API_URL, {tb_id: auths[0]}, k8s)
            )

            # 3 despliegues simultáneos (o los que quepan)
            escenario = f"{paralelo}_simultaneos"
            if paralelo < 3:
                rows.append(row("nota", escenario, "", paralelo, "despliegues",
                                nota="no caben 3: capacidad, pool de IPs o límite por usuario"))
            varios = measure_provisioning(
                cfg.E2E_API_URL, auths, {**peticion.body, "name": f"met3-{sufijo}"},
                paralelo, guard=guard,
            )
            rows += _provisioning_rows(escenario, varios)
            activos = {
                r["testbed_id"]: r["auth"] for r in varios if r["testbed_id"] and not r["error"]
            }
            rows += _deletion_rows(escenario, measure_deletion(cfg.E2E_API_URL, activos, k8s))

            pod_ms, local_ms = latido.gaps_since(marca)
            for sujeto, hueco in (("pod", pod_ms), ("local", local_ms)):
                rows.append(row("latido_hueco_max", "corrida", sujeto, hueco, "ms"))
            if max(pod_ms, local_ms) > lib.MAX_GAP_MS:
                raise AssertionError(
                    f"CORRIDA INVÁLIDA: latido pod={pod_ms:.0f} ms local={local_ms:.0f} ms"
                )


def main(argv: list[str] | None = None) -> None:
    lib.utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="ruta del CSV (por defecto results/metrics-<ts>.csv)")
    args = parser.parse_args(argv)

    cfg = lib.E2EConfig()
    problemas, paralelo, k8s = _preconditions(cfg)
    if problemas or k8s is None:
        print("precondiciones no cumplidas: " + " | ".join(problemas), file=sys.stderr)
        sys.exit(2)
    salida = Path(args.out) if args.out else (
        lib.REPO_ROOT / "results" / f"metrics-{datetime.now():%Y%m%d-%H%M%S}.csv"
    )
    rows: list[dict[str, Any]] = []
    fallo = None
    try:
        _measure_all(cfg, k8s, paralelo, rows)
    except (AssertionError, httpx.HTTPError) as exc:
        fallo = lib.redact(str(exc))
    finally:
        write_csv(salida, rows)  # los resultados parciales no se pierden
        print(f"CSV: {salida} ({len(rows)} filas)")
    errores = [r for r in rows if r["metrica"] == "error"]
    if fallo or errores:
        print(f"medición incompleta: {fallo or errores[0]['nota']}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
