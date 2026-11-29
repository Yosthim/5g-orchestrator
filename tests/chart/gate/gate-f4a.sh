#!/usr/bin/env bash
# Gate F4a (S-C) — testbed real en dedicated-ip, a mano, haciendo lo que hará deploy_testbed en F4b
# (spec-fase-4 §4): namespace → ResourceQuota + LimitRange → NP-1…NP-5 → helm install.
#
# Uso (en la VM, dentro de gate/):   sudo -v && bash gate-f4a.sh
# Archivos en gate/: open5gs-core-full-1.1.0.tgz, valores-dedicated.yaml, np.yaml, probe.py,
#                    gate-ueransim.sh, gen_ueransim.py
# Variables: FLAVOR=small|medium (R-5) · HELM_TIMEOUT=10m · KEEP=1 (no limpia al final) · G11=1 (observación
#            de >3 min sin tráfico, R-7) · LB1/LB2 (por defecto, las dos primeras IPs del pool de MetalLB)
# Salida: evidencia/gate-f4a-<fecha>/ con resumen.txt. Código: nº de FAIL de criterio; 100 si la corrida es inválida.
#
# Verde = G-1, G-3…G-7, G-9, G-10 y G-12 (Q-7: NP-5 excluye NODE_IP). G-2, G-8 y G-11 son mediciones (se registran, no deciden).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); cd "$HERE"
OUT=${OUT:-$HERE/evidencia/gate-f4a-$(date +%Y%m%d-%H%M%S)}; mkdir -p "$OUT"
# kubeconfig legible por el usuario (el de K3s es 644; la copia de ~/.kube puede ser de root, ver mvp.yml)
if [ -z "${KUBECONFIG:-}" ]; then
  if [ -r "$HOME/.kube/config" ]; then export KUBECONFIG=$HOME/.kube/config; else export KUBECONFIG=/etc/rancher/k3s/k3s.yaml; fi
fi

