#!/bin/bash
# [fork open5gs-core-full] Preparación del plano de usuario (N6) del UPF.
# Corre en el initContainer "tun-create" (privilegiado, vida corta). Deja listo, dentro
# del namespace de red del pod:
#   1. ogstun (TUN persistente) con dueño = uid del contenedor UPF, para que open5gs-upfd
#      se conecte (TUNSETIFF) sin CAP_NET_ADMIN ni root.
#   2. gateway del pool de UEs en ogstun (= session.gateway del SMF).
#   3. net.ipv4.ip_forward=1 (Calico lo deja en 0 dentro del pod).
#   4. MASQUERADE del pool de UEs hacia fuera de ogstun (sin NAT el registro y la sesión
#      PDU funcionan, pero el ping por el túnel falla en silencio).
# Idempotente: si el init se reintenta en el mismo pod, reutiliza lo que ya existe.
set -euo pipefail

echo "[tun-create] inicio"
TUN_OWNER={{ .Values.containerSecurityContext.runAsUser | default 0 | int }}
TUN_GROUP={{ .Values.containerSecurityContext.runAsGroup | default 0 | int }}

{{- range (include "o5gs.contract.upf.subnetList" . | fromYamlArray) }}
{{- if .createDev }}
DEV={{ .dev | quote }}
if ip link show "$DEV" >/dev/null 2>&1; then
    echo "[tun-create] $DEV ya existe: se reutiliza"
else
    ip tuntap add name "$DEV" mode tun user "$TUN_OWNER" group "$TUN_GROUP"
    echo "[tun-create] $DEV creado (dueño uid=$TUN_OWNER gid=$TUN_GROUP)"
fi
ip link set dev "$DEV" txqueuelen 4096
ip addr replace {{ .gateway }}/{{ .mask }} dev "$DEV"
ip link set "$DEV" up
{{- if .enableNAT }}
RULE="-s {{ .subnet }} ! -o $DEV -j MASQUERADE"
iptables -t nat -C POSTROUTING $RULE 2>/dev/null || iptables -t nat -A POSTROUTING $RULE
{{- end }}
{{- end }}
{{- end }}

if [ "$(cat /proc/sys/net/ipv4/ip_forward)" != "1" ]; then
    sysctl -w net.ipv4.ip_forward=1 >/dev/null
fi

# Resumen (queda en los logs del initContainer como evidencia)
echo "[tun-create] ip_forward=$(cat /proc/sys/net/ipv4/ip_forward)"
ip -br addr show
iptables -t nat -S POSTROUTING | grep MASQUERADE || true
echo "[tun-create] fin"
