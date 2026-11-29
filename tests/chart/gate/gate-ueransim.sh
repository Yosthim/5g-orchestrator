#!/usr/bin/env bash
# Gate F1a — parte 2: registro UE + sesión PDU + plano de usuario con UERANSIM (gNB y UEs como pods).
# Desde F4a cubre también el modo dedicated-ip (lo detecta de los values del release):
#   NGAP en <IP dedicada>:38412 y GTP-U en <IP dedicada>:2152; añade la comprobación de que el AMF
#   ve al gNB con su IP real (sin SNAT) y, si hay `conntrack`, lo mismo para GTP-U.
#   RAN fuera de POD_CIDR (spec-fase-4 §2.2):  RAN_POOL=ran-emu GNB_IP=10.99.0.10 UNS=ran-1
#
# Requisito: testbed instalado y listo (bash tests/gate-install.sh) en NS=tb-prueba, REL=tb1.
# Uso (en la VM, desde f1a/):   sudo -v && bash tests/gate-ueransim.sh
#   (`sudo -v` es opcional: si hay credenciales en caché se guarda una captura .pcap de N2/N3/N4)
# Variables: NS=tb-prueba REL=tb1 UNS=ueransim IMAGE=docker.io/gradiant/ueransim:3.2.6 WAIT=180
#            RAN_POOL= (IPPool de Calico para la RAN)  GNB_IP= (IP fija del gNB)   [opcionales, F4]
# Salida: evidencia/ueransim-<fecha>/ con resumen PASS/FAIL. Código de salida = nº de FAIL, o 100 si
# la corrida es INVÁLIDA (latido con hueco > 3000 ms: la VM se congeló; repetir). Los pods de UERANSIM QUEDAN corriendo
# para explorar a mano; se borran con:  kubectl delete namespace ueransim
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); GEN=${GEN:-$HERE/ueransim/gen_ueransim.py}
cd "$(dirname "$0")/.."
NS=${NS:-tb-prueba}; REL=${REL:-tb1}; UNS=${UNS:-ueransim}; WAIT=${WAIT:-180}
RAN_POOL=${RAN_POOL:-}; GNB_IP=${GNB_IP:-}
IMAGE=${IMAGE:-docker.io/gradiant/ueransim:3.2.6}
OUT=${OUT:-evidencia/ueransim-$(date +%Y%m%d-%H%M%S)}; mkdir -p "$OUT"
PASS=0; FAILS=0
ok()   { echo "PASS  $*" | tee -a "$OUT/resumen.txt"; PASS=$((PASS+1)); }
bad()  { echo "FAIL  $*" | tee -a "$OUT/resumen.txt"; FAILS=$((FAILS+1)); }
warn() { echo "WARN  $*" | tee -a "$OUT/resumen.txt"; }
step() { echo; echo "=== $*"; }
# espera hasta $WAIT s a que aparezca un texto en los logs de un deployment.
# Devuelve 0 explícitamente al encontrarlo: el estado de un bucle until/while es el del último
# comando del CUERPO, así que `until …; do …; [ $t -ge $WAIT ] && return 1; done` devolvía 1
# (falso negativo) siempre que hubiera tenido que esperar al menos una vuelta.
# Los logs se capturan antes del grep: con pipefail, `kubectl logs | grep -q` puede fallar por
# SIGPIPE si grep termina antes de que kubectl acabe de escribir.
wait_log() {  # ns deploy patrón
  local t=0 out
  while :; do
    out=$(kubectl logs -n "$1" "deploy/$2" 2>/dev/null)
    grep -q -- "$3" <<<"$out" && return 0
    [ "$t" -ge "$WAIT" ] && return 1
    sleep 3; t=$((t+3))
  done
}
# % de pérdida de un fichero de salida de ping (para dejarlo en el resumen)
loss() { grep -o '[0-9.]*% packet loss' "$1" 2>/dev/null | head -1; }

