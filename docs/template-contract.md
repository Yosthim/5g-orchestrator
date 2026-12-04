# Contrato de plantilla (interfaz chart ↔ motor) — v1.1

> Especificación de los *values* que el motor de orquestación inyecta en cada despliegue y de lo
> que una plantilla (Helm chart) se compromete a cumplir a cambio. Plantilla de referencia que lo
> implementa: **`open5gs-core-full` 1.1.0** (Open5GS 2.7.5). La 1.0.0 solo es válida en modo
> `hostport` (su modo `dedicated-ip` no despliega, ver §9). Fuente de verdad del diseño:
> doc maestro §4.2 / §4.2.1; este documento lo concreta.
>
> **v1.1 (16/11/2026):** los values no cambian respecto a v1.0. Se hacen explícitas tres
> obligaciones de la plantilla que el motor da por hechas desde F4 (P10–P12) y una del motor (M7),
> y se documenta la forma verificada de la exposición `dedicated-ip`.

## 1. Propósito y alcance

El motor es **agnóstico a la plantilla**: no conoce los ficheros de configuración de Open5GS ni
la estructura interna del chart. Solo produce un conjunto fijo de values (este contrato) a partir
de la solicitud `POST /testbeds` y ejecuta `helm upgrade --install`. Toda traducción de esos values
a la configuración de las NFs vive **dentro** del chart (en `open5gs-core-full`, la librería
`charts/o5gs-contract`).

Consecuencias:
- Registrar una plantilla nueva (F3) no requiere cambios de código en el motor, siempre que la
  plantilla cumpla este contrato.
- Si una plantilla necesita un dato que el contrato no tiene, se versiona el contrato (§8); no se
  añaden traducciones por plantilla en `ValuesBuilder`.

## 2. Values del contrato

```yaml
global:                       # Helm propaga "global" a todos los subcharts (todas las NFs)
  plmn:
    mcc: "716"                # string, 3 dígitos
    mnc: "01"                 # string, 2-3 dígitos ("01" ≠ "1")
  tac: 1                      # entero 1..16777215 (24 bits)
  slices:                     # 1..8 S-NSSAI soportados por el core
    - {sst: 1, sd: "000001"}  # sst 1..255; sd opcional, 6 hex
  dnn: "internet"             # APN/DNN del pool de UEs
  ueSubnet: "10.45.0.0/16"    # pool IPv4 de UEs; gateway = primera IP (10.45.0.1)
  exposure:
    mode: "hostport"          # "hostport" (MVP) | "dedicated-ip" (MetalLB, F4)
    address: "192.168.1.60"   # IP externa del testbed (OBLIGATORIA)
    ngapNodePort: 30412       # solo hostport: nodePort SCTP del NGAP (30000..32767)
                              #   en dedicated-ip el motor no la envía (si llega, se ignora)
subscribers:                  # en la RAÍZ (no en global): 0..N suscriptores
  - imsi: "716010000000001"   # 15 dígitos, prefijo = mcc+mnc
    k:    "465B5CE8B199B49FAA5F0A2EE238A6BC"   # 32 hex
    opc:  "E8ED289DEBA952E4283B54E88E6183CA"   # 32 hex
    slice: {sst: 1, sd: "000001"}   # opcional (extensión del chart); por defecto slices[0]
    dnn: "internet"                 # opcional (extensión del chart); debe = global.dnn
```

### 2.1 Tabla de claves

