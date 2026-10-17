#!/usr/bin/env bash
# Gate F1a — parte 1: instala el chart en un namespace de prueba y reúne la evidencia.
# Uso (en la VM, desde la carpeta f1a/):   bash tests/gate-install.sh
# Variables opcionales: NS=tb-prueba REL=tb1 VALUES=valores-prueba.yaml TIMEOUT=10m
#   OUT=<carpeta>   SKIP_STATIC=1 (omite paso 1)   SKIP_TOP=1 (omite paso 8; usado por run-experiment.sh)
# Deja todo en evidencia/<fecha>/ y un resumen PASS/FAIL en evidencia/<fecha>/resumen.txt.
set -uo pipefail
cd "$(dirname "$0")/.."
NS=${NS:-tb-prueba}; REL=${REL:-tb1}; VALUES=${VALUES:-valores-prueba.yaml}; TIMEOUT=${TIMEOUT:-10m}
EXTRA_ARGS=${EXTRA_ARGS:-}   # p. ej. EXTRA_ARGS="--set subscribersJob.method=dbctl"
CHART=open5gs-core-full; VER=$(awk '/^version:/{print $2}' $CHART/Chart.yaml)
OUT=${OUT:-evidencia/$(date +%Y%m%d-%H%M%S)}; mkdir -p "$OUT" dist
SKIP_STATIC=${SKIP_STATIC:-0}; SKIP_TOP=${SKIP_TOP:-0}
NSUBS=$(python3 -c "import yaml,sys; print(len(yaml.safe_load(open(sys.argv[1])).get('subscribers') or []))" "$VALUES")
PASS=0; FAILS=0
ok()   { echo "PASS  $*" | tee -a "$OUT/resumen.txt"; PASS=$((PASS+1)); }
bad()  { echo "FAIL  $*" | tee -a "$OUT/resumen.txt"; FAILS=$((FAILS+1)); }
chk()  { local msg=$1; shift; if "$@" >/dev/null 2>&1; then ok "$msg"; else bad "$msg"; fi; }
step() { echo; echo "=== $*"; }

step "0. Entorno"
# Helm no usa el kubeconfig implícito del kubectl de K3s (/etc/rancher/k3s/k3s.yaml):
# necesita $KUBECONFIG o ~/.kube/config. Comprobarlo antes de hacer nada.
if ! helm list -n default >/dev/null 2>&1; then
  echo "ERROR: helm no alcanza el clúster (sin kubeconfig). Solución:"
  echo "  mkdir -p ~/.kube && sudo cp /etc/rancher/k3s/k3s.yaml ~/.kube/config"
  echo "  sudo chown \"\$USER\": ~/.kube/config && chmod 600 ~/.kube/config"
  exit 2
fi
{ date -Is; uname -r; kubectl version 2>/dev/null | head -2; helm version --short; } | tee "$OUT/00-entorno.txt"
sudo -n k3s crictl images 2>/dev/null | grep -E 'open5gs|mongo|busybox' | tee "$OUT/00-imagenes.txt"

step "1. Verificaciones estáticas (render)"
if [ "$SKIP_STATIC" != 1 ]; then
python3 tests/verify_contract.py --helm helm   > "$OUT/01-verify_contract.txt" 2>&1; chk "verify_contract.py"   grep -q "TODO OK" "$OUT/01-verify_contract.txt"
python3 tests/verify_robustness.py --helm helm > "$OUT/01-verify_robustness.txt" 2>&1; chk "verify_robustness.py" grep -q "TODO OK" "$OUT/01-verify_robustness.txt"
helm lint $CHART -f $CHART/ci/lint-values.yaml > "$OUT/01-lint.txt" 2>&1; chk "helm lint" grep -q "0 chart(s) failed" "$OUT/01-lint.txt"
helm template $REL $CHART -n "$NS" -f "$VALUES" > "$OUT/01-render.yaml" 2>"$OUT/01-template.err"; chk "helm template" test -s "$OUT/01-render.yaml"
else echo "(omitido: SKIP_STATIC=1)"; fi

step "2. Empaquetado"
helm package $CHART -d dist | tee "$OUT/02-package.txt"
( cd dist && sha256sum "$CHART-$VER.tgz" ) | tee "$OUT/02-sha256.txt"
PKG=dist/$CHART-$VER.tgz; chk "helm package -> $PKG" test -f "$PKG"

step "3. Instalación (helm install --wait, incluye hooks subscribers y core-ready)"
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
T0=$(date +%s)
echo "values=$VALUES extra=[$EXTRA_ARGS]" | tee "$OUT/03-helm-install.txt"
# shellcheck disable=SC2086
helm install "$REL" "$PKG" -n "$NS" -f "$VALUES" $EXTRA_ARGS --wait --timeout "$TIMEOUT" 2>&1 | tee -a "$OUT/03-helm-install.txt"
RC=${PIPESTATUS[0]}; T1=$(date +%s)
echo "duración install: $((T1-T0)) s (rc=$RC)" | tee -a "$OUT/03-helm-install.txt"
if [ "$RC" -eq 0 ]; then ok "helm install en $((T1-T0)) s"; else bad "helm install (rc=$RC) — revisar 03-helm-install.txt y 04-*"; fi

