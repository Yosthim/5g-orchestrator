# Spike de NetworkPolicies y gate F4a — evidencia de A4-6

> Entregable de F4a (spec-fase-4 rev. 5, §2.7 y §4; resumido en la rev. 6, §2). Corridas del 29/11/2026 en el slice PUCP (OpenStack, VM única 8 vCPU / 15 GiB, 10.20.11.9). Evidencia completa en `evidencia/spike-a-20261129-222324/`, `evidencia/spike-b-20261129-223019/` y `evidencia/gate-f4a-20261129-225740/` (copias fuera de la VM, cuyo disco es perecible).
>
> **Resultado:** S-A **33/33**, S-B (V3) **10/10**, gate F4a **39/39**, las tres corridas válidas (latido máximo 1003–1005 ms, umbral 3000 ms). **A4-6 cumplido** (S-A y S-C en verde). Forma del Service del chart confirmada: **V3**.

## 1. Entorno (preflight)

| Componente | Valor |
|---|---|
| Nodo | `ubuntu`, Ready, K3s v1.31.7+k3s1, Ubuntu 24.04, kernel 6.8.0-38, containerd 2.0.4 |
| CNI | Calico v3.28.2 por manifiesto; dataplane iptables (`bpfEnabled` ausente; confirma S-2) |
| IPPools | `default-ipv4-ippool` 10.42.0.0/16 (NAT, IPIP Always, `all()`) · `ran-emu` 10.99.0.0/24 (sin NAT, IPIP Always copiado, `!all()`) |
| kube-proxy | Embebido en K3s, modo iptables |
| MetalLB | v0.14.9, L2, `testbeds-pool` 172.30.11.10–172.30.11.29, `autoAssign: false` |
| CoreDNS | `targetPort` 53 (NP-3 con el puerto 53 es correcto) |
| SCTP | Módulo cargado |
| Imágenes | Precargadas: open5gs 2.7.5, open5gs-dbctl 0.10.3, mongo 6.0, busybox 1.36.1 (local-path), ueransim 3.2.6, python 3.12-alpine |

**Decisión de topología de red (29/11/2026).** La RAN emulada corre dentro de la misma VM, en el IPPool `ran-emu` (fuera de `POD_CIDR`). El pool de MetalLB no necesita pertenecer a la subred de la VM: kube-proxy intercepta el tráfico hacia esas IPs en el propio nodo. Por eso se eligió 172.30.11.0/27, sin coordinación con el administrador del slice. Consecuencia: no se ejercita el anuncio ARP de MetalLB (R-9) y E2E-7 (gNB externo) queda fuera del alcance (§6).

<a id="s-a"></a>

## 2. S-A — `spike_netpol_calico`: enforcement del CNI por IP de pod

Pods: `amf` y `upf` (servidores de sonda) y `peer` en `spike-a`; `intruso` en `spike-b`; `gnb-ok` (10.99.0.10) y `gnb-otro` (10.99.0.11) en `spike-ran` (IPPool `ran-emu`). Las sondas `BLOCKED` se repiten 3 veces y se cuentan solo si las 3 terminan en `TimeoutError`.

| Paso | Políticas | Comprobaciones | Resultado |
|---|---|---|---|
| A0 | ninguna | 5 flujos SCTP/UDP/TCP abiertos; el AMF ve el origen 10.99.0.10 | 5/5 ✔ |
| A1 | NP-1 | Los mismos 5 flujos, bloqueados (incluido SCTP) | 5/5 ✔ |
| A2 | +NP-2 | Intra-namespace abierto (TCP, SCTP, UDP); DNS falla; externos bloqueados | 6/6 ✔ |
| A3 | +NP-3 | DNS resuelve (10.43.0.1) | 1/1 ✔ |
| A4 | +NP-4 (10.99.0.10/32) | gnb-ok abierto en 38412/SCTP y 2152/UDP; cerrado en 38413/SCTP y 7777/TCP; gnb-otro e intruso cerrados; bajada UPF→gNB cerrada sin NP-5 | 9/9 ✔ |
| A5 | NP-4 a /24 y de vuelta a /32 | gnb-otro abierto con /24 y cerrado de nuevo con /32 (asociación nueva) | 2/2 ✔ |
| A6 | +NP-5 | Bajada UPF→gNB abierta; UPF→Internet abierto; UPF→pod de otro namespace cerrado; `peer` sin salida | 5/5 ✔ |
| A6 obs. | — | `upf → 10.20.11.9:6443` (API server del nodo) | **OPEN** (ver §5) |