| Clave | Tipo / formato | Oblig. | Efecto en el core (open5gs-core-full) |
|---|---|---|---|
| `global.plmn.mcc` / `mnc` | string `^[0-9]{3}$` / `^[0-9]{2,3}$` | sí | PLMN de AMF (`guami`, `tai`, `plmn_support`), NRF (`serving`), NSSF; prefijo exigido a cada IMSI |
| `global.tac` | entero 1..16777215 | sí | `tai.tac` del AMF; el gNB debe anunciar el mismo TAC |
| `global.slices[]` | 1..8 × `{sst, sd?}` | sí | `plmn_support.s_nssai` del AMF y un `nsi` por slice en el NSSF |
| `global.dnn` | string tipo hostname (1..63) | sí | `session.dnn` de SMF y UPF; DNN que el UE debe pedir |
| `global.ueSubnet` | CIDR IPv4 **de red** (bits de host = 0) | sí | `session.subnet` de SMF/UPF; IP de `ogstun` = gateway; regla MASQUERADE del UPF |
| `global.exposure.mode` | `hostport` \| `dedicated-ip` | sí | Forma de la exposición NGAP/GTP-U: NodePort + hostPort (`hostport`), o dos Services LoadBalancer de MetalLB con IP compartida (`dedicated-ip`, §4 P11) |
| `global.exposure.address` | IPv4 | sí | **`gtpu.advertise` del UPF** (F-TEID anunciado al gNB) en ambos modos; `hostIP` del GTP-U en hostport; IP que se pide a MetalLB por anotación (`metallb.io/loadBalancerIPs`) en dedicated-ip |
| `global.exposure.ngapNodePort` | entero 30000..32767 | en hostport | `nodePort` del Service SCTP del AMF. Sin efecto en dedicated-ip |
| `subscribers[].imsi/k/opc` | 15 díg. / 32 hex / 32 hex | sí (por elemento) | Documento de suscriptor en el MongoDB del testbed (Job post-install) |
| `subscribers[].slice` | `{sst, sd?}` | no | S-NSSAI del suscriptor; por defecto `global.slices[0]` |
| `subscribers[].dnn` | string | no | Debe coincidir con `global.dnn` (solo hay un pool) |

### 2.2 Origen de cada value en el motor (`ValuesBuilder`, F1b)

| Value | Origen |
|---|---|
| `global.plmn`, `tac`, `slices`, `dnn` | `network_config.{mcc, mnc, tac, slices, dnn}` de la solicitud |
| `global.ueSubnet` | `network_config.ue_subnet` |
| `global.exposure.mode` | `Settings.EXPOSURE_MODE` (MVP: `hostport`; F4: `dedicated-ip`) |
| `global.exposure.address` | hostport: `Settings.NODE_IP`; dedicated-ip: IP asignada por `IPAllocator` |
| `global.exposure.ngapNodePort` | hostport: `Settings.NGAP_NODEPORT` (30412 en el MVP, un testbed por nodo). dedicated-ip: **no se envía** |
| `subscribers[]` | `network_config.subscribers`; si un suscriptor llega sin K/OPc, el motor genera el par antes de construir los values (la plantilla siempre recibe `imsi`, `k` y `opc`). K/OPc **no** se persisten en la DB del motor: llegan a `build_values` como argumento en memoria de la tarea de despliegue |
| — | `network_config.allowed_ran_cidr` **no** es un value: lo consume `IsolationManager` (NetworkPolicy, F4) |

## 3. Validación (qué se rechaza y dónde)

La plantilla valida el contrato **antes de crear recursos**. Un error de validación hace fallar
`helm template` / `helm install` con el mensaje indicado → el motor lo registra como `ERROR` con
`state_reason`. Dos niveles:

1. **`values.schema.json`** (tipos, formatos, rangos, campos desconocidos): Helm lo aplica en
   `lint`, `template`, `install` y `upgrade`.
2. **`templates/validate.yaml`** (reglas entre campos que JSON Schema no expresa): `fail()` de
   Helm. Ojo: en `helm lint` se degrada a `[INFO]`; la conformidad se comprueba con
   **`helm lint` + `helm template`** (§7).

Mensajes reales (Helm 3.16.4 sobre `ci/lint-values.yaml` modificado):

| Caso | Nivel | Mensaje |
|---|---|---|
| `exposure.address` vacía | validate | `global.exposure.address es obligatoria: hostport = IP del nodo, dedicated-ip = IP del pool MetalLB (termina en gtpu.advertise del UPF)` |
| `mcc: 716` (número) | schema | `global.plmn.mcc: Invalid type. Expected: string, given: integer` |
| IMSI con otro PLMN | validate | `subscribers[0].imsi 716010000000001 no empieza por mcc+mnc (99970)` |
| IMSI repetido | validate | `subscribers[1].imsi 999700000000001 está duplicado` |
| `ueSubnet` solapa la red de pods | validate | `global.ueSubnet 10.42.0.0/16 se solapa con la red reservada del clúster 10.42.0.0/16` |
| `ueSubnet: 10.45.0.1/16` | helper CIDR | `CIDR "10.45.0.1/16" no es una dirección de red (bits de host distintos de 0); ¿quisiste 10.45.0.0/16?` |
| slice del suscriptor no ofrecido | validate | `subscribers[0].slice 2/000002 no está en global.slices` |
| slice `sst≠1` sin `sd` para un suscriptor | validate | `subscribers[0]: slice sst=2 sin sd no soportado por open5gs-dbctl 0.10.3 (solo sst=1 sin sd); añade sd` |
| `dnn` del suscriptor ≠ `global.dnn` | validate | `subscribers[0].dnn "ims" distinto de global.dnn "internet": el SMF solo tiene pool para global.dnn` |
| `k` de 4 caracteres | schema | `subscribers.0.k: Does not match pattern '^[0-9A-Fa-f]{32}$'` |
| campo no previsto (`sqn`) | schema | `subscribers.0: Additional property sqn is not allowed` |
| `exposure.mode: nodeport` | schema | `global.exposure.mode must be one of the following: "hostport", "dedicated-ip"` |
| falta `subscribers` | schema | `(root): subscribers is required` |
| `ngapNodePort: 38412` | schema | `global.exposure.ngapNodePort: Must be less than or equal to 32767` |
| `mode: hostport` sin `ngapNodePort` | validate | `global.exposure.ngapNodePort es obligatorio en modo hostport` |

