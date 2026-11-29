#!/usr/bin/env bash
# S-B — spike_ran_source_ip (A4-6) con pods de sondeo: MetalLB + kube-proxy + forma del Service (spec-fase-4 §2.5)
# Requisito: s-a.sh ejecutado (spike-a/b/ran con NP-1…NP-5 y NP-4 = $GNB_OK/32).
#
# Uso (en la VM, dentro de spike/):   sudo -v && bash s-b.sh
#   VARIANTS="V3 V4" por defecto: V3 = forma elegida (selector idéntico) · V4 = control con Cluster (solo se registra).
#   Probar V2 solo si V3 falla:  VARIANTS=V2 bash s-b.sh
#   (sudo en caché: guarda iptables-save y conntrack de cada variante)
# Salida: evidencia/spike-b-<fecha>/. Código: nº de FAIL de la variante elegida; 100 si la corrida es inválida.
# Limpieza final del spike (el IPPool ran-emu SE CONSERVA):  kubectl delete ns spike-a spike-b spike-ran --wait
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); cd "$HERE"
OUT=${OUT:-evidencia/spike-b-$(date +%Y%m%d-%H%M%S)}; mkdir -p "$OUT"
source "$HERE/lib.sh"
VARIANTS=${VARIANTS:-"V3 V4"}; TRIES=${TRIES:-5}

step "Precondiciones"
[ -n "$LB" ] || { echo "No encuentro el IPAddressPool testbeds-pool"; exit 2; }
for n in spike-a spike-b spike-ran; do kubectl get ns $n >/dev/null 2>&1 || { echo "Falta $n: ejecuta s-a.sh primero"; exit 2; }; done
NPS=$(kubectl -n spike-a get netpol --no-headers 2>/dev/null | wc -l)
if [ "$NPS" -ne 5 ]; then note "spike-a tiene $NPS políticas; aplico NP-1…NP-5 (NP-4 = $GNB_OK/32)"; for s in 1 2 3 4 5; do NP $s; done; fi
SUDO=0; sudo -n true 2>/dev/null && SUDO=1
note "LB=$LB  VARIANTS=$VARIANTS  sudo=$SUDO"
kubectl -n spike-a get netpol allow-external-ran -o jsonpath='{.spec.ingress[0].from[0].ipBlock.cidr}{"\n"}' | sed 's/^/NP-4 cidr = /' | tee -a "$OUT/resumen.txt"

manifest() {  # variante -> YAML de Services
  local sel_ngap sel_gtpu pol=Local
  case "$1" in
    V3) sel_ngap='{spike/exposed: "true"}'; sel_gtpu='{spike/exposed: "true"}' ;;
    V4) sel_ngap='{app.kubernetes.io/name: amf}'; sel_gtpu='{app.kubernetes.io/name: upf}'; pol=Cluster ;;
    V2) cat <<EOF
apiVersion: v1
kind: Service
metadata:
  name: v2-ran
  namespace: spike-a
  labels: {spike/variant: V2}
  annotations: {metallb.io/loadBalancerIPs: "$LB"}
spec:
  type: LoadBalancer
  externalTrafficPolicy: Local
  allocateLoadBalancerNodePorts: false
  selector: {spike/exposed: "true"}
  ports:
  - {name: ngap, protocol: SCTP, port: 38412, targetPort: ngap}
  - {name: gtpu, protocol: UDP, port: 2152, targetPort: gtpu}
EOF
        return ;;
  esac
  local v; v=$(echo "$1" | tr 'A-Z' 'a-z')
  cat <<EOF
apiVersion: v1
kind: Service
metadata:
  name: $v-ngap
  namespace: spike-a
  labels: {spike/variant: $1}
  annotations: {metallb.io/allow-shared-ip: "tb-spike-a", metallb.io/loadBalancerIPs: "$LB"}
