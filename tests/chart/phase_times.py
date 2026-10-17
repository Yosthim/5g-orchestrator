#!/usr/bin/env python3
"""Tiempos por fase de un despliegue (para la evaluación de optimización).

Lee del API (kubectl) los timestamps de cada pod y Job del namespace y los expresa en
segundos desde t0 = creación del primer pod del release:
  - pods:  creado -> Initialized (fin de initContainers) -> Ready
  - Jobs:  startTime -> completionTime (duración del hook)
  - PVC:   creado -> Bound (aprovisionamiento local-path)
Uso: python3 tests/phase_times.py <namespace> [--json]
Nota: resolución de 1 s (los timestamps de Kubernetes no tienen fracciones).
"""
import json, subprocess, sys
from datetime import datetime


def kget(kind, ns):
    out = subprocess.run(["kubectl", "get", kind, "-n", ns, "-o", "json"],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)["items"]


def ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ") if s else None


def cond(obj, typ):
    for c in obj.get("status", {}).get("conditions", []) or []:
        if c["type"] == typ and c["status"] == "True":
            return ts(c.get("lastTransitionTime"))
    return None


def main():
    ns = sys.argv[1]
    pods = kget("pods", ns)
    jobs = kget("jobs", ns)
    pvcs = kget("pvc", ns)
    events = kget("events", ns)
    t0 = min(ts(p["metadata"]["creationTimestamp"]) for p in pods)
    rel = lambda t: None if t is None else int((t - t0).total_seconds())
    rows = []
    for p in pods:
        name = p["metadata"]["labels"].get("app.kubernetes.io/name", p["metadata"]["name"])
        created = ts(p["metadata"]["creationTimestamp"])
        phase = p["status"].get("phase")
        rows.append({"obj": f"pod/{name}", "creado": rel(created), "init": rel(cond(p, "Initialized")),
                     "listo": rel(cond(p, "Ready")), "fase": phase})
    for j in jobs:
        st, ct = ts(j["status"].get("startTime")), ts(j["status"].get("completionTime"))
        rows.append({"obj": f"job/{j['metadata']['name']}", "creado": rel(st), "init": None,
                     "listo": rel(ct), "fase": "Complete" if ct else "Incompleto",
                     "duracion_s": (int((ct - st).total_seconds()) if st and ct else None)})
    for v in pvcs:
        bound = None
        for e in events:
            if e["involvedObject"].get("name") == v["metadata"]["name"] and e.get("reason") == "ProvisioningSucceeded":
                bound = ts(e.get("lastTimestamp") or e.get("eventTime", "")[:19] + "Z")
        rows.append({"obj": f"pvc/{v['metadata']['name']}", "creado": rel(ts(v["metadata"]["creationTimestamp"])),
                     "init": None, "listo": rel(bound), "fase": v["status"].get("phase")})
    rows.sort(key=lambda r: (r["listo"] is None, r["listo"] if r["listo"] is not None else 0))
    if "--json" in sys.argv:
        print(json.dumps({"t0": t0.isoformat() + "Z", "rows": rows}, indent=1)); return
    f = lambda v: "-" if v is None else f"{v:>4d}s"
    print(f"t0 = {t0.isoformat()}Z (creación del primer pod)\n")
    print(f"{'objeto':34s} {'creado':>7s} {'init ok':>7s} {'listo':>7s}  fase")
    for r in rows:
        extra = f"  (duración {r['duracion_s']} s)" if r.get("duracion_s") is not None else ""
        print(f"{r['obj']:34s} {f(r['creado']):>7s} {f(r['init']):>7s} {f(r['listo']):>7s}  {r['fase']}{extra}")
    ready = [r["listo"] for r in rows if r["obj"].startswith("pod/") and r["fase"] == "Running" and r["listo"] is not None]
    done = [r["listo"] for r in rows if r["obj"].startswith("job/") and r["listo"] is not None]
    if ready:
        print(f"\nT_pods  (último pod Ready)      = {max(ready)} s")
    if done:
        print(f"T_total (último hook completado) = {max(done)} s")


if __name__ == "__main__":
    main()