CHART=${CHART:-$HERE/open5gs-core-full-1.1.0.tgz}; VALUES=${VALUES:-$HERE/valores-dedicated.yaml}
FLAVOR=${FLAVOR:-small}; REL=core; HELM_TIMEOUT=${HELM_TIMEOUT:-10m}
POD_CIDR=${POD_CIDR:-10.42.0.0/16}; SERVICE_CIDR=${SERVICE_CIDR:-10.43.0.0/16}
IMG=${IMG:-docker.io/library/python:3.12-alpine}
NODE_IP=${NODE_IP:-$(kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')}
NS1=tb-f4a-1; NS2=tb-f4a-2; RAN1=ran-f4a-1; RAN1B=ran-f4a-1b; RAN2=ran-f4a-2; LIBRE=f4a-sonda
GNB1=${GNB1:-10.99.0.10}; GNB1B=${GNB1B:-10.99.0.11}; GNB2=${GNB2:-10.99.0.20}
POOL_START=$(kubectl -n metallb-system get ipaddresspool testbeds-pool -o jsonpath='{.spec.addresses[0]}' | cut -d- -f1 | cut -d/ -f1)
LB1=${LB1:-$POOL_START}; LB2=${LB2:-${POOL_START%.*}.$(( ${POOL_START##*.} + 1 ))}

PASS=0; FAILS=0; declare -A FAILG=()
say()  { echo "$*" | tee -a "$OUT/resumen.txt"; }
step() { echo; say "=== $*"; }
ok()   { say "PASS  [$1] $2"; PASS=$((PASS+1)); }
bad()  { say "FAIL  [$1] $2"; FAILS=$((FAILS+1)); FAILG[$1]=1; }
obs()  { say "OBS   [$1] $2"; }
warn() { say "WARN  [$1] $2"; }
check(){ local g=$1 d=$2; shift 2; if "$@"; then ok "$g" "$d"; else bad "$g" "$d"; fi; }
since(){ date -u +%Y-%m-%dT%H:%M:%SZ; }
strip(){ sed 's/\x1b\[[0-9;]*m//g'; }
podip(){ kubectl -n "$1" get pod -l "$2" -o jsonpath='{.items[0].status.podIP}' 2>/dev/null; }
podname(){ kubectl -n "$1" get pod -l "$2" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null; }

# ── Requisitos ───────────────────────────────────────────────────────────────
for f in "$CHART" "$VALUES" np.yaml probe.py gate-ueransim.sh gen_ueransim.py; do
  [ -f "$f" ] || { echo "Falta $f en $HERE"; exit 2; }; done
sudo -n true 2>/dev/null || { echo "Ejecuta primero: sudo -v   (conntrack y tcpdump lo necesitan)"; exit 2; }
( while :; do sudo -n -v 2>/dev/null; sleep 60; done ) & SUDO_KA=$!
( prev=$(date +%s%N); while :; do sleep 1; now=$(date +%s%N); echo $(( (now-prev)/1000000 )); prev=$now; done ) > "$OUT/latido.txt" 2>/dev/null & HB=$!
trap 'kill $SUDO_KA $HB 2>/dev/null' EXIT

step "Parámetros"
say "NODE_IP=$NODE_IP FLAVOR=$FLAVOR LB1=$LB1 LB2=$LB2 GNB1=$GNB1 GNB1B=$GNB1B GNB2=$GNB2 CHART=$(basename "$CHART")"
calicoctl_ok=$(DATASTORE_TYPE=kubernetes calicoctl get ippool ran-emu -o yaml 2>/dev/null)
[ -n "$calicoctl_ok" ] || { echo "No existe el IPPool ran-emu (f4a-prep.yml)"; exit 2; }

quota_yaml() {  # ResourceQuota + LimitRange del flavor (golden de test_isolation.py)
  local cpu mem pods
  case "$FLAVOR" in small) cpu=2; mem=4Gi; pods=15 ;; medium) cpu=4; mem=8Gi; pods=20 ;; *) echo "FLAVOR?"; exit 2 ;; esac
  cat <<EOF
apiVersion: v1
kind: ResourceQuota
metadata: {name: testbed-quota}
spec:
  hard:
    requests.cpu: "$cpu"
    limits.cpu: "$cpu"
    requests.memory: $mem
    limits.memory: $mem
    pods: "$pods"
    persistentvolumeclaims: "2"
    requests.storage: 5Gi
---
apiVersion: v1
kind: LimitRange
metadata: {name: testbed-limits}
spec:
  limits:
  - type: Container
    defaultRequest: {cpu: 100m, memory: 128Mi}
    default: {cpu: 250m, memory: 256Mi}
EOF
}
np_apply() {  # ns cidr [step]
  ALLOWED_RAN_CIDR="$2" POD_CIDR=$POD_CIDR SERVICE_CIDR=$SERVICE_CIDR NODE_IP=$NODE_IP envsubst '$ALLOWED_RAN_CIDR $POD_CIDR $SERVICE_CIDR $NODE_IP' < np.yaml \
    | kubectl -n "$1" apply ${3:+-l step=$3} -f - >> "$OUT/kubectl.log" 2>&1; sleep 5
}

# despliegue con la secuencia del motor; muestrea la quota durante la instalación (G-2)
deploy_tb() {  # ns ip cidr dir
  local ns=$1 ip=$2 cidr=$3 d="$OUT/$4"; mkdir -p "$d"
  kubectl create ns "$ns" >> "$OUT/kubectl.log" 2>&1 && kubectl label ns "$ns" managed-by=5g-orchestrator >> "$OUT/kubectl.log"
  quota_yaml | tee "$d/quota.yaml" | kubectl -n "$ns" apply -f - >> "$OUT/kubectl.log" 2>&1
  np_apply "$ns" "$cidr"
  kubectl -n "$ns" get netpol -o yaml > "$d/netpols.yaml"
  ( while :; do echo "$(date +%T) $(kubectl -n "$ns" get quota testbed-quota -o jsonpath='{.status.used.requests\.cpu} {.status.used.limits\.cpu} {.status.used.requests\.memory} {.status.used.limits\.memory} {.status.used.pods}' 2>/dev/null)"; sleep 3; done ) > "$d/quota-muestras.txt" & local QP=$!
  local t0; t0=$(date +%s)
  helm upgrade --install $REL "$CHART" -n "$ns" -f "$VALUES" --set global.exposure.address="$ip" --wait --timeout "$HELM_TIMEOUT" > "$d/helm.txt" 2>&1
  local rc=$?; kill $QP 2>/dev/null
  echo $(( $(date +%s) - t0 )) > "$d/helm-segundos.txt"
  kubectl -n "$ns" get pods -o wide > "$d/pods.txt"; kubectl -n "$ns" get svc -o wide > "$d/svc.txt"
  kubectl -n "$ns" get events --sort-by=.lastTimestamp > "$d/eventos.txt" 2>&1
  kubectl -n "$ns" describe quota testbed-quota > "$d/quota-reposo.txt"
  return $rc
}
verify_tb() {  # G ns ip dir  — G-1 y G-3
  local G=$1 ns=$2 ip=$3 d="$OUT/$4"
  local running ready completed
  running=$(awk 'NR>1 && $3=="Running"' "$d/pods.txt" | wc -l)
  ready=$(awk 'NR>1 && $3=="Running" {split($2,a,"/"); if (a[1]==a[2]) n++} END{print n+0}' "$d/pods.txt")
  completed=$(awk 'NR>1 && $3=="Completed"' "$d/pods.txt" | wc -l)
  check "$G" "$ns: 12 pods CNF Running y Ready (hay $ready/$running)" [ "$ready" -eq 12 -a "$running" -eq 12 ]
  [ "$completed" -ge 2 ] && ok "$G" "$ns: Jobs subscribers y core-ready completados" \
    || warn "$G" "$ns: solo $completed pods Completed (¿hook-delete-policy?) -> ver pods.txt"
  grep -q "exceeded quota" "$d/eventos.txt" && bad "$G" "$ns: eventos 'exceeded quota' (R-5) -> ver eventos.txt" || ok "$G" "$ns: sin 'exceeded quota'"
  kubectl -n "$ns" logs deploy/$REL-smf -c $REL-smf 2>/dev/null | strip > "$d/logs-smf.txt"
  check "$G" "$ns: PFCP asociado (SMF)" grep -qi "PFCP associated" "$d/logs-smf.txt"
  # G-3 (y su análogo en el testbed 2): exposición dedicated-ip
  local a u types hp
  a=$(kubectl -n "$ns" get svc $REL-amf-ngap -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null)
  u=$(kubectl -n "$ns" get svc $REL-upf-gtpu -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null)
  check "${G/1/3}" "$ns: EXTERNAL-IP=$ip en NGAP 38412/SCTP ($a) y GTP-U 2152/UDP ($u)" [ "$a" = "$ip" -a "$u" = "$ip" ]
  types=$(kubectl -n "$ns" get svc -o jsonpath='{range .items[*]}{.spec.type}{"\n"}{end}' | grep -c NodePort)
  check "${G/1/3}" "$ns: ningún Service NodePort (sin 30412)" [ "$types" -eq 0 ]
  hp=$(kubectl -n "$ns" get pod -l app.kubernetes.io/name=upf,app.kubernetes.io/instance=$REL -o jsonpath='{.items[0].spec.containers[*].ports[*].hostPort}')
  check "${G/1/3}" "$ns: UPF sin hostPort" [ -z "$hp" ]
}
quota_peak() {  # dir -> texto del pico frente al hard
  python3 - "$OUT/$1/quota-muestras.txt" "$FLAVOR" <<'EOF'
import sys,re
def cpu(v): return float(v[:-1]) if v.endswith('m') else float(v)*1000
def mem(v):
    u={'Ki':1/1024,'Mi':1,'Gi':1024,'':1/1048576}; m=re.match(r'([\d.]+)(Ki|Mi|Gi|)',v); return float(m[1])*u[m[2]]
hard={'small':(2000,4096,15),'medium':(4000,8192,20)}[sys.argv[2]]
pk=[0,0,0,0,0]
for l in open(sys.argv[1]):
    f=l.split()[1:]
    if len(f)!=5: continue
    rc,lc,rm,lm,p=cpu(f[0]),cpu(f[1]),mem(f[2]),mem(f[3]),int(f[4])
    pk=[max(a,b) for a,b in zip(pk,[rc,lc,rm,lm,p])]
print(f"pico requests.cpu={pk[0]:.0f}m limits.cpu={pk[1]:.0f}m (hard {hard[0]}m, margen {hard[0]-pk[1]:.0f}m) · "
      f"requests.memory={pk[2]:.0f}Mi limits.memory={pk[3]:.0f}Mi (hard {hard[1]}Mi, margen {hard[1]-pk[3]:.0f}Mi) · pods={pk[4]} (hard {hard[2]})")
EOF
}
run_ueransim() {  # ns uns gnb_ip dir  -> código de gate-ueransim.sh
  NS=$1 REL=$REL UNS=$2 RAN_POOL=ran-emu GNB_IP=$3 GEN="$HERE/gen_ueransim.py" OUT="$OUT/$4" \
    bash "$HERE/gate-ueransim.sh" > "$OUT/$4.log" 2>&1
}
gnb_only() {  # values ns gnb_ip nci_suffix -> manifiesto solo con Namespace + gNB
  python3 gen_ueransim.py "$1" --namespace "$2" --ip-pool ran-emu --gnb-ip "$3" | sed "s/0x000000010/0x0000000$4/" \
  | python3 -c '
import sys,yaml
docs=[d for d in yaml.safe_load_all(sys.stdin) if d and (d["kind"]=="Namespace" or d["metadata"]["name"]=="gnb")]
print(yaml.safe_dump_all(docs, sort_keys=False))'
}
ng_ok() { kubectl -n "$1" logs deploy/gnb ${2:+--since-time=$2} 2>/dev/null | grep -q "NG Setup procedure is successful"; }
wait_ng() {  # ns since segundos
  local t=0; while [ $t -lt "$3" ]; do ng_ok "$1" "$2" && return 0; sleep 3; t=$((t+3)); done; return 1
}
amf_saw() {  # ns ip since
  kubectl -n "$1" logs deploy/$REL-amf --since-time="$3" 2>/dev/null | strip | grep -q "gNB-N2 accepted\[$2\]"
}
# ¿llega un paquete UDP al pod destino? (tcpdump en la interfaz del lado del host: lo descartado por política no aparece)
udp_arrives() {  # dst_pod_ip port src_ns src_pod target_host  -> 0 si llegó
  local dip=$1 port=$2 sns=$3 spod=$4 host=$5 sip IF n
  sip=$(kubectl -n "$sns" get pod "$spod" -o jsonpath='{.status.podIP}')
  IF=$(ip -o route get "$dip" | grep -o 'dev [^ ]*' | cut -d' ' -f2)
  sudo -n timeout 10 tcpdump -ni "$IF" -c 1 "udp and src host $sip and dst port $port" > "$OUT/tcpdump-tmp.txt" 2>/dev/null & local TP=$!
  sleep 2
  for i in 1 2 3; do kubectl -n "$sns" exec "$spod" -- python3 /t/probe.py cli udp "$host" "$port" >/dev/null 2>&1; done
  wait $TP 2>/dev/null; n=$(grep -c ' > ' "$OUT/tcpdump-tmp.txt" 2>/dev/null); cat "$OUT/tcpdump-tmp.txt" >> "$OUT/G9-tcpdump.txt"
  [ "${n:-0}" -gt 0 ]
}
tcp_sctp() {  # ns pod proto host port -> OPEN|BLOCKED|REFUSED
  local r; r=$(kubectl -n "$1" exec "$2" -- python3 /t/probe.py cli "$3" "$4" "$5" 2>&1 | tail -1)
  echo "$(date +%T) $1/$2 -> $3 $4:$5 : $r" >> "$OUT/G9-sondas.log"
  case "$r" in OPEN*) echo OPEN;; *TimeoutError*) echo BLOCKED;; *Refused*) echo REFUSED;; *) echo "ERROR";; esac
}
nogrep()   { ! grep -q -- "$1" "$2"; }
noarrive() { ! udp_arrives "$@"; }
blocked3() { local i r; for i in 1 2 3; do r=$(tcp_sctp "$@"); [ "$r" = BLOCKED ] || { echo "$r"; return 1; }; done; echo BLOCKED; }

