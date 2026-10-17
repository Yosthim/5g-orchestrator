#!/usr/bin/env python3
"""Resume un experimento de tests/run-experiment.sh: tabla por corrida, media ± desviación
estándar por configuración y comparación batch vs dbctl. Escribe además tiempos.csv.

Uso: python3 tests/summarize_experiment.py experimento/<fecha>
Métricas (segundos; resolución 1 s):
  install  = duración de `helm install --wait` (incluye hooks)
  T_pods   = último pod de larga vida Ready (desde la creación del primer pod)
  job_subs = duración del Job de suscriptores (startTime -> completionTime)
  T_total  = último hook completado = testbed listo para usarse
La corrida de calentamiento (r0) se lista pero no entra en las estadísticas.
Validez: una corrida se marca INVÁLIDA y se excluye si (a) hubo eventos NodeNotReady o (b) el
"latido" (latido.txt, una muestra por segundo) muestra un hueco > 3000 ms: la VM se congeló
(soft lockup por estrangulamiento del anfitrión) y la corrida midió el entorno, no el chart.
"""
import csv, os, re, statistics as st, sys

CFG = {"A": ("batch", 2), "B": ("batch", 10), "C": ("dbctl", 2), "D": ("dbctl", 10)}


GAP_MS = 3000


def max_gap(path):
    try:
        v = [int(x) for x in open(path).read().split() if x.strip().isdigit()]
        return max(v) if v else None
    except FileNotFoundError:
        return None


def grab(path, pattern, cast=int):
    try:
        m = re.search(pattern, open(path, encoding="utf-8", errors="replace").read())
        return cast(m.group(1)) if m else None
    except FileNotFoundError:
        return None


def main():
    exp = sys.argv[1]
    rows = []
    for d in sorted(os.listdir(exp)):
        m = re.fullmatch(r"([ABCD])-r(\d+)", d)
        if not m or not os.path.isdir(os.path.join(exp, d)):
            continue
        p = os.path.join(exp, d)
        cfg, rep = m.group(1), int(m.group(2))
        res = open(os.path.join(p, "resumen.txt"), encoding="utf-8").read() if os.path.exists(os.path.join(p, "resumen.txt")) else ""
        rows.append({
            "cfg": cfg, "rep": rep, "metodo": CFG[cfg][0], "subs": CFG[cfg][1],
            "install": grab(os.path.join(p, "03-helm-install.txt"), r"duración install: (\d+) s"),
            "T_pods": grab(os.path.join(p, "04-tiempos.txt"), r"T_pods .*= (\d+) s"),
            "job_subs": grab(os.path.join(p, "04-tiempos.txt"), r"job/\S+-subscribers.*duración (\d+) s"),
            "T_total": grab(os.path.join(p, "04-tiempos.txt"), r"T_total .*= (\d+) s"),
            "pass": res.count("PASS"), "fail": res.count("FAIL"),
            "nodo_notready": bool(grab(os.path.join(p, "04-events.txt"), r"(NodeNotReady)", str)),
            "hueco_ms": max_gap(os.path.join(p, "latido.txt")),
        })
        r = rows[-1]
        r["valida"] = (not r["nodo_notready"]) and (r["hueco_ms"] is None or r["hueco_ms"] <= GAP_MS)
    keys = ["install", "T_pods", "job_subs", "T_total"]
    with open(os.path.join(exp, "tiempos.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["cfg", "rep", "metodo", "subs"] + keys + ["pass", "fail", "nodo_notready", "hueco_ms", "valida"])
        w.writeheader(); w.writerows(rows)

    fmt = lambda v: "-" if v is None else str(v)
    print(f"# Experimento de tiempos — {os.path.basename(exp)}\n")
    print("## Corridas\n")
    print("| cfg | rep | método | subs | install (s) | T_pods (s) | Job subs (s) | T_total (s) | PASS/FAIL | hueco máx (ms) | válida |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        tag = " (calentamiento)" if r["rep"] == 0 else ""
        why = [w for w, c in (("NodeNotReady", r["nodo_notready"]),
                              ("congelamiento", r["hueco_ms"] is not None and r["hueco_ms"] > GAP_MS)) if c]
        val = "sí" if r["valida"] else f"**NO** ({', '.join(why)})"
        print(f"| {r['cfg']} | {r['rep']}{tag} | {r['metodo']} | {r['subs']} | {fmt(r['install'])} | {fmt(r['T_pods'])} | "
              f"{fmt(r['job_subs'])} | {fmt(r['T_total'])} | {r['pass']}/{r['fail']} | {fmt(r['hueco_ms'])} | {val} |")

    def agg(cfg, k):
        v = [r[k] for r in rows if r["cfg"] == cfg and r["rep"] > 0 and r[k] is not None and r["fail"] == 0 and r["valida"]]
        if not v:
            return None, None, 0
        return st.mean(v), (st.stdev(v) if len(v) > 1 else 0.0), len(v)

    inval = [f"{r['cfg']}-r{r['rep']}" for r in rows if not r["valida"]]
    if inval:
        print(f"\n> Corridas inválidas (VM congelada durante la medición: NodeNotReady o latido > {GAP_MS} ms), excluidas: {', '.join(inval)}")
    print("\n## Media ± desviación estándar (solo corridas válidas y sin FAIL, sin calentamiento)\n")
    print("| cfg | método | subs | n | install | T_pods | Job subs | T_total |")
    print("|---|---|---|---|---|---|---|---|")
    stats = {}
    for c in "ABCD":
        cells, n = [], 0
        for k in keys:
            m, s, n_ = agg(c, k); n = max(n, n_)
            stats[(c, k)] = m
            cells.append("-" if m is None else f"{m:.1f} ± {s:.1f}")
        print(f"| {c} | {CFG[c][0]} | {CFG[c][1]} | {n} | " + " | ".join(cells) + " |")

    print("\n## Comparación dbctl / batch (cociente de medias del Job de suscriptores y de T_total)\n")
    for subs, (b, d) in ((2, ("A", "C")), (10, ("B", "D"))):
        for k in ("job_subs", "T_total"):
            mb, md = stats.get((b, k)), stats.get((d, k))
            if mb and md:
                print(f"- {subs} suscriptores, {k}: dbctl {md:.1f} s vs batch {mb:.1f} s -> "
                      f"x{md / mb:.2f} ({100 * (md - mb) / md:.0f} % menos con batch)")
    # costo marginal por suscriptor (pendiente entre 2 y 10 subs)
    for meth, (lo, hi) in (("batch", ("A", "B")), ("dbctl", ("C", "D"))):
        a, b = stats.get((lo, "job_subs")), stats.get((hi, "job_subs"))
        if a is not None and b is not None:
            print(f"- costo marginal por suscriptor ({meth}): {(b - a) / 8:.1f} s/suscriptor")


if __name__ == "__main__":
    main()