**Conclusión:** Calico aplica NP-1…NP-5 a SCTP, UDP y TCP, filtra por `ipBlock` /32 y por puerto/protocolo, reprograma la política para flujos nuevos y NP-5 queda acotada al UPF. Quedan descartados R-1a, R-1b y R-1c.

<a id="s-b"></a>

## 3. S-B — `spike_ran_source_ip`: MetalLB + kube-proxy + forma del Service

Con NP-1…NP-5 activas en `spike-a` (NP-4 = 10.99.0.10/32) y la IP 172.30.11.10.

| Variante | Comprobación | Resultado |
|---|---|---|
| **V3** (dos Services, selector idéntico, `Local`) | Ambos Services con 172.30.11.10 (eventos `IPAllocated` y `announcing … layer2`, sin `AllocationFailed`) | ✔ |
| | EndpointSlices: `ngap` solo con la IP del AMF, `gtpu` solo con la del UPF | ✔ |
| | gnb-ok → LB 38412/SCTP y 2152/UDP: 5/5 y 5/5 OPEN | ✔ |
| | Orígenes vistos por el servidor: solo 10.99.0.10 (AMF ×5, UPF ×5) | ✔ sin SNAT |
| | gnb-otro e intruso → LB (SCTP y UDP): bloqueados 3/3 | ✔ |
| | kube-proxy: cadena `KUBE-EXT` → `KUBE-SVL` (solo el endpoint local, sin `KUBE-MARK-MASQ`) para orígenes que no son de `POD_CIDR` | ✔ |
| **V4** (control, `Cluster`) | Ambos Services con la IP; gnb-ok OPEN 5/5 | registro |
| | Orígenes vistos por AMF y UPF: **10.20.11.9** (IP del nodo); conntrack: tupla de respuesta con `dst=10.20.11.9` | SNAT confirmado |
| | NP-4 (10.99.0.10/32) **dejó pasar** el tráfico enmascarado | ver nota |

**Variante elegida: V3**, como se había decidido con `h1.sh` el 16/11; ahora validada también con tráfico. V2 no se probó (no hizo falta).

**Nota sobre V4 y el plan B.** Con `Cluster`, el core pierde la IP real del gNB y NP-4 no la filtra: el tráfico enmascarado llega con origen en el nodo y Calico lo admite. Esto se explica porque Calico evalúa la política antes del enmascarado o porque trata como confiable el tráfico originado en el nodo (T-NS-07); el spike no distingue entre ambas. En cualquier caso, **`externalTrafficPolicy: Local` es obligatorio** y el plan B V4 de R-3 queda descartado.

Excerpt de iptables (V3, `KUBE-SERVICES` → `KUBE-EXT`):

```
-A KUBE-SERVICES -d 172.30.11.10/32 -p sctp ... "spike-a/v3-ngap:ngap loadbalancer IP" ... --dport 38412 -j KUBE-EXT-DTAP5EMII65K6LZU
-A KUBE-EXT-DTAP5EMII65K6LZU -s 10.42.0.0/16 ... "pod traffic for spike-a/v3-ngap:ngap external destinations" -j KUBE-SVC-DTAP5EMII65K6LZU
-A KUBE-SVL-DTAP5EMII65K6LZU ... "spike-a/v3-ngap:ngap -> 10.42.243.200:38412" -j KUBE-SEP-NCYV7B6P4OEPK6S3
```

<a id="gate-f4a"></a>

## 4. Gate F4a (S-C) — testbed real en `dedicated-ip`, secuencia del motor

`gate-f4a.sh` reproduce a mano `deploy_testbed` de F4b: namespace (`managed-by=5g-orchestrator`) → ResourceQuota + LimitRange (`small`) → NP-1…NP-5 → `helm install` del chart 1.1.0 con `valores-dedicated.yaml`. Testbed 1 en 172.30.11.10 (NP-4 = 10.99.0.10/32); testbed 2 en 172.30.11.11 (NP-4 = 10.99.0.20/32, mismo `ueSubnet`).