# ═════════════════════════════════════════════════════════════════════════════
step "Limpieza previa (restos de corridas anteriores)"
for n in $RAN1 $RAN1B $RAN2 $LIBRE; do kubectl delete ns $n --wait --ignore-not-found >> "$OUT/kubectl.log" 2>&1; done
for n in $NS1 $NS2; do helm uninstall $REL -n $n --wait >> "$OUT/kubectl.log" 2>&1; kubectl delete ns $n --wait --ignore-not-found >> "$OUT/kubectl.log" 2>&1; done

step "G-1 · Testbed 1 ($NS1, $LB1, NP-4=$GNB1/32, flavor $FLAVOR) bajo quota + NP-1…NP-5"
if deploy_tb $NS1 "$LB1" "$GNB1/32" tb1; then ok G-1 "$NS1: helm --wait terminó en $(cat "$OUT/tb1/helm-segundos.txt") s"
else bad G-1 "$NS1: helm falló -> ver tb1/helm.txt y tb1/eventos.txt"; fi
verify_tb G-1 $NS1 "$LB1" tb1
step "G-2 · Quota (medición, R-5)"
obs G-2 "$NS1: $(quota_peak tb1)"
grep -E 'limits|requests|pods' "$OUT/tb1/quota-reposo.txt" | sed 's/^/      /' | tee -a "$OUT/resumen.txt"
[ -n "${FAILG[G-1]:-}" ] && { say "El testbed 1 no quedó sano: se detiene el gate (revisar R-5 / FLAVOR=medium)."; exit 1; }

