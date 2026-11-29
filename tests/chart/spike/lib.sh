# Funciones comunes de s-a.sh y s-b.sh (spike F4a, spec-fase-4 §2). Se carga con `source`.
# Parámetros del slice PUCP (sobrescribibles por entorno):
export NODE_IP=${NODE_IP:-10.20.11.9}
export POD_CIDR=${POD_CIDR:-10.42.0.0/16} SERVICE_CIDR=${SERVICE_CIDR:-10.43.0.0/16}
export RAN_EMU_CIDR=${RAN_EMU_CIDR:-10.99.0.0/24}
export GNB_OK=${GNB_OK:-10.99.0.10} GNB_OTRO=${GNB_OTRO:-10.99.0.11}
export IMG=${IMG:-docker.io/library/python:3.12-alpine}
LB_DEFAULT=$(kubectl -n metallb-system get ipaddresspool testbeds-pool -o jsonpath='{.spec.addresses[0]}' 2>/dev/null | cut -d- -f1 | cut -d/ -f1)
export LB=${LB:-$LB_DEFAULT}
SETTLE=${SETTLE:-5}        # segundos tras aplicar una política (Calico la programa de forma asíncrona)

PASS=0; FAILS=0; declare -A FAILSTEP=()
row()  { printf '%-4s %-50s esperado=%-8s obtenido=%-30s %s\n' "$@" | tee -a "$OUT/resumen.txt"; }
step() { echo; echo "=== $*" | tee -a "$OUT/resumen.txt"; }
note() { echo "NOTA $*" | tee -a "$OUT/resumen.txt"; }

ip_of() { kubectl -n "$1" get pod "$2" -o jsonpath='{.status.podIP}'; }

# Una sonda: imprime OPEN | BLOCKED | REFUSED | SIN-SOPORTE | ERROR(...)
probe1() {  # ns pod proto host puerto
  local r; r=$(kubectl -n "$1" exec "$2" -- python3 /t/probe.py cli "$3" "$4" "$5" 2>&1 | tail -1)
  echo "$(date +%T) $1/$2 -> $3 $4:$5 : $r" >> "$OUT/sondas.log"
  case "$r" in
    OPEN*) echo OPEN ;;
    *TimeoutError*) echo BLOCKED ;;
    *ConnectionRefused*) echo REFUSED ;;
    SIN-SOPORTE*) echo SIN-SOPORTE ;;
    *) echo "ERROR(${r:0:40})" ;;
  esac
}

# expect <paso> <descripción> <OPEN|BLOCKED|OBS> <ns> <pod> <proto> <host> <puerto> [repeticiones]
#   BLOCKED: se repite 3 veces (spec §2.4) y pasa solo si las 3 son BLOCKED [TimeoutError].
#   OPEN:    pasa con OPEN (o REFUSED: llegó al pod; se anota). OBS: solo se registra.
expect() {
  local paso=$1 desc=$2 exp=$3; shift 3
  local n=${6:-1}; [ "$exp" = BLOCKED ] && n=${6:-3}
  local got=() c ok=1 i
  for ((i=1; i<=n; i++)); do
    c=$(probe1 "$1" "$2" "$3" "$4" "$5"); got+=("$c")
    [ "$c" = SIN-SOPORTE ] && { row "$paso" "$desc" "$exp" "$c" "ABORTA"; echo "El nodo no soporta $3: detener (spec §2.3)."; exit 3; }
    case "$exp" in
      BLOCKED) [ "$c" = BLOCKED ] || ok=0 ;;
      OPEN)    [ "$c" = OPEN ] || [ "$c" = REFUSED ] || ok=0 ;;
    esac
  done
  local g="${got[*]}"; g=${g// /,}
  if [ "$exp" = OBS ]; then row "$paso" "$desc" "-" "$g" "OBSERVACIÓN"
  elif [ $ok = 1 ]; then row "$paso" "$desc" "$exp" "$g" "PASS"; PASS=$((PASS+1))
  else row "$paso" "$desc" "$exp" "$g" "FAIL"; FAILS=$((FAILS+1)); FAILSTEP[$paso]=1
  fi
}

# Latido de validez (mismo criterio que los gates de F1): un hueco > 3000 ms invalida la corrida.
latido_start() {
  ( prev=$(date +%s%N); while :; do sleep 1; now=$(date +%s%N); echo $(( (now-prev)/1000000 )); prev=$now; done ) \
    > "$OUT/latido.txt" 2>/dev/null &
  HB_PID=$!; trap 'kill "$HB_PID" 2>/dev/null' EXIT
}
latido_end() {  # devuelve 100 si la corrida es inválida
  kill "$HB_PID" 2>/dev/null
  local gap; gap=$(sort -n "$OUT/latido.txt" | tail -1); gap=${gap:-0}
  echo "latido: hueco máximo ${gap} ms (umbral 3000 ms)" | tee -a "$OUT/resumen.txt"
  [ "$gap" -gt 3000 ] && { echo "CORRIDA INVÁLIDA (congelamiento del anfitrión): repetir" | tee -a "$OUT/resumen.txt"; return 100; }
  return 0
}

# NP <paso> [cidr]: aplica la política del paso indicado en spike-a (NP-4 con /32 de gNB-ok por defecto)
NP() {
  ALLOWED_RAN_CIDR="${2:-$GNB_OK/32}" envsubst '$ALLOWED_RAN_CIDR $POD_CIDR $SERVICE_CIDR' < "$HERE/np.yaml" \
    | kubectl -n spike-a apply -l step="$1" -f - >> "$OUT/kubectl.log" 2>&1
  sleep "$SETTLE"
}

# DNS desde peer: imprime la IP o FALLA
dns_peer() {
  local r; r=$(kubectl -n spike-a exec peer -- timeout 12 python3 -c \
    "import socket; print(socket.gethostbyname('kubernetes.default.svc.cluster.local'))" 2>&1 | tail -1)
  [[ "$r" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && echo "$r" || echo FALLA
}
expect_dns() {  # paso OK|FALLA
  local r; r=$(dns_peer)
  if { [ "$2" = OK ] && [ "$r" != FALLA ]; } || { [ "$2" = FALLA ] && [ "$r" = FALLA ]; }; then
    row "$1" "DNS desde peer (kubernetes.default)" "$2" "$r" "PASS"; PASS=$((PASS+1))
  else
    row "$1" "DNS desde peer (kubernetes.default)" "$2" "$r" "FAIL"; FAILS=$((FAILS+1)); FAILSTEP[$1]=1
  fi
}