spec:
  type: LoadBalancer
  externalTrafficPolicy: $pol
  allocateLoadBalancerNodePorts: false
  selector: $sel_ngap
  ports: [{name: ngap, protocol: SCTP, port: 38412, targetPort: ngap}]
---
apiVersion: v1
kind: Service
metadata:
  name: $v-gtpu
  namespace: spike-a
  labels: {spike/variant: $1}
  annotations: {metallb.io/allow-shared-ip: "tb-spike-a", metallb.io/loadBalancerIPs: "$LB"}
spec:
  type: LoadBalancer
  externalTrafficPolicy: $pol
  allocateLoadBalancerNodePorts: false
  selector: $sel_gtpu
  ports: [{name: gtpu, protocol: UDP, port: 2152, targetPort: gtpu}]
EOF
}

# Orígenes nuevos vistos por un servidor desde un instante dado
origins() {  # pod patrón since-time
  kubectl -n spike-a logs "$1" --since-time="$3" 2>/dev/null | grep -- "$2 <-" | awk '{print $NF}' | sort | uniq -c | awk '{printf "%s(x%s) ", $2, $1}'
}

# ¿todos los orígenes vistos son el gNB autorizado? (formato "10.99.0.10(x5) ...")
only_gnb() { local tok; [ -n "${1// /}" ] || return 1; for tok in $1; do [[ $tok == "$GNB_OK("* ]] || return 1; done; return 0; }

latido_start
CHOSEN_FAIL=0