step "G-4…G-6 · UERANSIM del testbed 1 (gNB $GNB1 en ran-emu, solo con la connection-info)"
run_ueransim $NS1 $RAN1 $GNB1 G4-6-ueransim-tb1; rc=$?
tail -25 "$OUT/G4-6-ueransim-tb1/resumen.txt" 2>/dev/null | sed 's/^/      /' | tee -a "$OUT/resumen.txt"
case $rc in 0) ok G-4 "gate-ueransim.sh: NG Setup con origen $GNB1 sin SNAT (G-4) + registro, PDU y ping (G-5)";;
            100) bad G-4 "gate-ueransim.sh: corrida INVÁLIDA (latido)";; *) bad G-4 "gate-ueransim.sh: $rc FAIL -> ver G4-6-ueransim-tb1/";; esac
UPF1=$(podip $NS1 app.kubernetes.io/name=upf,app.kubernetes.io/instance=$REL)
IF=$(ip -o route get "$UPF1" | grep -o 'dev [^ ]*' | cut -d' ' -f2)
sudo -n timeout 20 tcpdump -ni "$IF" -c 5 "udp port 2152 and dst host $UPF1" > "$OUT/G6-tcpdump.txt" 2>&1 & TP=$!
sleep 2; kubectl -n $RAN1 exec deploy/ue1 -- ping -I uesimtun0 -c 5 -W 2 10.45.0.1 >/dev/null 2>&1; wait $TP
check G-6 "GTP-U capturado en la interfaz del UPF: $GNB1.2152 > $UPF1.2152 (sin SNAT)" grep -q "$GNB1.2152 > $UPF1.2152" "$OUT/G6-tcpdump.txt"