step "0. Precondiciones"
helm status "$REL" -n "$NS" >/dev/null 2>&1 || { echo "ERROR: no existe el release $REL en $NS (ejecuta tests/gate-install.sh)"; exit 2; }
helm get values "$REL" -n "$NS" -o yaml > "$OUT/00-values.yaml"
read -r ADDR NGAP UESUBNET GW MODE <<<"$(python3 - "$OUT/00-values.yaml" <<'EOF'
import sys, yaml, ipaddress
g = yaml.safe_load(open(sys.argv[1]))["global"]
net = ipaddress.ip_network(g["ueSubnet"])
e = g["exposure"]; mode = e.get("mode", "hostport")
port = 38412 if mode == "dedicated-ip" else e.get("ngapNodePort", 30412)
print(e["address"], port, net, net.network_address + 1, mode)
EOF
)"
echo "modo=$MODE  NGAP=$ADDR:$NGAP  GTP-U=$ADDR:2152  ueSubnet=$UESUBNET  gateway=$GW" | tee "$OUT/00-connection-info.txt"
kubectl get pods -n "$NS" -o wide > "$OUT/00-testbed-pods.txt"
if [ "$MODE" = dedicated-ip ]; then
  VIA="la IP dedicada (LoadBalancer)"
  kubectl get svc -n "$NS" -o wide > "$OUT/00-testbed-svc.txt"
  for s in amf-ngap upf-gtpu; do
    EIP=$(kubectl get svc -n "$NS" "$REL-$s" -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null)
    [ "$EIP" = "$ADDR" ] && ok "Service $REL-$s con la IP externa $ADDR" || bad "Service $REL-$s sin la IP externa $ADDR (tiene '$EIP')"
  done
else
  VIA="el NodePort (hostport)"
fi

step "1. Latido (validez) y captura de tráfico (opcional, requiere sudo en caché)"
# Mismo criterio que el experimento de aprovisionamiento: una muestra por segundo; un hueco
# > 3000 ms significa que la VM se congeló y lo que falle después mide el entorno, no el chart.
TSTART=$(date +%s)
( prev=$(date +%s%N); while :; do sleep 1; now=$(date +%s%N); echo $(( (now-prev)/1000000 )); prev=$now; done ) \
  > "$OUT/latido.txt" 2>/dev/null &
HB_PID=$!; trap 'kill "$HB_PID" 2>/dev/null' EXIT
PCAP_PID=""
if sudo -n true 2>/dev/null && command -v tcpdump >/dev/null; then
  sudo -n tcpdump -i any -nn -s 0 -U -w "$OUT/gate.pcap" \
    "sctp or udp port 2152 or udp port 8805 or icmp" >/dev/null 2>"$OUT/tcpdump.err" &
  PCAP_PID=$!; sleep 2; echo "tcpdump activo (pid $PCAP_PID) -> $OUT/gate.pcap"
else
  echo "(sin captura: ejecuta 'sudo -v' antes del script para obtener gate.pcap)"
fi

step "2. Despliegue de UERANSIM (gNB + 1 UE por suscriptor), configurado con connection-info"
GEN_ARGS=()
[ -n "$RAN_POOL" ] && GEN_ARGS+=(--ip-pool "$RAN_POOL")
[ -n "$GNB_IP" ] && GEN_ARGS+=(--gnb-ip "$GNB_IP")
python3 "$GEN" "$OUT/00-values.yaml" --namespace "$UNS" --image "$IMAGE" ${GEN_ARGS[@]+"${GEN_ARGS[@]}"} > "$OUT/02-ueransim.yaml" \
  || { echo "ERROR: gen_ueransim.py falló"; exit 2; }
kubectl delete namespace "$UNS" --wait --ignore-not-found >/dev/null 2>&1
T0=$(date +%s)
kubectl apply -f "$OUT/02-ueransim.yaml" | tee "$OUT/02-apply.txt"
UES=$(kubectl get deploy -n "$UNS" -o name | sed 's#deployment.apps/##' | grep '^ue' | sort)
kubectl wait -n "$UNS" --for=condition=Available deploy --all --timeout="${WAIT}s" >/dev/null && ok "pods de UERANSIM en ejecución" || bad "pods de UERANSIM no arrancan"

step "3. N2: NG Setup del gNB contra el AMF vía $VIA $ADDR:$NGAP/SCTP"
if wait_log "$UNS" gnb "NG Setup procedure is successful"; then ok "gNB: NG Setup exitoso (NGAP por $VIA)"; else bad "gNB: NG Setup no completado"; fi

step "4. Registro + sesión PDU de cada UE"
for ue in $UES; do
  wait_log "$UNS" "$ue" "Initial Registration is successful" && ok "$ue: registro inicial exitoso (5G-AKA)" || bad "$ue: registro no completado"
  wait_log "$UNS" "$ue" "PDU Session establishment is successful" && ok "$ue: sesión PDU establecida" || bad "$ue: sesión PDU no establecida"
  wait_log "$UNS" "$ue" "TUN interface\[uesimtun0" && ok "$ue: interfaz uesimtun0 arriba" || bad "$ue: sin uesimtun0"
done
T1=$(date +%s); echo "tiempo hasta UEs con sesión: $((T1-T0)) s (desde kubectl apply)" | tee "$OUT/04-tiempo.txt"

