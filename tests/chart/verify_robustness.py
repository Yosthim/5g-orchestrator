#!/usr/bin/env python3
"""Tarea 6: comprueba en el render que el release es "quota-ready" y tiene probes.

- Todo contenedor e initContainer (Deployments y Jobs) declara requests y limits de cpu/memoria.
- Todo contenedor de larga vida (Deployments) tiene startup, liveness y readiness probe.
- El consumo que vería una ResourceQuota cabe en el flavor (por defecto "small": 2 CPU, 4Gi),
  tanto en requests como en limits. Regla de Kubernetes por pod:
      efectivo = max(suma(containers), max(initContainers))
  Concurrencia: todos los Deployments + el Job hook más grande (los hooks corren de a uno y un
  Pod terminado (Completed) ya no cuenta para la quota).

Uso: python3 tests/verify_robustness.py [--helm helm] [--cpu 2] [--mem 4Gi]
"""
import argparse, os, subprocess, sys
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))


def cpu_m(v):
    v = str(v)
    return int(v[:-1]) if v.endswith("m") else int(float(v) * 1000)


def mem_mi(v):
    v = str(v)
    for suf, mul in (("Gi", 1024), ("Mi", 1), ("Ki", 1 / 1024)):
        if v.endswith(suf):
            return float(v[:-2]) * mul
    return float(v) / (1024 * 1024)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--helm", default="helm")
    ap.add_argument("--chart", default=os.path.join(HERE, "..", "open5gs-core-full"))
    ap.add_argument("--values", default=os.path.join(HERE, "contract-values.yaml"))
    ap.add_argument("--cpu", default="2")
    ap.add_argument("--mem", default="4Gi")
    a = ap.parse_args()
    out = subprocess.run([a.helm, "template", "tb", a.chart, "-f", a.values],
                         check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d and d["kind"] in ("Deployment", "Job")]
    fails = 0
    rows, dep_tot, job_max = [], [0, 0, 0, 0], [0, 0, 0, 0]

    def need(cond, msg):
        nonlocal fails
        if not cond:
            fails += 1
            print("  FAIL " + msg)

    for d in docs:
        spec = d["spec"]["template"]["spec"]
        name = d["metadata"]["name"]
        sums = [0, 0, 0, 0]  # req cpu, req mem, lim cpu, lim mem
        init_max = [0, 0, 0, 0]
        for kind in ("initContainers", "containers"):
            for c in spec.get(kind, []) or []:
                r = c.get("resources") or {}
                rq, lm = r.get("requests") or {}, r.get("limits") or {}
                ok = all(k in rq for k in ("cpu", "memory")) and all(k in lm for k in ("cpu", "memory"))
                need(ok, f"{name}/{c['name']} ({kind}) sin requests/limits completos: {r}")
                if not ok:
                    continue
                v = [cpu_m(rq["cpu"]), mem_mi(rq["memory"]), cpu_m(lm["cpu"]), mem_mi(lm["memory"])]
                if kind == "containers":
                    sums = [x + y for x, y in zip(sums, v)]
                    if d["kind"] == "Deployment":
                        for p in ("startupProbe", "livenessProbe", "readinessProbe"):
                            need(p in c, f"{name}/{c['name']} sin {p}")
                        need(c.get("livenessProbe", {}).get("initialDelaySeconds", 0) <= 30,
                             f"{name}/{c['name']} liveness initialDelaySeconds alto")
                        for p in ("startupProbe", "livenessProbe", "readinessProbe"):
                            cmd = " ".join(c.get(p, {}).get("exec", {}).get("command", []))
                            need("mongosh" not in cmd and "mongo " not in cmd,
                                 f"{name}/{c['name']} {p} ejecuta mongosh (~14 s CPU por ejecución; gate F1a intento 1)")
                else:
                    init_max = [max(x, y) for x, y in zip(init_max, v)]
        eff = [max(x, y) for x, y in zip(sums, init_max)]
        rows.append((d["kind"], name, eff))
        if d["kind"] == "Deployment":
            dep_tot = [x + y for x, y in zip(dep_tot, eff)]
        else:
            job_max = [max(x, y) for x, y in zip(job_max, eff)]

    print(f"{'objeto':38s} {'req cpu':>8s} {'req mem':>8s} {'lim cpu':>8s} {'lim mem':>8s}")
    for k, n, e in rows:
        print(f"{k[:3]} {n:34s} {e[0]:>7d}m {e[1]:>6.0f}Mi {e[2]:>7d}m {e[3]:>6.0f}Mi")
    tot = [x + y for x, y in zip(dep_tot, job_max)]
    print(f"{'TOTAL concurrente (deploys + job mayor)':38s} {tot[0]:>7d}m {tot[1]:>6.0f}Mi {tot[2]:>7d}m {tot[3]:>6.0f}Mi")
    fc, fm = cpu_m(a.cpu), mem_mi(a.mem)
    print(f"{'flavor':38s} {fc:>7d}m {fm:>6.0f}Mi {fc:>7d}m {fm:>6.0f}Mi")
    need(tot[0] <= fc and tot[2] <= fc, f"CPU excede el flavor ({tot[0]}m req / {tot[2]}m lim > {fc}m)")
    need(tot[1] <= fm and tot[3] <= fm, f"memoria excede el flavor ({tot[1]:.0f}/{tot[3]:.0f}Mi > {fm:.0f}Mi)")
    n_pods = sum(1 for k, _, _ in rows if k == "Deployment")
    print(f"\npods de larga vida: {n_pods}; Jobs hook: {len(rows) - n_pods}")
    print("TODO OK" if fails == 0 else f"{fails} problema(s)")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