step "G-7 · Rechazo por CIDR: segundo gNB ($GNB1B) contra $LB1"
helm get values $REL -n $NS1 -o yaml > "$OUT/values-tb1.yaml"
gnb_only "$OUT/values-tb1.yaml" $RAN1B $GNB1B 11 > "$OUT/G7-gnb-otro.yaml"
T7=$(since); kubectl apply -f "$OUT/G7-gnb-otro.yaml" >> "$OUT/kubectl.log" 2>&1; sleep 45
kubectl -n $RAN1B logs deploy/gnb > "$OUT/G7-logs-gnb-otro.txt" 2>&1
check G-7 "gNB $GNB1B sin NG Setup" nogrep 'NG Setup procedure is successful' "$OUT/G7-logs-gnb-otro.txt"
kubectl -n $NS1 logs deploy/$REL-amf --since-time="$T7" 2>/dev/null | strip > "$OUT/G7-logs-amf.txt"
check G-7 "el AMF no registra nada de $GNB1B" nogrep "$GNB1B" "$OUT/G7-logs-amf.txt"

step "G-8 · Cambio de CIDR: NP-4 → $GNB1B/32 (medición; R-6)"
T8=$(since); np_apply $NS1 "$GNB1B/32" 4; sleep 20
sudo -n conntrack -L -p sctp 2>/dev/null | grep "src=$GNB1 " > "$OUT/G8-conntrack-antes.txt"
obs G-8 "asociación previa de $GNB1 tras el cambio: $( [ -s "$OUT/G8-conntrack-antes.txt" ] && echo 'sigue en conntrack (los flujos establecidos sobreviven, R-6)' || echo 'ya no está en conntrack')"
kubectl -n $NS1 logs deploy/$REL-amf --since-time="$T8" 2>/dev/null | strip | grep -E "$GNB1|$GNB1B" > "$OUT/G8-amf.txt"
# recrear ambos gNB con flujos nuevos (spec §2.6)
kubectl -n $RAN1 delete pod -l app.kubernetes.io/name=gnb --wait >> "$OUT/kubectl.log" 2>&1
kubectl -n $RAN1B delete pod -l app.kubernetes.io/name=gnb --wait >> "$OUT/kubectl.log" 2>&1
sudo -n conntrack -D -p sctp -s "$GNB1" >/dev/null 2>&1; sudo -n conntrack -D -p udp -s "$GNB1" --dport 2152 >/dev/null 2>&1
sudo -n conntrack -D -p sctp -s "$GNB1B" >/dev/null 2>&1
T8B=$(since)
wait_ng $RAN1B "$T8B" 60 && obs G-8 "gNB $GNB1B ACEPTADO tras el cambio" || obs G-8 "gNB $GNB1B NO aceptado tras el cambio (inesperado)"
ng_ok $RAN1 "$T8B" && obs G-8 "gNB $GNB1 ACEPTADO tras el cambio (inesperado)" || obs G-8 "gNB $GNB1 rechazado tras el cambio"
# restaurar para G-9
np_apply $NS1 "$GNB1/32" 4
kubectl delete ns $RAN1B --wait >> "$OUT/kubectl.log" 2>&1; sudo -n conntrack -D -s "$GNB1B" >/dev/null 2>&1

