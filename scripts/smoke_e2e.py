"""Humo contra el slice: login → POST → ACTIVE → connection-info → DELETE → TERMINATED.

Uso (motor arrancado y bloque F6 de ``.env`` completo):
    uv run python -m scripts.smoke_e2e
"""

import argparse
import sys
import time

import httpx

from tests.integration import e2e_lib as lib


def main(argv: list[str] | None = None) -> int:
    lib.utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=600, help="segundos hasta ACTIVE")
    args = parser.parse_args(argv)

    cfg = lib.E2EConfig()
    faltan = cfg.missing()
    if faltan:
        print(f"faltan variables en .env: {', '.join(faltan)}", file=sys.stderr)
        return 2
    try:
        with httpx.Client(base_url=cfg.E2E_API_URL, timeout=lib.API_TIMEOUT_S) as api:
            auth = lib.ensure_user(api, cfg.E2E_USER1_EMAIL, cfg.E2E_PASSWORD)
            k8s = lib.build_k8s_handles(cfg.E2E_KUBECONFIG)
            with lib.Cleanup() as cleanup:
                guard = lib.TestbedGuard(api, k8s)
                cleanup.add("testbed de humo", guard.cleanup)
                request = lib.build_testbed_request(f"smoke-{lib.short_id()}", cfg.E2E_TEMPLATE_ID)
                inicio = time.monotonic()
                tb = guard.create(auth, request)
                print(f"202 en {time.monotonic() - inicio:.2f} s: {tb['id']} ({tb['namespace']})")
                detail = lib.wait_for_state(api, auth, tb["id"], "ACTIVE", args.timeout)
                print(f"ACTIVE en {time.monotonic() - inicio:.1f} s, health={detail['health']}")
                info = lib.api_json(
                    api, auth, "GET", f"/testbeds/{tb['id']}/connection-info", 200
                )
                print(f"connection-info: {info['amf_ngap']} {info['upf_gtpu']}")
                inicio = time.monotonic()
            print(f"TERMINATED y namespace borrado en {time.monotonic() - inicio:.1f} s")
    except (AssertionError, httpx.HTTPError) as exc:
        print(f"HUMO EN ROJO: {lib.redact(str(exc))}", file=sys.stderr)
        return 1
    print("HUMO EN VERDE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