Redes reservadas del clúster (`contractChecks.reservedCidrs`, no forman parte del contrato):
`10.42.0.0/16` (pods) y `10.43.0.0/16` (Services), defaults de K3s. Deben coincidir con
`Settings.POD_CIDR` / `SERVICE_CIDR` del motor; si el clúster usa otras, se ajustan en los values
por defecto de la plantilla (no se inyectan por despliegue).

Reparto de responsabilidades con la API: la API (Pydantic, `422`) ya rechaza MCC/MNC, IMSI, K/OPc,
nombre, nº de suscriptores (≤ 10) y formato de `ue_subnet`. La validación del chart es la **segunda
barrera**: protege a la plantilla de cualquier cliente (incluido `helm install` manual) y cubre las
reglas que dependen de la plantilla (redes reservadas, soporte de slices sin SD).

## 4. Obligaciones de la plantilla (lo que el motor puede dar por hecho)

| # | Garantía | Cómo la cumple `open5gs-core-full` |
|---|---|---|
| P1 | Acepta exactamente las claves de §2 y falla con mensaje claro si son inválidas | schema + `validate.yaml` (§3) |
| P2 | **Connection-info** determinista a partir de los values: NGAP en `address:ngapNodePort/SCTP` (hostport) o `address:38412/SCTP` (dedicated-ip); GTP-U en `address:2152/UDP`; F-TEID anunciado = `address` | Services del AMF/UPF según `exposure.mode`; `gtpu.advertise`; `NOTES.txt` lo imprime |
| P3 | Suscriptores aprovisionados **antes** de que `helm install --wait` termine | Job hook `post-install`/`post-upgrade` (peso 0); idempotente (remove+insert); verifica cada IMSI |
| P4 | `helm install --wait` termina solo con el core **listo para registrar UEs** | Probes por NF + hook `core-ready` (peso 10): exige AMF, AUSF, BSF, NSSF, PCF, SCP, SMF, UDM y UDR registrados en el NRF |
| P5 | Todos los contenedores (incluidos init y Jobs) declaran `requests` y `limits` | verificado por `tests/verify_robustness.py`; suma ≤ flavor small (§6) |
| P6 | Solo usa imágenes de `images_preload` (sin pulls en el despliegue) | `gradiant/open5gs:2.7.5`, `gradiant/open5gs-dbctl:0.10.3`, `library/mongo:6.0` (+ `rancher/mirrored-library-busybox:1.36.1` del provisionador local-path) |
| P7 | Todos los recursos llevan el nombre del release y viven en el namespace del release; `helm uninstall` + borrado del namespace no deja residuos (el PVC de MongoDB muere con el namespace) | nombres `<release>-<nf>`; sin recursos cluster-scoped |
| P8 | K/OPc no aparecen en specs de Pod, args ni variables de entorno | Secret montado como archivo en el Job. Dentro del clúster solo existen en el namespace del testbed (MongoDB, Secret del Job y registro del release de Helm) y desaparecen al borrarlo |
| P9 | Privilegio mínimo | UPF: solo el initContainer `tun-create` es privilegiado; `open5gs-upfd` uid 999, sin capabilities |
| P10 | **(v1.1)** Los pods que cursan el tráfico N6 de los UEs llevan la etiqueta `app.kubernetes.io/name: upf`. El motor la usa como selector de NP-5 (egress N6); sin ella los UEs tienen sesión PDU pero no salida | Sale del alias `upf` del subchart (el nombre del chart es lo que `common.labels` pone en esa etiqueta) |
| P11 | **(v1.1)** En `dedicated-ip`, NGAP y GTP-U se exponen por `address` en los puertos estándar **preservando la IP de origen del cliente** (requisito de NP-4, que filtra por `allowed_ran_cidr`) | Dos Services LoadBalancer (`<release>-amf-ngap` SCTP/38412 y `<release>-upf-gtpu` UDP/2152) con `externalTrafficPolicy: Local` y `allocateLoadBalancerNodePorts: false`. La IP se pide a MetalLB **solo por anotación** (`metallb.io/loadBalancerIPs`) y se comparte con `metallb.io/allow-shared-ip: <namespace>`. Ambos Services usan un **selector idéntico** (`app.kubernetes.io/instance` + etiqueta común `o5gs-contract/exposed: "true"` en los pods AMF y UPF) y `targetPort` por nombre (`ngap`, `gtpu`), que deja en cada puerto solo al pod que lo declara. Motivo y evidencia en §9 |
| P12 | **(v1.1)** En `dedicated-ip` la plantilla no usa puertos del nodo (ni `hostPort` ni NodePort): varios testbeds conviven en el mismo nodo | `hostPort`/`hostIP` del UPF y el NodePort del NGAP solo se renderizan en `hostport` |

