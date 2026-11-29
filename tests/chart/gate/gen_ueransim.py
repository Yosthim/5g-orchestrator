#!/usr/bin/env python3
"""Genera el manifiesto de UERANSIM (gNB + 1 UE por suscriptor) para los gates de F1a y F4a.

Se configura con los MISMOS datos que el motor entregará en connection-info (y que muestra
el NOTES del chart): PLMN, TAC, slices, DNN, exposure.address y ngapNodePort, más IMSI/K/OPc
de cada suscriptor. Así el gate valida la ruta de exposición real (NodePort SCTP 30412 y
hostPort GTP-U 2152 en la IP del nodo), no los Services internos del testbed.

Diseño:
- Namespace propio ("ueransim"): la RAN simulada es "externa" al testbed; se borra aparte.
- gNB como pod (no en el host): su IP GTP-U es la del pod, distinta de exposure.address, y
  así el DNAT del hostPort del UPF no captura el tráfico de bajada hacia el gNB.
- Imagen gradiant/ueransim:3.2.6 (UERANSIM v3.2.6). Config completa vía ConfigMap; el script
  de arranque solo sustituye la IP del pod (__POD_IP__) y la del gNB (__GNB_IP__).
- UE sin modo privilegiado: UERANSIM v3.2.6 solo usa TUNSETIFF, ioctl de interfaz y
  `ip rule/route` (src/ue/tun/config.cpp) -> CAP_NET_ADMIN + /dev/net/tun (+ CAP_NET_RAW solo
  para `ping -I uesimtun0` del gate). gNB sin capabilities.

Modos de exposición (global.exposure.mode de los values del release):
- hostport (F1):      NGAP = exposure.address : ngapNodePort ; GTP-U = hostPort 2152 del nodo.
- dedicated-ip (F4):  NGAP = exposure.address : 38412 ; GTP-U = exposure.address : 2152 (MetalLB).

RAN emulada fuera de POD_CIDR (F4, spec-fase-4 §2.2) — opcional:
- --ip-pool <pool>:  anota el namespace con cni.projectcalico.org/ipv4pools para que gNB y UEs
                     tomen IP de ese IPPool de Calico (p. ej. "ran-emu").
- --gnb-ip <IP>:     fija la IP del pod gNB (cni.projectcalico.org/ipAddrs; debe pertenecer a un
                     IPPool de Calico). Las UEs usan esa IP directamente (sin DNS) y el Deployment
                     del gNB pasa a estrategia Recreate (una IP fija no admite dos pods a la vez).
Sin estas opciones el manifiesto es idéntico al de F1 (pods con IP de POD_CIDR).

Uso:
  helm get values tb1 -n tb-prueba -o yaml > /tmp/v.yaml
  python3 tests/ueransim/gen_ueransim.py /tmp/v.yaml > ueransim.yaml
  python3 tests/ueransim/gen_ueransim.py /tmp/v.yaml --namespace ran-1 --ip-pool ran-emu --gnb-ip 10.99.0.10
"""
import argparse, sys
import yaml

p = argparse.ArgumentParser()
p.add_argument("values", help="values del release (helm get values <rel> -o yaml)")
p.add_argument("--namespace", default="ueransim")
p.add_argument("--image", default="docker.io/gradiant/ueransim:3.2.6")
p.add_argument("--ip-pool", default="", help="IPPool de Calico para los pods de la RAN (anotación del namespace)")
p.add_argument("--gnb-ip", default="", help="IP fija del pod gNB (dentro de un IPPool de Calico)")
a = p.parse_args()

v = yaml.safe_load(open(a.values))
g, subs = v["global"], v.get("subscribers") or []
if not subs:
    sys.exit("los values no tienen subscribers")
e = g["exposure"]
mode = e.get("mode")
if mode == "hostport":
    ngap_port = int(e.get("ngapNodePort", 30412))    # NodePort SCTP del Service NGAP
elif mode == "dedicated-ip":
    ngap_port = 38412                                # puerto estándar en la IP dedicada (ngapNodePort se ignora)
else:
    sys.exit(f"global.exposure.mode desconocido: {mode!r} (esperado hostport | dedicated-ip)")
if not e.get("address"):
    sys.exit("los values no tienen global.exposure.address")
mcc, mnc = str(g["plmn"]["mcc"]), str(g["plmn"]["mnc"])


def snssai(s):
    d = {"sst": int(s["sst"])}
    if s.get("sd"):
        d["sd"] = int(str(s["sd"]), 16)          # UERANSIM: entero (0x000001 -> 1)
    return d


gnb_cfg = {
    "mcc": mcc, "mnc": mnc,
    "nci": "0x000000010", "idLength": 32, "tac": int(g["tac"]),
    "linkIp": "__POD_IP__", "ngapIp": "__POD_IP__", "gtpIp": "__POD_IP__",
    # connection-info: NGAP = exposure.address : ngapNodePort (hostport) | 38412 (dedicated-ip), SCTP
    "amfConfigs": [{"address": e["address"], "port": ngap_port}],
    "slices": [snssai(s) for s in g["slices"]],
    "ignoreStreamIds": True,
}