| # | Verificación | Resultado |
|---|---|---|
| G-1 | Instalación bajo quota + NP-1…NP-5 | ✔ `helm --wait` en 27 s; 12 pods CNF Ready; Jobs `subscribers` y `core-ready` completados; sin `exceeded quota`; PFCP asociado |
| G-2 | Quota (medición) | Pico durante los hooks: requests.cpu 500m, **limits.cpu 2000m = hard (margen 0)**, limits.memory 3456Mi (margen 640Mi), pods 13/15. En reposo: 1800m / 3Gi / 12 pods |
| G-3 | Exposición | ✔ `core-amf-ngap` y `core-upf-gtpu` con 172.30.11.10; sin Service NodePort; UPF sin `hostPort` |
| G-4 | Origen NGAP | ✔ el AMF registró al gNB como 10.99.0.10 (`gNB-N2 accepted[10.99.0.10]`) |
| G-5 | C5 sobre `dedicated-ip` | ✔ 2 UEs: registro 5G-AKA, sesión PDU (10.45.0.2 y .3, a 5 s del `apply`), ping al gateway, a un pod del clúster y a Internet con 0 % de pérdida |
| G-6 | Origen GTP-U | ✔ captura en la interfaz del pod UPF: `10.99.0.10.2152 > 10.42.243.209.2152` (5/5); conntrack: respuesta hacia 10.99.0.10 |
| G-7 | Rechazo por CIDR | ✔ gNB 10.99.0.11 contra 172.30.11.10: sin NG Setup; el AMF no registra nada de .11 |
| G-8 | Cambio de CIDR (medición) | Ver §4.1 |
| G-9 | Segundo testbed y aislamiento | ✔ tb2 instalado (27 s) y en verde con UERANSIM; tb1 de nuevo en verde con ambos activos; ping simultáneo desde ambos UEs con 0 % de pérdida. gNB 10.99.0.10 contra 172.30.11.11: SCTP bloqueado 3/3, GTP-U sin llegada. Sondas: ver §4.2 |
| G-10 | Limpieza | ✔ sin namespaces `tb-f4a-*`, sin PV, IPs libres |
| G-11 | Inactividad > 3 min (R-7) | No ejecutada (opcional, `G11=1`) |

### 4.1 G-8 — cambio de `allowed_ran_cidr` (R-6)

- La asociación SCTP previa de 10.99.0.10 **siguió `ESTABLISHED` en conntrack** tras cambiar NP-4 a 10.99.0.11/32: los flujos establecidos sobreviven a un endurecimiento de la política. Confirma R-6 y respalda la decisión de que `allowed_ran_cidr` sea inmutable tras crear el testbed.
- El gNB .11 (rechazado en G-7) **fue aceptado por el AMF a las 22:59:43**, antes de recrearlo: sus reintentos de INIT SCTP (los hace el kernel) pasaron en cuanto la política lo permitió.
- Tras recrear ambos gNB y borrar conntrack: el .10 quedó rechazado (correcto); el .11 recreado **no** se reasoció en 60 s. Causa probable, no verificada: el AMF aún conservaba la asociación anterior con el mismo ID de gNB. Es comportamiento del emulador/AMF, no de la política.

<a id="g-9"></a>

### 4.2 G-9 — sondas de aislamiento entre testbeds (anticipo de A6-2; H-6(b))

Dos orígenes: **sonda libre** (namespace sin políticas; ejercita solo el ingreso de tb2) y **sonda como-UPF** (en tb1 con la etiqueta del UPF, por lo que recibe la salida de NP-5: es la ruta de T-NS-03).

| Origen | Destino en tb2 | Resultado |
|---|---|---|
| libre | NRF 7777/TCP (SBI), por IP de pod | bloqueado 3/3 |
| libre | AMF 38412/SCTP, por IP de pod | bloqueado 3/3 |
| libre | 172.30.11.11:38412/SCTP (IP externa) | bloqueado 3/3 |
| libre | UPF 8805/UDP (PFCP) y 2152/UDP, por IP de pod | sin llegada (tcpdump) |
| libre | 172.30.11.11:2152/UDP | sin llegada |
| como-UPF | NRF 7777/TCP | bloqueado 3/3 |
| como-UPF | 172.30.11.11:38412/SCTP | bloqueado 3/3 |
| como-UPF | 172.30.11.11:2152/UDP y UPF 8805/UDP | sin llegada |

**Limitación del método UDP:** «sin llegada» se mide con tcpdump en la interfaz del pod destino (lo descartado por política no aparece). El método funcionó en G-6, pero en G-9 no hubo un control positivo en la misma corrida. Las sondas SCTP/TCP sí son concluyentes. Reforzar en E2E-2 con un control (gNB de tb2 → 172.30.11.11:2152 debe llegar).