## 5. Obligaciones del motor

| # | Obligación | Motivo |
|---|---|---|
| M1 | Validar la plantilla al registrarla con `helm lint -f <values>` **y** `helm template -f <values>` (values de ejemplo del contrato) | `lint` no ejecuta los `fail()` de `validate.yaml` |
| M2 | Pasar `Settings.KUBECONFIG_PATH` como variable de entorno `KUBECONFIG` a cada invocación de `helm` | Helm no usa el kubeconfig implícito de K3s (`/etc/rancher/k3s/k3s.yaml`) |
| M3 | Instalar con `--wait --timeout ≥ 10m` y tratar como listos los pods `Succeeded` de los Jobs hook | P3/P4 se cumplen dentro de `--wait`; los pods de Jobs no quedan `Ready` |
| M4 | En `hostport`, como máximo **un testbed por nodo** | `ngapNodePort` y `hostPort 2152` son únicos por nodo (índice único sobre `external_ip`) |
| M5 | `exposure.address` = IP alcanzable por la RAN externa | Es lo que el gNB recibe como destino N3 (F-TEID); con la IP del pod el gNB nunca alcanza el UPF |
| M6 | No escribir en el MongoDB del testbed ni leer K/OPc de vuelta | P3/P8: el chart es el único que toca la base de suscriptores |
| M7 | **(v1.1)** En `dedicated-ip`, `exposure.address` es una IP de un IPAddressPool de MetalLB, **única por testbed no terminal** (`IPAllocator`) | Si la IP no pertenece a un pool o ya está en uso por otro testbed, el Service queda sin IP externa y `helm --wait` agota el timeout |

## 6. Recursos (flavor)

Suma por testbed de `open5gs-core-full` (12 pods de larga vida + el Job hook más grande):
**requests 500m CPU / 1088 MiB, limits 2000m / 3456 MiB** ≤ flavor *small* (2 CPU / 4 GiB).

Consumo real medido en reposo (gate F1a, `kubectl top`): ≈ **45m CPU / ~180 MiB** (NFs de control
1–2m / 5–11 MiB; SMF 33 MiB; UPF 20m / 24 MiB; MongoDB 12m / 68 MiB). Decisión (12/10/2026): **no
se reducen los requests del chart** con una sola medición en reposo; el arranque es la fase de mayor
consumo (mongosh, registro de NFs) y bajar requests arriesga *throttling* precisamente ahí. El
dimensionamiento fino de los flavors se hace en F3 (ResourceQuota/LimitRange por flavor) con datos
de más corridas.

## 7. Cómo comprobar que una plantilla cumple el contrato