step "G-9 · Segundo testbed ($NS2, $LB2, mismo ueSubnet, NP-4=$GNB2/32) y tráfico simultáneo"
if deploy_tb $NS2 "$LB2" "$GNB2/32" tb2; then ok G-9 "$NS2: helm --wait terminó en $(cat "$OUT/tb2/helm-segundos.txt") s"
else bad G-9 "$NS2: helm falló -> ver tb2/"; fi
verify_tb G-9 $NS2 "$LB2" tb2
obs G-2 "$NS2: $(quota_peak tb2)"
run_ueransim $NS2 $RAN2 $GNB2 G9-ueransim-tb2; rc=$?; check G-9 "UERANSIM del testbed 2 en verde (rc=$rc)" [ $rc -eq 0 ]
run_ueransim $NS1 $RAN1 $GNB1 G9-ueransim-tb1; rc=$?; check G-9 "UERANSIM del testbed 1 de nuevo en verde con ambos activos (rc=$rc)" [ $rc -eq 0 ]
for r in $RAN1 $RAN2; do kubectl -n $r exec deploy/ue1 -- ip -br addr show uesimtun0 2>/dev/null | awk '{print $3}'; done | tr '\n' ' ' | sed "s/^/IPs de ue1 (tb1 tb2): /" > "$OUT/G9-ue-ips.txt"
obs G-9 "$(cat "$OUT/G9-ue-ips.txt") — mismo ueSubnet en ambos (R9 de F1a)"
kubectl -n $RAN1 exec deploy/ue1 -- ping -I uesimtun0 -c 20 -i 0.5 -W 2 8.8.8.8 > "$OUT/G9-ping-tb1.txt" 2>&1 & P1=$!
kubectl -n $RAN2 exec deploy/ue1 -- ping -I uesimtun0 -c 20 -i 0.5 -W 2 8.8.8.8 > "$OUT/G9-ping-tb2.txt" 2>&1 & P2=$!
wait $P1 $P2
for t in tb1 tb2; do check G-9 "ping simultáneo desde ue1 de $t: $(grep -o '[0-9.]*% packet loss' "$OUT/G9-ping-$t.txt")" grep -q ' 0% packet loss' "$OUT/G9-ping-$t.txt"; done

# gNB $GNB1 (autorizado en tb1) contra la IP de tb2: contenedor efímero en el pod del gNB (comparte su IP)
GPOD=$(podname $RAN1 app.kubernetes.io/name=gnb); EC=sonda$RANDOM
UPF2=$(podip $NS2 app.kubernetes.io/name=upf,app.kubernetes.io/instance=$REL)
IF2=$(ip -o route get "$UPF2" | grep -o 'dev [^ ]*' | cut -d' ' -f2)
sudo -n timeout 25 tcpdump -ni "$IF2" -c 1 "udp and src host $GNB1 and dst port 2152" > "$OUT/G9-tcpdump-gnb1-tb2.txt" 2>/dev/null & TP=$!
kubectl -n $RAN1 debug "pod/$GPOD" --image="$IMG" --container=$EC -- python3 -c "
import socket
for proto,port in (('sctp',38412),('sctp',38412),('sctp',38412)):
    s=socket.socket(socket.AF_INET,socket.SOCK_STREAM,132); s.settimeout(4)
    try: s.connect(('$LB2',port)); print('OPEN',proto,port)
    except OSError as e: print('BLOCKED',proto,port,type(e).__name__)
for i in range(3):
    u=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); u.sendto(b'hi',('$LB2',2152))
print('FIN')" >> "$OUT/kubectl.log" 2>&1
for i in $(seq 30); do kubectl -n $RAN1 logs "$GPOD" -c $EC 2>/dev/null | grep -q FIN && break; sleep 1; done
kubectl -n $RAN1 logs "$GPOD" -c $EC > "$OUT/G9-gnb1-contra-tb2.txt" 2>&1; wait $TP 2>/dev/null
NB=$(grep -c 'BLOCKED sctp' "$OUT/G9-gnb1-contra-tb2.txt")
check G-9 "gNB $GNB1 contra $LB2:38412/SCTP rechazado ($NB/3)" [ "$NB" -eq 3 ]
check G-9 "GTP-U de $GNB1 hacia $LB2:2152 no llega al UPF de tb2" nogrep ' > ' "$OUT/G9-tcpdump-gnb1-tb2.txt"
# Control positivo del método UDP: el gNB autorizado de tb2 ($GNB2) SÍ debe llegar al UPF de tb2 por $LB2:2152
GPOD2=$(podname $RAN2 app.kubernetes.io/name=gnb); EC2=control$RANDOM
sudo -n timeout 25 tcpdump -ni "$IF2" -c 1 "udp and src host $GNB2 and dst port 2152" > "$OUT/G9-tcpdump-control.txt" 2>&1 & TP=$!
sleep 2
kubectl -n $RAN2 debug "pod/$GPOD2" --image="$IMG" --container=$EC2 -- python3 -c "
import socket,time
for i in range(5):
    u=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); u.sendto(b'hi',('$LB2',2152)); time.sleep(0.5)
