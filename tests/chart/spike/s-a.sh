#!/usr/bin/env bash
# S-A — spike_netpol_calico (A4-6): ¿Calico aplica NP-1…NP-5, incluido SCTP? (spec-fase-4 §2.4)
# Solo el CNI, por IP de pod: sin MetalLB, sin kube-proxy, sin chart.
#
# Uso (en la VM, dentro de la carpeta spike/):   bash s-a.sh
# Requisitos: f4a-prep.yml aplicado (IPPool ran-emu, envsubst), imagen python:3.12-alpine precargada.
# Salida: evidencia/spike-a-<fecha>/ (resumen.txt, sondas.log, preflight.txt, netpols.yaml, latido.txt)
# Código de salida: nº de FAIL; 3 si el nodo no soporta SCTP o A0 falla; 100 si la corrida es inválida.
# Los namespaces spike-* QUEDAN creados (con NP-1…NP-5) para s-b.sh. Limpieza al final de S-B:
#   kubectl delete ns spike-a spike-b spike-ran --wait
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); cd "$HERE"
OUT=${OUT:-evidencia/spike-a-$(date +%Y%m%d-%H%M%S)}; mkdir -p "$OUT"
source "$HERE/lib.sh"

step "Parámetros"
echo "NODE_IP=$NODE_IP POD_CIDR=$POD_CIDR SERVICE_CIDR=$SERVICE_CIDR RAN_EMU_CIDR=$RAN_EMU_CIDR GNB_OK=$GNB_OK GNB_OTRO=$GNB_OTRO IMG=$IMG" | tee -a "$OUT/resumen.txt"

step "Preflight (spec §2.3) -> preflight.txt"
{
  echo "## nodos"; kubectl get nodes -o wide
  echo "## calico-node"; kubectl -n kube-system get ds calico-node -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
  echo "## ippools"; DATASTORE_TYPE=kubernetes calicoctl get ippool -o wide 2>&1
  echo "## felix (bpfEnabled ausente = iptables)"; DATASTORE_TYPE=kubernetes calicoctl get felixconfiguration default -o yaml 2>&1 | grep -E '^\s*bpfEnabled' || echo "bpfEnabled ausente"
  echo "## sctp"; lsmod | grep -E '^sctp'
  echo "## coredns targetPort"; kubectl -n kube-system get svc kube-dns -o jsonpath='{.spec.ports[*].targetPort}{"\n"}'
  echo "## kube-proxy (embebido en K3s; modo iptables por defecto): cadenas KUBE-SVC en nat"; (sudo -n iptables-save -t nat 2>/dev/null | grep -c '^:KUBE-SVC' || echo "(sin sudo en caché: ejecutar 'sudo -v' antes)")
} > "$OUT/preflight.txt" 2>&1
cat "$OUT/preflight.txt"

latido_start

step "Preparación: namespaces, ConfigMap de la sonda y pods"
kubectl delete ns spike-a spike-b spike-ran --wait --ignore-not-found >> "$OUT/kubectl.log" 2>&1
kubectl create ns spike-a >> "$OUT/kubectl.log"; kubectl create ns spike-b >> "$OUT/kubectl.log"
kubectl apply -f - >> "$OUT/kubectl.log" <<'EOF'
apiVersion: v1
kind: Namespace
metadata:
  name: spike-ran
  annotations: {cni.projectcalico.org/ipv4pools: '["ran-emu"]'}
EOF
for n in spike-a spike-b spike-ran; do kubectl -n $n create configmap probe --from-file=probe.py >> "$OUT/kubectl.log"; done
envsubst '$IMG $GNB_OK $GNB_OTRO' < spike-pods.yaml | kubectl apply -f - >> "$OUT/kubectl.log"
for n in spike-a spike-b spike-ran; do kubectl -n $n wait pod --all --for=condition=Ready --timeout=120s >> "$OUT/kubectl.log" || { echo "Pods no Ready en $n"; kubectl get pods -A -o wide | grep spike; exit 3; }; done
kubectl get pods -A -o wide | grep spike | tee "$OUT/pods.txt"
AMF=$(ip_of spike-a amf); UPF=$(ip_of spike-a upf); INTRUSO=$(ip_of spike-b intruso)
G1=$(ip_of spike-ran gnb-ok); G2=$(ip_of spike-ran gnb-otro)
if [ "$G1" != "$GNB_OK" ] || [ "$G2" != "$GNB_OTRO" ]; then
  echo "ABORTA: gnb-ok=$G1 gnb-otro=$G2 (esperado $GNB_OK y $GNB_OTRO del IPPool ran-emu). Ver R-2 (plan B)." | tee -a "$OUT/resumen.txt"; exit 3
fi
note "AMF=$AMF UPF=$UPF INTRUSO=$INTRUSO gnb-ok=$G1 gnb-otro=$G2"
sleep 3   # los servidores de sonda arrancan en segundo plano

step "A0 — sin políticas: todo debe llegar (si SCTP falla aquí es herramienta/módulo, no política)"
expect A0 "intruso -> AMF 38412/sctp"   OPEN spike-b intruso  sctp "$AMF" 38412
expect A0 "intruso -> UPF 2152/udp"     OPEN spike-b intruso  udp  "$UPF" 2152
expect A0 "gnb-ok -> AMF 38412/sctp"    OPEN spike-ran gnb-ok sctp "$AMF" 38412
expect A0 "gnb-ok -> UPF 2152/udp"      OPEN spike-ran gnb-ok udp  "$UPF" 2152
expect A0 "peer -> AMF 7777/tcp"        OPEN spike-a peer     tcp  "$AMF" 7777
if kubectl -n spike-a logs amf | grep -q "sctp/38412 <- $GNB_OK"; then note "A0: el AMF ve el origen $GNB_OK (sin NAT)"; else note "A0: el AMF NO registra $GNB_OK como origen"; fi
[ -n "${FAILSTEP[A0]:-}" ] && { echo "ABORTA: A0 falló; corregir antes de evaluar políticas (spec §2.4)." | tee -a "$OUT/resumen.txt"; latido_end; exit 3; }