```bash
# 1. Esquema + plantillas renderizan con values válidos del contrato, en los dos modos
helm lint     <chart> -f <chart>/ci/lint-values.yaml
helm template t <chart> -f <chart>/ci/lint-values.yaml > /dev/null
helm lint     <chart> -f <chart>/ci/lint-values-dedicated.yaml
helm template t <chart> -f <chart>/ci/lint-values-dedicated.yaml > /tmp/dedicated.yaml

# 2. Rechaza values inválidos (debe FALLAR)
helm template t <chart> -f <chart>/ci/lint-values.yaml --set global.exposure.address=""

# 3. dedicated-ip no usa puertos del nodo ni spec.loadBalancerIP (P11, P12): los tres dan 0
grep -c 'hostPort' /tmp/dedicated.yaml; grep -c 'type: NodePort' /tmp/dedicated.yaml; grep -c 'loadBalancerIP:' /tmp/dedicated.yaml

# 4. Traducción contrato -> config Open5GS y exposición (open5gs-core-full)
python3 tests/verify_contract.py      # 43+ comprobaciones sobre el render
python3 tests/verify_robustness.py    # requests/limits, probes, ajuste al flavor

# 5. En clúster (gates)
bash tests/gate-install.sh            # instalación, Jobs, PFCP, suscriptores
sudo -v && bash tests/gate-ueransim.sh  # NG Setup, registro, sesión PDU, ping N3/N6
#   el gate de UERANSIM detecta el modo del release; en dedicated-ip comprueba además la IP
#   externa de los Services y que AMF y UPF ven al gNB con su IP real (sin SNAT)
```

## 8. Versionado

- El contrato se versiona aparte del chart. Una plantilla declara la versión que implementa en
  `Chart.yaml` (`annotations.contract: "1.1"`, presente en el chart 1.1.0; el motor la exige desde F3).
- Cambio **compatible** (clave nueva opcional con default, u obligación nueva que no altera los
  values): versión menor. Cambio **incompatible** (clave nueva obligatoria, renombrar, cambiar
  tipo): versión mayor (2.0); el motor debe rechazar plantillas con una versión mayor distinta de
  la suya.

| Versión | Fecha | Cambio |
|---|---|---|
| 1.0 | 12/10/2026 | Versión inicial (F1a). Plantilla de referencia `open5gs-core-full` 1.0.0, validada en `hostport` |
| 1.1 | 16/11/2026 | Values sin cambios. Nuevas obligaciones P10 (etiqueta del UPF para NP-5), P11 (forma de la exposición `dedicated-ip` con IP de origen preservada), P12 (sin puertos del nodo en `dedicated-ip`) y M7 (IP de MetalLB única por testbed). Plantilla de referencia `open5gs-core-full` 1.1.0 |

## 9. Exposición `dedicated-ip`: restricciones de MetalLB y evidencia (v1.1)

Verificado el 16/11/2026 con MetalLB v0.14.9 en la VM de validación (detalle en
`spec-fase-4.md` §2.1):

- **MetalLB rechaza un Service que pide la IP por dos mecanismos a la vez** (`spec.loadBalancerIP`
  y la anotación `metallb.io/loadBalancerIPs`): `service can not have both metallb.io/loadBalancerIPs
  and svc.Spec.LoadBalancerIP`. La plantilla usa solo la anotación.
- **Con `externalTrafficPolicy: Local`, MetalLB solo comparte una IP entre dos Services si sus
  selectores son idénticos.** Con selectores distintos (uno al AMF y otro al UPF) el segundo Service
  queda sin IP: `can't change sharing key …, address also in use by …`. Por eso los dos Services
  seleccionan la etiqueta común y el reparto lo hace el `targetPort` por nombre.
- `open5gs-core-full` 1.0.0 incumplía ambas cosas: su modo `dedicated-ip` no llegaba a recibir IP.
- Con la 1.1.0: instalación completa en 48 s; EndpointSlices con `ngap` solo hacia el AMF y `gtpu`
  solo hacia el UPF; gate de UERANSIM 17 PASS / 0 FAIL por la IP dedicada (NG Setup, registro,
  sesión PDU, ping N3/N6), con el AMF y el UPF viendo al gNB con su IP real.

Límites de esta evidencia: se obtuvo sin ResourceQuota ni NetworkPolicies y con la RAN emulada con
IP de `POD_CIDR`; la verificación con RAN fuera de `POD_CIDR` y con NP-4 activa es el spike de
entrada de F4. **Multi-nodo no cubierto:** con `Local`, la IP la anuncia un solo nodo y solo entrega
a pods de ese nodo, así que AMF y UPF tendrían que planificarse juntos (afinidad no implementada;
la topología objetivo es de nodo único).