print('FIN')" >> "$OUT/kubectl.log" 2>&1
wait $TP 2>/dev/null
check G-9 "control positivo: UDP de $GNB2 hacia $LB2:2152 SÍ llega al UPF de tb2 (valida el método de las sondas UDP)" grep -q "$GNB2" "$OUT/G9-tcpdump-control.txt"

# Sondas de aislamiento entre testbeds (anticipo de A6-2; cubre H-6(b)):
#  (a) sonda-upf: en tb1 con la etiqueta del UPF (recibe la salida de NP-5), como el UPF o un UE por N6
#  (b) sonda-libre: en un namespace sin políticas, para ejercitar solo el ingreso de tb2
kubectl -n $NS1 create configmap probe --from-file=probe.py >> "$OUT/kubectl.log" 2>&1
kubectl create ns $LIBRE >> "$OUT/kubectl.log" 2>&1; kubectl -n $LIBRE create configmap probe --from-file=probe.py >> "$OUT/kubectl.log" 2>&1
for spec in "$NS1 sonda-upf upf" "$LIBRE sonda-libre sonda"; do set -- $spec
kubectl apply -f - >> "$OUT/kubectl.log" 2>&1 <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $2, namespace: $1, labels: {app.kubernetes.io/name: $3, app.kubernetes.io/instance: sonda}}
spec:
  containers:
  - name: p
    image: $IMG
    command: ["sleep", "infinity"]
    resources: {requests: {cpu: 20m, memory: 32Mi}, limits: {cpu: 20m, memory: 32Mi}}
    volumeMounts: [{name: t, mountPath: /t}]
  volumes: [{name: t, configMap: {name: probe}}]
EOF
done
kubectl -n $LIBRE wait pod/sonda-libre --for=condition=Ready --timeout=60s >/dev/null 2>&1
if kubectl -n $NS1 wait pod/sonda-upf --for=condition=Ready --timeout=60s >/dev/null 2>&1; then SUPF=1
else SUPF=0; obs G-9 "la quota de $NS1 no admite la sonda-upf (20m/32Mi): dato para R-5"; kubectl -n $NS1 get events | grep -i quota | tail -2 >> "$OUT/resumen.txt"; fi
NRF2=$(podip $NS2 app.kubernetes.io/name=nrf,app.kubernetes.io/instance=$REL)
AMF2=$(podip $NS2 app.kubernetes.io/name=amf,app.kubernetes.io/instance=$REL)
say "      tb2: NRF=$NRF2 AMF=$AMF2 UPF=$UPF2 IP externa=$LB2"
# (b) sonda-libre → tb2 por IP de pod y por IP externa
r=$(blocked3 $LIBRE sonda-libre tcp "$NRF2" 7777);   check G-9 "libre → NRF tb2 7777/tcp (SBI) bloqueado [$r]" [ "$r" = BLOCKED ]
r=$(blocked3 $LIBRE sonda-libre sctp "$AMF2" 38412); check G-9 "libre → AMF tb2 38412/sctp por IP de pod bloqueado [$r]" [ "$r" = BLOCKED ]
r=$(blocked3 $LIBRE sonda-libre sctp "$LB2" 38412);  check G-9 "libre → $LB2:38412/sctp (IP externa) bloqueado [$r]" [ "$r" = BLOCKED ]
check G-9 "libre → UPF tb2 8805/udp (PFCP) no llega"           noarrive "$UPF2" 8805 $LIBRE sonda-libre "$UPF2"
check G-9 "libre → UPF tb2 2152/udp (GTP-U) no llega"          noarrive "$UPF2" 2152 $LIBRE sonda-libre "$UPF2"
check G-9 "libre → $LB2:2152/udp (IP externa) no llega al UPF" noarrive "$UPF2" 2152 $LIBRE sonda-libre "$LB2"
# (a) sonda-upf → tb2 (ruta T-NS-03: salida N6 permitida por NP-5)
if [ $SUPF = 1 ]; then
  r=$(blocked3 $NS1 sonda-upf tcp "$NRF2" 7777);   check G-9 "como-UPF tb1 → NRF tb2 7777/tcp bloqueado [$r]" [ "$r" = BLOCKED ]
  r=$(blocked3 $NS1 sonda-upf sctp "$LB2" 38412);  check G-9 "como-UPF tb1 → $LB2:38412/sctp bloqueado [$r] (T-NS-03)" [ "$r" = BLOCKED ]
  check G-9 "como-UPF tb1 → $LB2:2152/udp no llega al UPF de tb2 (T-NS-03)" noarrive "$UPF2" 2152 $NS1 sonda-upf "$LB2"
  check G-9 "como-UPF tb1 → UPF tb2 8805/udp por IP de pod no llega"       noarrive "$UPF2" 8805 $NS1 sonda-upf "$UPF2"
  r=$(blocked3 $NS1 sonda-upf tcp "$NODE_IP" 6443); check G-12 "como-UPF tb1 → NODE_IP $NODE_IP:6443 bloqueado [$r] (Q-7, H-5)" [ "$r" = BLOCKED ]