step "4. Estado del release"
helm status "$REL" -n "$NS"                      > "$OUT/04-helm-status.txt" 2>&1
kubectl get pods,jobs -n "$NS" -o wide           | tee "$OUT/04-pods.txt"
kubectl get svc,pvc -n "$NS" -o wide              > "$OUT/04-svc-pvc.txt" 2>&1
kubectl get events -n "$NS" --sort-by=.lastTimestamp > "$OUT/04-events.txt" 2>&1
NOTREADY=$(kubectl get pods -n "$NS" -o json | python3 -c '
import json,sys
bad=[]
for p in json.load(sys.stdin)["items"]:
    ph=p["status"]["phase"]; cs=p["status"].get("containerStatuses",[])
    if ph=="Succeeded": continue
    if ph!="Running" or not all(c["ready"] for c in cs): bad.append(p["metadata"]["name"])
print(" ".join(bad))')
[ -z "$NOTREADY" ] && ok "todos los pods Ready (o Jobs Completed)" || bad "pods no listos: $NOTREADY"
RESTARTS=$(kubectl get pods -n "$NS" -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.restartCount}{"\n"}{end}{end}' | awk '{s+=$1} END{print s+0}')
[ "$RESTARTS" -eq 0 ] && ok "0 reinicios en el release" || bad "$RESTARTS reinicio(s) — revisar 05-logs-*-previous"
NGAP=$(kubectl get svc "$REL-amf-ngap" -n "$NS" -o jsonpath='{.spec.type}/{.spec.ports[0].protocol}/{.spec.ports[0].nodePort}')
[ "$NGAP" = "NodePort/SCTP/30412" ] && ok "Service NGAP $NGAP" || bad "Service NGAP = $NGAP (esperado NodePort/SCTP/30412)"

step "4b. Tiempos por fase (desde la creación del primer pod)"
python3 tests/phase_times.py "$NS" | tee "$OUT/04-tiempos.txt"

step "5. Logs"
for d in amf smf upf nrf scp ausf udm udr pcf nssf bsf mongodb; do
  kubectl logs -n "$NS" "deploy/$REL-$d" --all-containers --prefix > "$OUT/05-logs-$d.txt" 2>&1
  kubectl logs -n "$NS" "deploy/$REL-$d" --all-containers --prefix --previous > "$OUT/05-logs-$d-previous.txt" 2>/dev/null || rm -f "$OUT/05-logs-$d-previous.txt"
done
kubectl logs -n "$NS" "job/$REL-subscribers" --all-containers --prefix > "$OUT/05-logs-job-subscribers.txt" 2>&1
kubectl logs -n "$NS" "job/$REL-core-ready"  > "$OUT/05-logs-job-core-ready.txt" 2>&1
chk "AMF: ngap_server() escuchando"            grep -q "ngap_server()" "$OUT/05-logs-amf.txt"
chk "AMF: registrada en el NRF"                grep -q "NF registered \[Heartbeat" "$OUT/05-logs-amf.txt"
chk "SMF: PFCP associated (SMF-UPF)"           grep -q "PFCP associated" "$OUT/05-logs-smf.txt"
chk "UPF: PFCP associated"                     grep -q "PFCP associated" "$OUT/05-logs-upf.txt"
chk "PFCP estable: 0 'de-associated' en el SMF" bash -c "! grep -q 'de-associated' '$OUT/05-logs-smf.txt'"
chk "MongoDB sin fallos de readiness/liveness" bash -c "! grep -E -q 'mongodb.*(Readiness|Liveness) probe failed' '$OUT/04-events.txt'"
chk "UPF: gtp_server() en 2152"                grep -q "gtp_server().*:2152" "$OUT/05-logs-upf.txt"
chk "UPF tun-create: ogstun + ip_forward=1"    grep -q "ip_forward=1" "$OUT/05-logs-upf.txt"
chk "UPF tun-create: MASQUERADE del ueSubnet"  grep -q "MASQUERADE" "$OUT/05-logs-upf.txt"
chk "Job subscribers OK"                       grep -q "\[subscribers\] OK" "$OUT/05-logs-job-subscribers.txt"
chk "Job core-ready OK"                        grep -q "\[core-ready\] OK" "$OUT/05-logs-job-core-ready.txt"

step "6. Base de suscriptores (sin K/OPc)"
kubectl exec -n "$NS" "deploy/$REL-mongodb" -- mongosh --quiet open5gs --eval \
  'db.subscribers.find({}, {_id:0, imsi:1, "slice.sst":1, "slice.sd":1, "slice.session.name":1}).toArray()' \
  | tee "$OUT/06-subscribers.txt"
chk "$NSUBS suscriptores en MongoDB" bash -c "grep -c imsi '$OUT/06-subscribers.txt' | grep -qx $NSUBS"

step "7. Seguridad efectiva del UPF"
kubectl exec -n "$NS" "deploy/$REL-upf" -c "$REL-upf" -- sh -c 'id; grep -E "^Cap(Eff|Prm)" /proc/1/status; ls -l /dev/net/tun' \
  | tee "$OUT/07-upf-seguridad.txt"
chk "UPF corre como uid 999"             grep -q "uid=999" "$OUT/07-upf-seguridad.txt"
chk "UPF sin capabilities efectivas"     grep -q "CapEff:.*0000000000000000" "$OUT/07-upf-seguridad.txt"

step "8. Consumo real (metrics-server; espera 60 s a que haya muestras)"
if [ "$SKIP_TOP" != 1 ]; then sleep 60; kubectl top pods -n "$NS" --containers | tee "$OUT/08-top.txt"; else echo "(omitido: SKIP_TOP=1)"; fi

echo; echo "=== RESUMEN: $PASS PASS, $FAILS FAIL  ->  $OUT/resumen.txt"
exit $FAILS