for V in $VARIANTS; do
  D="$OUT/$V"; mkdir -p "$D"
  kubectl -n spike-a delete svc -l spike/variant --wait >> "$OUT/kubectl.log" 2>&1
  step "$V — Services"
  manifest "$V" | tee "$D/services.yaml" | kubectl apply -f - >> "$OUT/kubectl.log" 2>&1
  # esperar IP externa (hasta 30 s)
  for t in $(seq 30); do
    IPS=$(kubectl -n spike-a get svc -l spike/variant="$V" -o jsonpath='{range .items[*]}{.status.loadBalancer.ingress[0].ip}{" "}{end}')
    N=$(kubectl -n spike-a get svc -l spike/variant="$V" --no-headers | wc -l)
    [ "$(echo $IPS | wc -w)" -eq "$N" ] && break; sleep 1
  done
  kubectl -n spike-a get svc -l spike/variant="$V" -o wide | tee "$D/svc.txt"
  kubectl -n spike-a describe svc -l spike/variant="$V" | sed -n '/^Name:/p;/Events/,/^$/p' > "$D/eventos.txt"
  kubectl -n spike-a get endpointslices -l "kubernetes.io/service-name" -o custom-columns='SVC:.metadata.labels.kubernetes\.io/service-name,PUERTOS:.ports[*].name,IPS:.endpoints[*].addresses[*]' | tee "$D/endpointslices.txt"
  FB=$FAILS
  ALL_LB=1; for ip in $IPS; do [ "$ip" = "$LB" ] || ALL_LB=0; done
  [ -z "$IPS" ] && ALL_LB=0
  if [ $ALL_LB = 1 ]; then row "$V" "todos los Services con EXTERNAL-IP=$LB" "$LB" "$IPS" "PASS"; PASS=$((PASS+1))
  else row "$V" "todos los Services con EXTERNAL-IP=$LB" "$LB" "${IPS:-ninguna}" "FAIL"; FAILS=$((FAILS+1)); FAILSTEP[$V]=1
       note "$V sin IP compartida: ver $D/eventos.txt"; fi

  T0=$(date -u +%Y-%m-%dT%H:%M:%SZ); sleep 1
  step "$V — tráfico por la IP del LoadBalancer"
  if [ "$V" = V4 ]; then
    expect "$V" "gnb-ok -> LB 38412/sctp (control)" OBS spike-ran gnb-ok sctp "$LB" 38412 "$TRIES"
    expect "$V" "gnb-ok -> LB 2152/udp (control)"   OBS spike-ran gnb-ok udp  "$LB" 2152  "$TRIES"
  else
    expect "$V" "gnb-ok -> LB 38412/sctp" OPEN spike-ran gnb-ok sctp "$LB" 38412 "$TRIES"
    expect "$V" "gnb-ok -> LB 2152/udp"   OPEN spike-ran gnb-ok udp  "$LB" 2152  "$TRIES"
  fi
  sleep 1
  O_AMF=$(origins amf "sctp/38412" "$T0"); O_UPF=$(origins upf "udp/2152" "$T0")
  note "$V orígenes vistos por el AMF: ${O_AMF:-ninguno} | por el UPF: ${O_UPF:-ninguno}"
  if [ "$V" != V4 ]; then
    for o in AMF UPF; do
      val=$([ $o = AMF ] && echo "$O_AMF" || echo "$O_UPF")
      if only_gnb "$val"; then
        row "$V" "el $o ve solo el origen $GNB_OK (sin SNAT)" "$GNB_OK" "$val" "PASS"; PASS=$((PASS+1))
      else
        row "$V" "el $o ve solo el origen $GNB_OK (sin SNAT)" "$GNB_OK" "${val:-ninguno}" "FAIL"; FAILS=$((FAILS+1)); FAILSTEP[$V]=1
      fi
    done
    expect "$V" "gnb-otro -> LB 38412/sctp" BLOCKED spike-ran gnb-otro sctp "$LB" 38412
    expect "$V" "gnb-otro -> LB 2152/udp"   BLOCKED spike-ran gnb-otro udp  "$LB" 2152
    expect "$V" "intruso -> LB 38412/sctp"  BLOCKED spike-b intruso   sctp "$LB" 38412
    expect "$V" "intruso -> LB 2152/udp"    BLOCKED spike-b intruso   udp  "$LB" 2152
  fi
  if [ $SUDO = 1 ]; then
    sudo -n iptables-save -t nat | grep 'spike-a/' > "$D/iptables-nat.txt"
    sudo -n conntrack -L -p sctp 2>/dev/null | grep 38412 > "$D/conntrack-sctp.txt"
    sudo -n conntrack -L -p udp 2>/dev/null | grep 2152 > "$D/conntrack-udp.txt"
    ESP=$([ "$V" = V4 ] && echo no || echo sí)
    if grep -q 'KUBE-SVL-' "$D/iptables-nat.txt"; then note "$V: kube-proxy tiene cadena KUBE-SVL (política Local) — esperado: $ESP"
    else note "$V: kube-proxy SIN cadena KUBE-SVL — esperado: $ESP"; fi
  else
    note "$V: sin sudo en caché; iptables/conntrack no guardados (ejecutar 'sudo -v' antes)"
  fi
  [ "$V" != V4 ] && [ $FAILS -gt $FB ] && CHOSEN_FAIL=$((CHOSEN_FAIL + FAILS - FB))
done

kubectl -n spike-a delete svc -l spike/variant --wait >> "$OUT/kubectl.log" 2>&1
step "Veredicto"
latido_end; VALID=$?
echo "PASS=$PASS FAIL=$FAILS" | tee -a "$OUT/resumen.txt"
for V in $VARIANTS; do
  [ "$V" = V4 ] && { echo "V4 (Cluster): control, solo registro — ver orígenes y NP-4 arriba" | tee -a "$OUT/resumen.txt"; continue; }
  [ -z "${FAILSTEP[$V]:-}" ] && echo "S-B PASA con $V: una IP para ambos puertos, origen $GNB_OK sin SNAT y NP-4 acepta solo a gnb-ok" | tee -a "$OUT/resumen.txt" \
    || echo "S-B NO PASA con $V (si es V3, probar: VARIANTS=V2 bash s-b.sh)" | tee -a "$OUT/resumen.txt"
done
echo "Evidencia: $OUT"
[ $VALID -eq 100 ] && exit 100
exit $CHOSEN_FAIL