step "A1 — NP-1 default-deny: todo BLOCKED (SCTP OPEN aquí = R-1a, A4-6 falla)"
NP 1
expect A1 "intruso -> AMF 38412/sctp"   BLOCKED spike-b intruso  sctp "$AMF" 38412
expect A1 "intruso -> UPF 2152/udp"     BLOCKED spike-b intruso  udp  "$UPF" 2152
expect A1 "gnb-ok -> AMF 38412/sctp"    BLOCKED spike-ran gnb-ok sctp "$AMF" 38412
expect A1 "gnb-ok -> UPF 2152/udp"      BLOCKED spike-ran gnb-ok udp  "$UPF" 2152
expect A1 "peer -> AMF 7777/tcp"        BLOCKED spike-a peer     tcp  "$AMF" 7777

step "A2 — NP-2 intra-namespace: dentro de spike-a OPEN; DNS aún falla; externos BLOCKED"
NP 2
expect A2 "peer -> AMF 7777/tcp"        OPEN    spike-a peer     tcp  "$AMF" 7777
expect A2 "peer -> AMF 38412/sctp"      OPEN    spike-a peer     sctp "$AMF" 38412
expect A2 "peer -> UPF 2152/udp"        OPEN    spike-a peer     udp  "$UPF" 2152
expect_dns A2 FALLA
expect A2 "intruso -> AMF 38412/sctp"   BLOCKED spike-b intruso  sctp "$AMF" 38412
expect A2 "gnb-ok -> AMF 38412/sctp"    BLOCKED spike-ran gnb-ok sctp "$AMF" 38412

step "A3 — NP-3 DNS"
NP 3
expect_dns A3 OK

step "A4 — NP-4 allow-external-ran con $GNB_OK/32 (SCTP BLOCKED y UDP OPEN = R-1b)"
NP 4
expect A4 "gnb-ok -> AMF 38412/sctp"    OPEN    spike-ran gnb-ok  sctp "$AMF" 38412
expect A4 "gnb-ok -> UPF 2152/udp"      OPEN    spike-ran gnb-ok  udp  "$UPF" 2152
expect A4 "gnb-ok -> AMF 38413/sctp"    BLOCKED spike-ran gnb-ok  sctp "$AMF" 38413
expect A4 "gnb-ok -> AMF 7777/tcp"      BLOCKED spike-ran gnb-ok  tcp  "$AMF" 7777
expect A4 "gnb-otro -> AMF 38412/sctp"  BLOCKED spike-ran gnb-otro sctp "$AMF" 38412
expect A4 "gnb-otro -> UPF 2152/udp"    BLOCKED spike-ran gnb-otro udp  "$UPF" 2152
expect A4 "intruso -> AMF 38412/sctp"   BLOCKED spike-b intruso   sctp "$AMF" 38412
expect A4 "intruso -> UPF 2152/udp"     BLOCKED spike-b intruso   udp  "$UPF" 2152
expect A4 "upf -> gnb-ok 2152/udp (sin NP-5)" BLOCKED spike-a upf udp "$GNB_OK" 2152

step "A5 — NP-4 a $RAN_EMU_CIDR y de vuelta a /32 (asociaciones nuevas)"
NP 4 "$RAN_EMU_CIDR"
expect A5 "gnb-otro -> AMF 38412/sctp (/24)" OPEN    spike-ran gnb-otro sctp "$AMF" 38412
NP 4
expect A5 "gnb-otro -> AMF 38412/sctp (/32)" BLOCKED spike-ran gnb-otro sctp "$AMF" 38412

step "A6 — NP-5 allow-upf-n6-egress"
NP 5
expect A6 "upf -> gnb-ok 2152/udp (bajada)"   OPEN    spike-a upf  udp "$GNB_OK" 2152
expect A6 "upf -> 8.8.8.8 53/tcp (N6)"        OPEN    spike-a upf  tcp 8.8.8.8 53
expect A6 "upf -> intruso 7777/tcp (except)"  BLOCKED spike-a upf  tcp "$INTRUSO" 7777
expect A6 "peer -> 8.8.8.8 53/tcp"            BLOCKED spike-a peer tcp 8.8.8.8 53
expect A6 "peer -> gnb-ok 2152/udp"           BLOCKED spike-a peer udp "$GNB_OK" 2152
expect A6 "upf -> NODE_IP 6443/tcp (R-10)"    OBS     spike-a upf  tcp "$NODE_IP" 6443

kubectl -n spike-a get netpol -o yaml > "$OUT/netpols.yaml"
kubectl -n spike-a logs amf > "$OUT/logs-amf.txt" 2>&1; kubectl -n spike-a logs upf > "$OUT/logs-upf.txt" 2>&1

step "Veredicto"
latido_end; VALID=$?
CRIT=""; for p in A1 A4 A5 A6; do [ -n "${FAILSTEP[$p]:-}" ] && CRIT="$CRIT $p"; done
echo "PASS=$PASS FAIL=$FAILS" | tee -a "$OUT/resumen.txt"
if [ -z "$CRIT" ]; then echo "S-A PASA (A1, A4, A5 y A6 según lo esperado)" | tee -a "$OUT/resumen.txt"
else echo "S-A NO PASA: fallan$CRIT — ver la columna 'Si sale lo contrario' de spec §2.4" | tee -a "$OUT/resumen.txt"; fi
echo "Evidencia: $OUT"
[ $VALID -eq 100 ] && exit 100
exit $FAILS