**Cobertura:** el puerto 27017 (MongoDB) no se sondeó (H-6(a) sigue abierto). Para la sonda como-UPF, la salida hacia otro namespace ya la corta NP-5 en origen (tras el DNAT, el destino es una IP de `POD_CIDR`), así que el ingreso de tb2 lo prueba la sonda libre: son dos barreras independientes, cada una con evidencia.

## 5. Observaciones con impacto fuera del gate

| # | Observación | Evidencia | Impacto |
|---|---|---|---|
| O-1 | NP-5 permite que el UPF (y por tanto los UEs por N6) alcance el API server del nodo (10.20.11.9:6443) | S-A A6 | Confirma H-5 / R-10. **Q-7 decidida:** NP-5 excluye `NODE_IP/32` (se verifica con G-12) |
| O-2 | Con NP activas, el UE alcanza por N6 un pod de su propio namespace (ping al NRF 0 %) | G-5 | Confirma H-4 para ICMP; queda por probar MongoDB 27017 (V-1) |
| O-3 | Con `Cluster`, NP-4 admite tráfico enmascarado con origen en el nodo | S-B V4 | Evidencia de T-NS-07; refuerza que `Local` es obligatorio |
| O-4 | `ueSubnet` repetido entre testbeds simultáneos es inocuo | G-9 (UEs 10.45.0.4 y 10.45.0.2) | Cierra R9 de `f1a-cierre.md` |
| O-5 | Margen cero de `limits.cpu` en `small` durante los hooks | G-2 | R-5: no bloqueó; riesgo para la recreación del UPF (L10, F5) con RollingUpdate |
| O-6 | Los flujos SCTP establecidos sobreviven al cambio de NP-4 | G-8 | R-6 confirmado |

## 6. Qué no cubre esta evidencia

- **Anuncio L2/ARP de MetalLB y gNB externo (E2E-7):** el tráfico nunca sale del nodo. En el slice (OpenStack) requeriría IPs de la subred de la VM declaradas como *allowed address pairs*. Fuera del alcance (R-9); se declara como limitación.
- **Multi-nodo (R-8, C9):** topología objetivo de nodo único.
- **G-11 (R-7):** no ejecutada.
- **Control positivo de las sondas UDP de G-9** (§4.2): añadido a `gate-f4a.sh` para la próxima corrida.

## 7. Estado y siguiente paso

**F4a cerrada:** S-A y S-B documentados, gate F4a en verde. El chart 1.1.0 ya está empaquetado en el repositorio con `contract: "1.1"` (F3). Las regresiones de `hostport` se validaron solo a nivel de render, como acordó el plan de pruebas.

**Antes de F4b:**

| # | Pendiente | Propuesta |
|---|---|---|
| Q-7 | ¿NP-5 excluye la IP del nodo? (O-1) | **Decidido (29/11):** `NODE_IP/32` en el `except` de NP-5; la LAN no se excluye (aquí la RAN es `ran-emu`, así que no corta la bajada GTP-U). Se valida con G-12 de `gate-f4a.sh` (`upf → NODE_IP:6443` = BLOCKED) antes del DoD de F4b |
| Q-5 | Precisiones del doc maestro §4.2.1 paso 3 y §4.4 (selector idéntico, IP solo por anotación) | **Decidido (29/11):** aplicar; V3 queda validada con tráfico |
| Q-3 | Contrato v1.1 | De hecho ya adoptado (chart 1.1.0 con `contract: "1.1"`); registrar en el contrato la etiqueta del UPF (NP-5) y la forma de exposición V3 |
| Q-8 | ¿G-9 proporcionado? | Ejecutado; sirvió (O-4 y §4.2) |
| Q-9 | `autoAssign: false` | Aplicado en el playbook |
| R-5 | Margen de `small` | Mantener por ahora; reevaluar en la prueba de recreación del UPF (F5) |

**Golden de F4b:** `tests/chart/gate/np.yaml` (NP-1…NP-5, `policyTypes` explícitos, NP-5 con `NODE_IP/32` por Q-7) y `tests/chart/gate/quota-small.yaml` son los objetos que `isolation.py` debe generar (`test_netpols_np1_to_np5`, `test_quota_object_from_flavor`, `test_limitrange_defaults`). Configuración del motor para este entorno: `EXPOSURE_MODE=dedicated-ip`, `EXTERNAL_IP_POOL=172.30.11.10-172.30.11.29`, `RAN_DEFAULT_CIDR=10.99.0.0/24`, `POD_CIDR=10.42.0.0/16`, `SERVICE_CIDR=10.43.0.0/16`.
