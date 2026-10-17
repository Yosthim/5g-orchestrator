#!/usr/bin/env bash
# Experimento de tiempos de despliegue: método de aprovisionamiento x número de suscriptores.
#
#   A = batch, 2 subs     B = batch, 10 subs     C = dbctl, 2 subs     D = dbctl, 10 subs
#
# Diseño:
# - Mismos recursos en todas las corridas (Job subscribers: limit 200m CPU), mismo chart.
# - Plazo del Job (3600 s) y --timeout de helm (60m) iguales para TODAS las configuraciones:
#   solo existen para que dbctl pueda terminar y medirse; no aceleran ni frenan nada.
# - 1 corrida de calentamiento (A, se descarta) para cargar cachés de imágenes y de disco.
# - Orden INTERCALADO (A B C D, A B C D, ...): una deriva lenta del rendimiento de la VM se
#   reparte entre configuraciones en vez de sesgar a una.
# - Entre corridas: helm uninstall + borrado del namespace (cada corrida parte de cero).
#
# Uso (en la VM, desde f1a/):   bash tests/run-experiment.sh [REPETICIONES]      (por defecto 3)
# Duración estimada con 3 repeticiones: ~45 min a 1 h. No uses la VM para otra cosa mientras corre.
# Validez: durante cada corrida un "latido" anota cada segundo el tiempo transcurrido
# (latido.txt, ms). Si la VM se congela (soft lockup por estrangulamiento del anfitrión),
# aparece un hueco; summarize_experiment.py invalida corridas con huecos > 3 s o NodeNotReady.
# Resultado: experimento/<fecha>/  (una carpeta de evidencia por corrida + resumen.md + tiempos.csv)
set -uo pipefail
cd "$(dirname "$0")/.."
REPS=${1:-3}; NS=tb-prueba; REL=tb1
EXP=experimento/$(date +%Y%m%d-%H%M%S); mkdir -p "$EXP"
declare -A VALS=( [A]=valores-prueba.yaml [B]=tests/valores-10subs.yaml [C]=valores-prueba.yaml [D]=tests/valores-10subs.yaml )
declare -A METH=( [A]=batch [B]=batch [C]=dbctl [D]=dbctl )

if ! helm list -n default >/dev/null 2>&1; then echo "ERROR: helm sin kubeconfig (ver gate-install.sh)"; exit 2; fi

teardown() {
  helm uninstall "$REL" -n "$NS" >/dev/null 2>&1 || true
  kubectl delete namespace "$NS" --wait --ignore-not-found >/dev/null 2>&1 || true
}

run() {  # $1 = configuración, $2 = repetición
  local cfg=$1 rep=$2 t0 t1 rc
  teardown
  mkdir -p "$EXP/$cfg-r$rep"
  # latido: intervalo real entre muestras de 1 s (en ms); un congelamiento deja un hueco grande
  ( prev=$(date +%s%N); while :; do sleep 1; now=$(date +%s%N); echo $(( (now-prev)/1000000 )); prev=$now; done ) \
    > "$EXP/$cfg-r$rep/latido.txt" 2>/dev/null &
  local hb=$!
  t0=$(date +%s)
  OUT="$EXP/$cfg-r$rep" VALUES="${VALS[$cfg]}" SKIP_STATIC=1 SKIP_TOP=1 TIMEOUT=60m \
    EXTRA_ARGS="--set subscribersJob.method=${METH[$cfg]} --set subscribersJob.activeDeadlineSeconds=3600" \
    bash tests/gate-install.sh > "$EXP/$cfg-r$rep.log" 2>&1
  rc=$?; t1=$(date +%s)
  kill "$hb" 2>/dev/null; wait "$hb" 2>/dev/null
  local gap; gap=$(sort -n "$EXP/$cfg-r$rep/latido.txt" | tail -1)
  printf '%s  %-3s r%-2s método=%-5s subs=%-2s  rc=%s (%s FAIL)  %4ss de pared  hueco máx %sms\n' \
    "$(date +%H:%M:%S)" "$cfg" "$rep" "${METH[$cfg]}" \
    "$(grep -c imsi "${VALS[$cfg]}")" "$rc" "$rc" "$((t1-t0))" "${gap:-?}" | tee -a "$EXP/progreso.txt"
}

{ echo "inicio: $(date -Is)  repeticiones: $REPS"; uname -r; kubectl get nodes -o wide | tail -1; } > "$EXP/00-entorno.txt"
echo "== calentamiento (A, se descarta)"; run A 0
for r in $(seq 1 "$REPS"); do
  for c in A B C D; do run "$c" "$r"; done
done
teardown
echo "fin: $(date -Is)" >> "$EXP/00-entorno.txt"
python3 tests/summarize_experiment.py "$EXP" | tee "$EXP/resumen.md"