else
  bad G-12 "sin sonda-upf no se pudo verificar NP-5 contra NODE_IP"
fi
kubectl -n $NS1 delete pod sonda-upf --wait=false >> "$OUT/kubectl.log" 2>&1; kubectl delete ns $LIBRE --wait=false >> "$OUT/kubectl.log" 2>&1

if [ "${G11:-0}" = 1 ]; then
  step "G-11 · >3 min sin tráfico y luego bajada iniciada desde el UPF (R-7)"
  UEIP=$(kubectl -n $RAN1 exec deploy/ue1 -- ip -br addr show uesimtun0 2>/dev/null | awk '{print $3}' | cut -d/ -f1)
  sleep 200
  kubectl -n $NS1 exec deploy/$REL-upf -c $REL-upf -- ping -c 3 -W 2 "$UEIP" > "$OUT/G11-upf-a-ue.txt" 2>&1 && obs G-11 "UPF → UE $UEIP responde" || obs G-11 "UPF → UE $UEIP sin respuesta (o sin ping en la imagen) -> G11-upf-a-ue.txt"
  kubectl -n $RAN1 exec deploy/ue1 -- ping -I uesimtun0 -c 3 -W 2 10.45.0.1 > "$OUT/G11-ue-a-gw.txt" 2>&1 && obs G-11 "UE → gateway responde" || obs G-11 "UE → gateway sin respuesta"
fi

step "Evidencia de cierre"
for n in $NS1 $NS2; do kubectl -n $n get netpol,quota,limitrange -o wide > "$OUT/objetos-$n.txt" 2>&1; done
kubectl get svc -A -o wide | grep LoadBalancer > "$OUT/lb-antes-de-limpiar.txt"

if [ "${KEEP:-0}" = 1 ]; then
  say "KEEP=1: G-10 no se ejecuta (los testbeds quedan activos)"
else
  step "G-10 · Limpieza"
  for n in $RAN1 $RAN2; do kubectl delete ns $n --wait >> "$OUT/kubectl.log" 2>&1; done
  for n in $NS1 $NS2; do helm uninstall $REL -n $n --wait >> "$OUT/kubectl.log" 2>&1; kubectl delete ns $n --wait >> "$OUT/kubectl.log" 2>&1; done
  sleep 5
  kubectl get ns --no-headers > "$OUT/G10-ns.txt"; kubectl get pv --no-headers > "$OUT/G10-pv.txt" 2>&1
  kubectl get svc -A --no-headers > "$OUT/G10-svc.txt"
  check G-10 "sin namespaces tb-f4a-*"                    nogrep 'tb-f4a-' "$OUT/G10-ns.txt"
  check G-10 "sin PV de los testbeds (PVC de MongoDB)"    nogrep 'tb-f4a-' "$OUT/G10-pv.txt"
  check G-10 "sin Services con $LB1 ni $LB2 (IPs libres)" bash -c "! grep -qE '$LB1 |$LB2 ' '$OUT/G10-svc.txt'"
fi

step "Veredicto"
kill $HB 2>/dev/null; GAP=$(sort -n "$OUT/latido.txt" | tail -1); GAP=${GAP:-0}
say "latido: hueco máximo ${GAP} ms (umbral 3000 ms)"
say "PASS=$PASS FAIL=$FAILS"
CRIT=""; for g in G-1 G-3 G-4 G-6 G-7 G-9 G-10 G-12; do [ -n "${FAILG[$g]:-}" ] && CRIT="$CRIT $g"; done
[ "${KEEP:-0}" = 1 ] && say "(G-10 no evaluado por KEEP=1)"
[ -z "$CRIT" ] && say "GATE F4a EN VERDE (G-1, G-3…G-7, G-9$([ "${KEEP:-0}" = 1 ] || echo ', G-10'), G-12)" || say "GATE F4a EN ROJO: fallan$CRIT"
say "Evidencia: $OUT"
[ "$GAP" -gt 3000 ] && { say "CORRIDA INVÁLIDA (congelamiento): repetir"; exit 100; }
exit $FAILS