def ue_cfg(s):
    sl = snssai(s.get("slice") or g["slices"][0])
    return {
        "supi": f"imsi-{s['imsi']}", "mcc": mcc, "mnc": mnc,
        "key": s["k"], "op": s["opc"], "opType": "OPC", "amf": "8000",
        "imei": "356938035643803", "imeiSv": "4370816125816151",
        "gnbSearchList": ["__GNB_IP__"],
        "uacAic": {"mps": False, "mcs": False},
        "uacAcc": {"normalClass": 0, "class11": False, "class12": False, "class13": False,
                   "class14": False, "class15": False},
        "sessions": [{"type": "IPv4", "apn": s.get("dnn") or g["dnn"], "slice": sl}],
        "configured-nssai": [sl], "default-nssai": [sl],
        "integrity": {"IA1": True, "IA2": True, "IA3": True},
        "ciphering": {"EA1": True, "EA2": True, "EA3": True},
        "integrityMaxRate": {"uplink": "full", "downlink": "full"},
    }


ns = a.namespace
labels = lambda name: {"app.kubernetes.io/name": name, "app.kubernetes.io/part-of": "ueransim-gate"}
res = {"requests": {"cpu": "20m", "memory": "16Mi"}, "limits": {"cpu": "250m", "memory": "64Mi"}}
binsh = ('BIN=$(command -v {b} || ls /usr/local/bin/{b} /UERANSIM/build/{b} 2>/dev/null | head -1); '
         '[ -x "$BIN" ] || {{ echo "no encuentro {b} en la imagen"; exit 1; }}; ')

ns_meta = {"name": ns}
if a.ip_pool:
    ns_meta["annotations"] = {"cni.projectcalico.org/ipv4pools": f'["{a.ip_pool}"]'}
gnb_pod_meta = {"labels": labels("gnb")}
gnb_spec_extra = {}
if a.gnb_ip:
    gnb_pod_meta["annotations"] = {"cni.projectcalico.org/ipAddrs": f'["{a.gnb_ip}"]'}
    gnb_spec_extra["strategy"] = {"type": "Recreate"}
# cómo obtiene cada UE la IP del gNB: fija (sin DNS) o por el Service headless
if a.gnb_ip:
    find_gnb = f'GNB_IP={a.gnb_ip}; echo "gNB: $GNB_IP"; '
else:
    find_gnb = (f'until GNB_IP=$(getent hosts gnb.{ns}.svc.cluster.local | awk \'{{print $1; exit}}\') && [ -n "$GNB_IP" ]; do '
                'echo "esperando al gNB..."; sleep 2; done; echo "gNB: $GNB_IP"; ')

docs = [{"apiVersion": "v1", "kind": "Namespace", "metadata": ns_meta}]
docs.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "gnb", "namespace": ns},
             "data": {"gnb.yaml": yaml.safe_dump(gnb_cfg, sort_keys=False)}})
# Service headless: nombre estable para que las UEs encuentren al gNB (simulación de radio, UDP 4997)
docs.append({"apiVersion": "v1", "kind": "Service", "metadata": {"name": "gnb", "namespace": ns},
             "spec": {"clusterIP": "None", "publishNotReadyAddresses": True,
                      "selector": labels("gnb"), "ports": [{"name": "rls", "port": 4997, "protocol": "UDP"}]}})
docs.append({
    "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "gnb", "namespace": ns, "labels": labels("gnb")},
    "spec": {"replicas": 1, **gnb_spec_extra, "selector": {"matchLabels": labels("gnb")}, "template": {
        "metadata": gnb_pod_meta,
        "spec": {"containers": [{
            "name": "gnb", "image": a.image, "imagePullPolicy": "IfNotPresent",
            "command": ["/bin/bash", "-c"],
            "args": [binsh.format(b="nr-gnb") +
                     'sed "s/__POD_IP__/${POD_IP}/g" /config/gnb.yaml > /tmp/gnb.yaml && cat /tmp/gnb.yaml && '
                     'exec "$BIN" -c /tmp/gnb.yaml'],
            "env": [{"name": "POD_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}}],
            "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
            "resources": res,
            "volumeMounts": [{"name": "config", "mountPath": "/config"}]}],
            "volumes": [{"name": "config", "configMap": {"name": "gnb"}}]}}}})

for i, s in enumerate(subs, 1):
    name = f"ue{i}"
    docs.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": ns},
                 "data": {"ue.yaml": yaml.safe_dump(ue_cfg(s), sort_keys=False)}})
    docs.append({
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": ns, "labels": labels(name)},
        "spec": {"replicas": 1, "selector": {"matchLabels": labels(name)}, "template": {
            "metadata": {"labels": labels(name)},
            "spec": {"containers": [{
                "name": "ue", "image": a.image, "imagePullPolicy": "IfNotPresent",
                "command": ["/bin/bash", "-c"],
                "args": [binsh.format(b="nr-ue") + find_gnb +
                         'sed "s/__GNB_IP__/${GNB_IP}/g" /config/ue.yaml > /tmp/ue.yaml && '
                         'exec "$BIN" -c /tmp/ue.yaml'],
                # NET_ADMIN: crear uesimtun0 (TUNSETIFF), asignarle IP (ioctl) e `ip rule/route`.
                # NET_RAW: solo para las pruebas `ping -I uesimtun0` (SO_BINDTODEVICE).
                "securityContext": {"allowPrivilegeEscalation": False,
                                    "capabilities": {"drop": ["ALL"], "add": ["NET_ADMIN", "NET_RAW"]}},
                "resources": res,
                "volumeMounts": [{"name": "config", "mountPath": "/config"},
                                 {"name": "dev-net-tun", "mountPath": "/dev/net/tun"}]}],
                "volumes": [{"name": "config", "configMap": {"name": name}},
                            {"name": "dev-net-tun", "hostPath": {"path": "/dev/net/tun", "type": "CharDevice"}}]}}}})

print("# Generado por tests/ueransim/gen_ueransim.py — NO editar a mano")
print(yaml.safe_dump_all(docs, sort_keys=False))
