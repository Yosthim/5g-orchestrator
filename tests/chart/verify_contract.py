#!/usr/bin/env python3
"""Verifica con `helm template` que cada clave del contrato (doc maestro 4.2) llega a la NF
que la necesita, en ambos modos de exposición, y que los values inválidos se rechazan.

Uso:  python3 tests/verify_contract.py [--helm helm] [--chart ./open5gs-core-full]
Requiere: helm 3.16+, python3 con PyYAML (en Ubuntu: paquete python3-yaml).
Sale con código 1 si alguna comprobación falla.
"""
import argparse, copy, os, subprocess, sys, tempfile
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REL = "tb"
fails = 0


def check(cond, msg):
    global fails
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        fails += 1


def render(helm, chart, values):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.safe_dump(values, f)
    try:
        p = subprocess.run([helm, "template", REL, chart, "-n", "tb-test", "-f", f.name],
                           capture_output=True, text=True)
    finally:
        os.unlink(f.name)
    if p.returncode != 0:
        return None, p.stderr.strip()
    docs = [d for d in yaml.safe_load_all(p.stdout) if d]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}, ""


def nf_config(objs, nf):
    """Config Open5GS de la NF ya decodificada (ConfigMap <rel>-<nf>, clave <nf>.yaml)."""
    return yaml.safe_load(objs[("ConfigMap", f"{REL}-{nf}")]["data"][f"{nf}.yaml"])[nf]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--helm", default="helm")
    ap.add_argument("--chart", default=os.path.join(HERE, "..", "open5gs-core-full"))
    a = ap.parse_args()
    base = yaml.safe_load(open(os.path.join(HERE, "contract-values.yaml")))
    g = base["global"]
    plmn = {"mcc": g["plmn"]["mcc"], "mnc": g["plmn"]["mnc"]}
    gw = "10.60.0.1"

    print("== modo hostport (values: tests/contract-values.yaml)")
    o, err = render(a.helm, a.chart, base)
    if o is None:
        print(err); sys.exit(1)

    amf = nf_config(o, "amf")
    check(all(x["plmn_id"] == plmn for x in amf["guami"]), f"global.plmn -> AMF guami {plmn}")
    check(amf["tai"] == [{"plmn_id": plmn, "tac": g["tac"]}], f"global.plmn+tac -> AMF tai (tac={g['tac']})")
    check(amf["plmn_support"] == [{"plmn_id": plmn, "s_nssai": g["slices"]}], f"global.slices -> AMF plmn_support.s_nssai {g['slices']}")
    nrf = nf_config(o, "nrf")
    check(nrf["serving"] == [{"plmn_id": plmn}], "global.plmn -> NRF serving")
    nsi = nf_config(o, "nssf")["sbi"]["client"]["nsi"]
    check([x["s_nssai"] for x in nsi] == [{k: str(v) for k, v in s.items()} for s in g["slices"]],
          "global.slices -> NSSF nsi (1 por slice)")
    check(all(x["uri"] == f"http://{REL}-nrf-sbi:7777" for x in nsi), "NSSF nsi.uri -> NRF del release")
    smf = nf_config(o, "smf")
    check(smf["session"] == [{"subnet": g["ueSubnet"], "gateway": gw, "dnn": g["dnn"]}],
          f"global.ueSubnet+dnn -> SMF session (gateway {gw})")
    upf = nf_config(o, "upf")
    check(upf["session"] == [{"subnet": g["ueSubnet"], "gateway": gw, "dnn": g["dnn"], "dev": "ogstun"}],
          "global.ueSubnet+dnn -> UPF session")
    check(upf["gtpu"]["server"][0].get("advertise") == g["exposure"]["address"],
          "global.exposure.address -> UPF gtpu.advertise (F-TEID)")
    ep = o[("ConfigMap", f"{REL}-upf-entrypoint")]["data"]["k8s-entrypoint.sh"]
    check('DEV="ogstun"' in ep and f'ip addr replace {gw}/16 dev "$DEV"' in ep, "UPF entrypoint: gateway/máscara en ogstun")
    check(f'RULE="-s {g["ueSubnet"]} ! -o $DEV -j MASQUERADE"' in ep and "iptables -t nat -C POSTROUTING $RULE" in ep,
          "UPF entrypoint: MASQUERADE del ueSubnet (idempotente -C || -A)")
    check("TUN_OWNER=999" in ep and 'user "$TUN_OWNER"' in ep, "UPF entrypoint: ogstun con dueño uid 999")
    pod = o[("Deployment", f"{REL}-upf")]["spec"]["template"]["spec"]
    main, init = pod["containers"][0], pod["initContainers"][0]
    sc = main["securityContext"]
    check(sc.get("runAsUser") == 999 and sc.get("privileged") is False and sc.get("capabilities") == {"drop": ["ALL"]}
          and sc.get("allowPrivilegeEscalation") is False, "UPF open5gs-upfd: uid 999, sin capabilities ni privilegio")
    check(any(m["mountPath"] == "/dev/net/tun" for m in main["volumeMounts"])
          and any(v.get("hostPath", {}).get("path") == "/dev/net/tun" for v in pod["volumes"]), "UPF: /dev/net/tun montado (hostPath CharDevice)")
    check(init["securityContext"].get("privileged") is True, "UPF tun-create: privilegiado (solo el initContainer)")

    svc = o[("Service", f"{REL}-amf-ngap")]["spec"]
    port = svc["ports"][0]
    check(svc["type"] == "NodePort" and port.get("nodePort") == g["exposure"]["ngapNodePort"]
          and port["protocol"] == "SCTP", "exposure.ngapNodePort -> AMF Service NodePort/SCTP")
    upf_ports = o[("Deployment", f"{REL}-upf")]["spec"]["template"]["spec"]["containers"][0]["ports"]
    gtpu = [p for p in upf_ports if p["name"] == "gtpu"][0]
    check(gtpu.get("hostPort") == 2152 and gtpu.get("hostIP") == g["exposure"]["address"],
          "hostport -> UPF hostPort 2152 en exposure.address")
    check(o[("Service", f"{REL}-upf-gtpu")]["spec"]["type"] == "ClusterIP", "hostport -> Service GTP-U sigue interno")
    check(o[("Service", f"{REL}-upf-pfcp")]["spec"].get("clusterIP") == "None",
          "Service PFCP del UPF headless (sin DNAT: evita colisión conntrack en 8805)")
    smf_init = o[("Deployment", f"{REL}-smf")]["spec"]["template"]["spec"].get("initContainers", [])
    check(any(f"getent hosts {REL}-upf-pfcp" in i["args"][0] for i in smf_init),
          "SMF espera a que <release>-upf-pfcp resuelva (Open5GS hace assert si falla)")

    print("== suscriptores (Secret + Job post-install)")
    sec = o[("Secret", f"{REL}-subscribers")]["stringData"]["subscribers.txt"].split("\n")
    sec = [l for l in sec if l.strip()]
    s1, s2 = base["subscribers"]
    check(sec[0].split() == [s1["imsi"], s1["k"].upper(), s1["opc"].upper(), g["dnn"], "1", "000001"],
          "subscriber sin slice -> global.slices[0] y global.dnn (add_ue_with_slice)")
    check(sec[1].split() == [s2["imsi"], s2["k"].upper(), s2["opc"].upper(), "testnet", "1", "-"],
          "subscriber sst=1 sin SD -> marcador '-' (add_ue_with_apn)")
    job = o[("Job", f"{REL}-subscribers")]
    ann = job["metadata"]["annotations"]
    check(ann.get("helm.sh/hook") == "post-install,post-upgrade"
          and ann.get("helm.sh/hook-delete-policy") == "before-hook-creation", "Job es hook post-install/post-upgrade")
    spec = job["spec"]["template"]["spec"]
    check(yaml.safe_dump(spec).find(s1["k"].upper()) < 0 and yaml.safe_dump(spec).find(s1["k"]) < 0,
          "K/OPc NO aparecen en el spec del Pod (solo en el Secret montado)")
    imgs = {c["image"] for c in spec["containers"] + spec["initContainers"]}
    check(imgs == {"docker.io/gradiant/open5gs-dbctl:0.10.3"}, f"imagen dbctl fijada {imgs}")
    env = {e["name"]: e["value"] for e in spec["containers"][0]["env"]}
    check(env["DB_URI"] == f"mongodb://{REL}-mongodb:27017/open5gs", "DB_URI -> Service <release>-mongodb")
    check(spec["securityContext"].get("runAsNonRoot") is True
          and spec["containers"][0]["securityContext"].get("readOnlyRootFilesystem") is True, "Job sin root y FS de solo lectura")

    print("== modo dedicated-ip (solo render; se valida en F4)")
    v = copy.deepcopy(base); v["global"]["exposure"] = {"mode": "dedicated-ip", "address": "192.168.1.60"}
    o, err = render(a.helm, a.chart, v)
    if o is None:
        print(err); sys.exit(1)
    for name in (f"{REL}-amf-ngap", f"{REL}-upf-gtpu"):
        s = o[("Service", name)]
        check(s["spec"]["type"] == "LoadBalancer" and s["spec"].get("loadBalancerIP") == "192.168.1.60"
              and s["spec"]["externalTrafficPolicy"] == "Local"
              and s["metadata"]["annotations"].get("metallb.io/allow-shared-ip") == "tb-test",
              f"{name}: LoadBalancer IP compartida + externalTrafficPolicy Local")
    gtpu = [p for p in o[("Deployment", f"{REL}-upf")]["spec"]["template"]["spec"]["containers"][0]["ports"]
            if p["name"] == "gtpu"][0]
    check("hostPort" not in gtpu, "dedicated-ip -> sin hostPort en el UPF")
    check(nf_config(o, "upf")["gtpu"]["server"][0].get("advertise") == "192.168.1.60", "dedicated-ip -> advertise = IP MetalLB")

    print("== values inválidos (deben rechazarse)")
    bad = [
        ("address vacía", lambda v: v["global"]["exposure"].__setitem__("address", ""), "exposure.address"),
        ("ueSubnet no es red", lambda v: v["global"].__setitem__("ueSubnet", "10.60.0.5/16"), "no es una dirección de red"),
        ("ueSubnet solapa pods", lambda v: v["global"].__setitem__("ueSubnet", "10.42.0.0/16"), "se solapa"),
        ("mnc numérico", lambda v: v["global"]["plmn"].__setitem__("mnc", 1), "mnc"),
        ("sd inválido", lambda v: v["global"]["slices"][0].__setitem__("sd", "XYZ"), "sd"),
        ("imsi de otro PLMN", lambda v: v["subscribers"][0].__setitem__("imsi", "999700000000001"), "no empieza por mcc+mnc"),
        ("imsi duplicado", lambda v: v["subscribers"][1].__setitem__("imsi", v["subscribers"][0]["imsi"]), "duplicado"),
        ("slice no ofrecido", lambda v: v["subscribers"][0].__setitem__("slice", {"sst": 3}), "no está en global.slices"),
        ("sst!=1 sin SD en subscriber", lambda v: v["subscribers"][1].__setitem__("slice", {"sst": 2}), "sin sd no soportado"),
        ("dnn de subscriber distinto", lambda v: v["subscribers"][0].__setitem__("dnn", "otra"), "distinto de global.dnn"),
        ("modo desconocido", lambda v: v["global"]["exposure"].__setitem__("mode", "nodeport"), "mode"),
        ("clave con typo", lambda v: v["subscribers"][0].__setitem__("opC", "x"), "opC"),
    ]
    for name, mut, expect in bad:
        v = copy.deepcopy(base); mut(v)
        o, err = render(a.helm, a.chart, v)
        check(o is None and expect in err, f"{name}: rechazado ({err.splitlines()[0][:150] if err else 'NO rechazado'})")

    print(f"\n{'TODO OK' if fails == 0 else f'{fails} comprobación(es) fallida(s)'}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