step "5. Plano de usuario (N3/N6)"
NRF_IP=$(kubectl get pod -n "$NS" -l app.kubernetes.io/name=nrf -o jsonpath='{.items[0].status.podIP}')
for ue in $UES; do
  kubectl exec -n "$UNS" "deploy/$ue" -- sh -c 'ip -br addr show uesimtun0; echo; ip rule; echo; ip route show table all | grep uesimtun0' > "$OUT/05-$ue-red.txt" 2>&1
  UEIP=$(awk '/uesimtun0/{split($3,a,"/"); print a[1]; exit}' "$OUT/05-$ue-red.txt")
  if [ -n "$UEIP" ] && python3 -c "import ipaddress,sys; sys.exit(0 if ipaddress.ip_address('$UEIP') in ipaddress.ip_network('$UESUBNET') else 1)"; then
    ok "$ue: IP $UEIP dentro de ueSubnet $UESUBNET"
  else bad "$ue: IP '$UEIP' fuera de $UESUBNET"; fi
  F="$OUT/05-$ue-ping-gateway.txt"
  kubectl exec -n "$UNS" "deploy/$ue" -- ping -I uesimtun0 -c 4 -W 2 "$GW" > "$F" 2>&1 \
    && ok "$ue: ping al gateway del UPF ($GW) por el túnel GTP-U (N3) [$(loss "$F")]" || bad "$ue: ping a $GW falló [$(loss "$F")]"
  F="$OUT/05-$ue-ping-cluster.txt"
  kubectl exec -n "$UNS" "deploy/$ue" -- ping -I uesimtun0 -c 4 -W 2 "$NRF_IP" > "$F" 2>&1 \
    && ok "$ue: ping a un pod del clúster ($NRF_IP) vía N6 + MASQUERADE del UPF [$(loss "$F")]" || bad "$ue: ping a $NRF_IP falló [$(loss "$F")]"
  F="$OUT/05-$ue-ping-internet.txt"
  kubectl exec -n "$UNS" "deploy/$ue" -- ping -I uesimtun0 -c 4 -W 3 8.8.8.8 > "$F" 2>&1 \
    && ok "$ue: ping a Internet (8.8.8.8) [$(loss "$F")]" || warn "$ue: ping a 8.8.8.8 sin respuesta (depende del NAT de VirtualBox; no bloquea el gate)"
done

step "6. Lado del core (logs del testbed desde el inicio del gate)"
SINCE=$(( $(date +%s) - T0 + 30 ))s
for d in amf smf upf; do kubectl logs -n "$NS" "deploy/$REL-$d" --since="$SINCE" > "$OUT/06-logs-$d.txt" 2>&1; done
grep -q "gNB-N2 accepted" "$OUT/06-logs-amf.txt" && ok "AMF: gNB aceptado en N2" || bad "AMF: no registra la conexión N2 del gNB"
# IP de origen: la que el AMF registra al aceptar al gNB frente a la IP real del pod gNB.
GNB_POD_IP=$(kubectl get pod -n "$UNS" -l app.kubernetes.io/name=gnb -o jsonpath='{.items[0].status.podIP}' 2>/dev/null)
SEEN=$(sed 's/\x1b\[[0-9;]*m//g' "$OUT/06-logs-amf.txt" | grep -o 'gNB-N2 accepted\[[0-9.]*\]' | tail -1 | grep -o '[0-9.]*\]' | tr -d ']')
echo "IP del gNB: $GNB_POD_IP ; origen NGAP visto por el AMF: ${SEEN:-?}" | tee "$OUT/06-origen.txt"
if [ "$MODE" = dedicated-ip ]; then
  if [ -n "$SEEN" ] && [ "$SEEN" = "$GNB_POD_IP" ]; then ok "AMF ve al gNB con su IP real ($SEEN): NGAP sin SNAT"
  else bad "AMF ve '${SEEN:-?}' como origen NGAP y el gNB es $GNB_POD_IP (¿SNAT?)"; fi
  if sudo -n true 2>/dev/null && command -v conntrack >/dev/null; then
    UPF_IP=$(kubectl get pod -n "$NS" -l app.kubernetes.io/name=upf -o jsonpath='{.items[0].status.podIP}' 2>/dev/null)
    sudo -n conntrack -L -p udp --dport 2152 2>/dev/null | grep "dst=$ADDR " > "$OUT/06-conntrack-gtpu.txt"
    if grep -q "src=$GNB_POD_IP dst=$ADDR .*src=$UPF_IP dst=$GNB_POD_IP " "$OUT/06-conntrack-gtpu.txt"; then
      ok "GTP-U: gNB $GNB_POD_IP -> $ADDR:2152 -> UPF $UPF_IP, con respuesta hacia el gNB (sin SNAT)"
    else warn "GTP-U: no encuentro en conntrack el flujo gNB -> $ADDR:2152 sin SNAT -> ver 06-conntrack-gtpu.txt"; fi
  else
    echo "(sin evidencia conntrack de GTP-U: requiere 'sudo -v' y el paquete conntrack)"
  fi
fi
for ue in $UES; do
  IMSI=$(kubectl get configmap -n "$UNS" "$ue" -o jsonpath='{.data.ue\.yaml}' | grep -o 'imsi-[0-9]\+' | head -1)
  grep -q "\[$IMSI\] Registration complete" "$OUT/06-logs-amf.txt" && ok "AMF: $IMSI Registration complete" || bad "AMF: sin 'Registration complete' de $IMSI"
  grep -q "UE SUPI\[$IMSI\] DNN" "$OUT/06-logs-smf.txt" && ok "SMF: sesión de $IMSI con IP asignada" || bad "SMF: sin sesión de $IMSI"
done
grep -q "de-associated" "$OUT/06-logs-smf.txt" && bad "PFCP se desasoció durante el gate" || ok "PFCP estable durante el gate"

step "7. Evidencia UERANSIM"
kubectl get pods -n "$UNS" -o wide > "$OUT/07-pods.txt"
kubectl logs -n "$UNS" deploy/gnb > "$OUT/07-logs-gnb.txt" 2>&1
for ue in $UES; do
  kubectl logs -n "$UNS" "deploy/$ue" > "$OUT/07-logs-$ue.txt" 2>&1
  kubectl exec -n "$UNS" "deploy/$ue" -- sh -c 'N=$(command -v nr-cli || echo /usr/local/bin/nr-cli); for u in $($N -d); do echo "## $u"; $N "$u" -e status; $N "$u" -e ps-list; done' > "$OUT/07-nrcli-$ue.txt" 2>&1
done
kubectl exec -n "$UNS" deploy/gnb -- sh -c 'N=$(command -v nr-cli || echo /usr/local/bin/nr-cli); for g in $($N -d); do echo "## $g"; $N "$g" -e status; $N "$g" -e ue-list; done' > "$OUT/07-nrcli-gnb.txt" 2>&1

if [ -n "$PCAP_PID" ]; then sudo -n kill "$PCAP_PID" 2>/dev/null; sleep 1; echo "captura: $OUT/gate.pcap (Wireshark: filtro 'ngap || gtp || pfcp || icmp')"; fi

step "8. Validez de la corrida"
kill "$HB_PID" 2>/dev/null; wait "$HB_PID" 2>/dev/null
GAP=$(sort -n "$OUT/latido.txt" | tail -1); GAP=${GAP:-0}
# mensajes del kernel durante el gate (soft lockups, saltos de reloj); sin sudo puede quedar vacío
{ journalctl -k --since "@$TSTART" --no-pager 2>/dev/null || sudo -n journalctl -k --since "@$TSTART" --no-pager 2>/dev/null; } > "$OUT/08-kernel.txt"
# huella de un congelamiento en el core: el NRF da de baja a todas las NFs a la vez por falta de heartbeat
grep -h "No heartbeat" "$OUT/06-logs-amf.txt" "$OUT/06-logs-smf.txt" 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g' > "$OUT/08-nrf-heartbeat.txt"
grep -H "Radio link failure" "$OUT"/07-logs-ue*.txt > "$OUT/08-rlf.txt" 2>/dev/null
echo "latido: hueco máximo ${GAP} ms (umbral 3000 ms)" | tee -a "$OUT/resumen.txt"
[ -s "$OUT/08-rlf.txt" ] && warn "UERANSIM: pérdida de radio simulada (RLF) durante el gate -> ver 08-rlf.txt"
[ -s "$OUT/08-nrf-heartbeat.txt" ] && warn "core: NFs dadas de baja en el NRF por falta de heartbeat -> ver 08-nrf-heartbeat.txt"
grep -qi "soft lockup" "$OUT/08-kernel.txt" && warn "kernel: soft lockup durante el gate -> ver 08-kernel.txt"

echo; echo "=== RESUMEN: $PASS PASS, $FAILS FAIL  ->  $OUT/resumen.txt"
echo "UERANSIM sigue corriendo. Para explorar:  kubectl exec -n $UNS -it deploy/ue1 -- bash"
echo "Para borrarlo:  kubectl delete namespace $UNS"
if [ "$GAP" -gt 3000 ]; then
  echo "=== CORRIDA INVÁLIDA: la VM se congeló (${GAP} ms sin muestras). Los FAIL posteriores miden el entorno," | tee -a "$OUT/resumen.txt"
  echo "    no el chart. Repite el gate (kubectl delete namespace $UNS && bash tests/gate-ueransim.sh)." | tee -a "$OUT/resumen.txt"
  exit 100
fi
exit $FAILS
