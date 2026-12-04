# Guía de instalación

Instala el motor de orquestación sobre un clúster K3s **ya preparado** y comprueba que
despliega un testbed. Es el entorno con el que se validó el prototipo.

Guías relacionadas: [uso de la API](uso-api.md) · [administración](guia-admin.md) ·
[problemas frecuentes](troubleshooting.md).

## 1. Qué se instala y dónde

| Pieza | Dónde corre | Notas |
|---|---|---|
| Motor (esta aplicación) | Equipo del operador (validado en Windows 11) o en la propia VM | Proceso único; SQLite local |
| `helm` (CLI) | Mismo equipo que el motor | El motor lo invoca como subproceso |
| Clúster K3s | VM única | Los testbeds, un namespace por testbed |
| RAN emulada (UERANSIM) | Pods de la VM en el IPPool `ran-emu`, o una máquina externa | Solo para validar; el motor no la gestiona |

Cuando el motor corre fuera de la VM, llega al API de Kubernetes por un **túnel SSH** a
`127.0.0.1:6443` con un kubeconfig propio de ese clúster.

## 2. Requisitos del entorno adyacente

La preparación del clúster **queda fuera del alcance** de este repositorio. El entorno de
validación se preparó con playbooks de Ansible, que no se incluyen; la tabla recoge lo que el
motor necesita que ya exista.

| Componente | Versión probada | Configuración que exige el motor |
|---|---|---|
| VM (nodo único) | 8 vCPU / 16 GB nominales (15 GiB visibles; allocatable 15991Mi), Ubuntu 24.04 | 100 GB de disco; módulo SCTP cargado y persistente (`modprobe sctp`, `/etc/modules`) |
| K3s | v1.31.7+k3s1 | `--flannel-backend=none --disable-network-policy --disable servicelb`; StorageClass `local-path` activa |
| Calico | v3.28.2 | CNI del clúster, dataplane iptables; pool de pods `10.42.0.0/16`. El controlador de NetworkPolicy embebido de K3s no garantiza SCTP |
| MetalLB | v0.14.9, modo L2 | `IPAddressPool` con `autoAssign: false` que **contenga** todo `EXTERNAL_IP_POOL`, y su `L2Advertisement`. El motor no lo verifica. Si la RAN es local (en la VM), el pool puede estar fuera de la subred de la VM |
| Helm | v3.16.4 | Binario en el equipo del motor (`HELM_BIN`) |
| kubeconfig | — | Del usuario que ejecuta el motor, con propietario y permisos correctos; permisos de administrador del clúster |
| Imágenes | ver §3 | Precargadas en el nodo |
| `calicoctl` e IPPool `ran-emu` | v3.28.2 | **Solo para validar** con la RAN dentro de la VM: `10.99.0.0/24`, sin NAT, IPIP Always, `nodeSelector: "!all()"` |
| `metrics-server` | el de K3s | **Solo** para `scripts.collect_metrics` |

El modo `hostport` (un único testbed, sin MetalLB) solo requiere K3s, Calico, SCTP y las
imágenes; ver [guia-admin.md §4](guia-admin.md#exposicion-y-redes).

> **El kubeconfig es una credencial de administrador del clúster.** Guárdalo fuera del
> repositorio, con permisos restringidos, y **nunca lo versiones** ni lo pegues en un informe,
> una incidencia o una captura.

<a id="imagenes"></a>

## 3. Imágenes precargadas

El despliegue no debe depender de descargas: el criterio de ≤ 10 min asume imágenes locales.

| Imagen | Para qué | Digest medido en F1a (VM local) | ID de imagen (sha256) |
|---|---|---|---|
| `docker.io/gradiant/open5gs:2.7.5` | NFs del core y Job `core-ready` | no medido | `sha256:0d009c8b19df9005f996e00b46f6cb849ccc68d409d63841c6b0a4369ca9bf41` |
| `docker.io/gradiant/open5gs-dbctl:0.10.3` | Job de suscriptores | `sha256:332031245fceb7714e295c235faf974dcb7ab5538bcbb51600bd219088602197` | `sha256:0eb0917ec2afe26a8b626ea33960e757e893082c680b12bef9818e0325c74f27` |
| `docker.io/library/mongo:6.0` | MongoDB de cada testbed | `sha256:8b6d8f5bbedb25cb73517b65cf99f13aeb75ad5b157a56c479287a840bbad3ac` | `sha256:43d1024ae43f157265eb749e962bd318f015b2f8c0ea4e027b217f82d22da8f5` |
| `docker.io/rancher/mirrored-library-busybox:1.36.1` | Helper del provisionador `local-path` | no medido | `sha256:2d61ae04c2b80e5421b176b2bb550daab8c4e78e007ea65c9695f55102a3495e` |
| `docker.io/gradiant/ueransim:3.2.6` | RAN emulada (validación) | no medido | `sha256:330ae0fb65784634fc2df1f72aae834fcaa49329add3bd35e0b5cf1a2476073e` |
| `docker.io/library/python:3.12-alpine` | Sondas y latido de las pruebas E2E | no medido | `sha256:4076016aea5420e5c87eb52280edfc527ace1ce31dc1c9288b1cc4ef9a0e8905` |

Los IDs son los del entorno de validación (slice, 04/12/2026). Sus imágenes se precargaron por
importación y no tienen *repoDigest* (`crictl` muestra `<none>` en `DIGEST`). El ID identifica el
contenido exacto de la imagen precargada; los *repoDigest* de F1a (`dbctl`, `mongo`) son de
imágenes descargadas y **no se comparan** con estos IDs.

El chart referencia las imágenes **por tag**, y un tag como `mongo:6.0` se mueve. Para verificar
en la VM qué imágenes tiene el nodo:

```bash
sudo crictl images --no-trunc
```

## 4. Instalación del motor

Los comandos se ejecutan desde la raíz del repositorio (las rutas de `CHARTS_DIR` y de la
SQLite son relativas).

### 4.1 Dependencias

Requiere Python ≥ 3.11 y [`uv`](https://docs.astral.sh/uv/).

```bash
git clone <url-del-repositorio> 5g-orchestrator
cd 5g-orchestrator
uv sync
```

<a id="acceso-al-cluster"></a>

### 4.2 Acceso al clúster

Si el motor corre fuera de la VM, copia el kubeconfig a una ruta **fuera del repositorio** y
abre el túnel (déjalo abierto mientras el motor esté en marcha):

```bash
ssh <usuario>@<vm> 'sudo cat /etc/rancher/k3s/k3s.yaml' > ~/.kube/k3s-slice.yaml
chmod 600 ~/.kube/k3s-slice.yaml
ssh -N -L 6443:127.0.0.1:6443 <usuario>@<vm>
```

El kubeconfig de K3s ya apunta a `https://127.0.0.1:6443`. Compruébalo desde el equipo del
motor (con `helm` hace falta pasar el archivo explícitamente):

```bash
helm list -A --kubeconfig ~/.kube/k3s-slice.yaml
```

#### Variante PowerShell 5.1 (Windows)

La redirección `>` de PowerShell 5.1 escribe UTF-16, `scp` no puede leer directamente
`/etc/rancher/k3s/k3s.yaml` (es de `root`, modo 600) y `chmod` no existe. Haz una copia
temporal en la VM, tráela y bórrala.

En la VM:

```bash
sudo install -m 600 -o $USER /etc/rancher/k3s/k3s.yaml ~/k3s-slice.yaml
```

En la laptop (PowerShell):

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.kube" | Out-Null
scp <usuario>@<vm>:k3s-slice.yaml $env:USERPROFILE\.kube\k3s-slice.yaml
```

En la VM:

```bash
rm ~/k3s-slice.yaml
```

En la laptop, deja el archivo accesible solo para tu usuario, abre el túnel y compruébalo
(en otra ventana):

```powershell
icacls "$env:USERPROFILE\.kube\k3s-slice.yaml" /inheritance:r /grant:r "${env:USERNAME}:F"
ssh -N -L 6443:127.0.0.1:6443 <usuario>@<vm>
helm list -A --kubeconfig "$env:USERPROFILE\.kube\k3s-slice.yaml"
```

Ese archivo es una **credencial de administrador del clúster**: no lo copies al repositorio ni
lo compartas.

### 4.3 Configuración (`.env`)

```bash
cp .env.example .env
```

El `.env` no se versiona. Variables, por bloques:

| Variable | Bloque | Significado |
|---|---|---|
| `DATABASE_URL` | F1 | SQLite del motor (`sqlite:///./orchestrator.db`) |
| `KUBECONFIG_PATH` | F1 | Ruta del kubeconfig copiado en [4.2](#acceso-al-cluster) (en el ejemplo, `~/.kube/k3s-slice.yaml`), que usan `helm` y el cliente de Kubernetes. Escríbela completa (p. ej. `/home/<usuario>/.kube/k3s-slice.yaml` o `C:/Users/<usuario>/.kube/k3s-slice.yaml`): `helm` no expande `~`. Con el motor en la propia VM, la ruta del kubeconfig del usuario que lo ejecuta |
| `JWT_SECRET` | F1 | **Obligatoria.** Secreto de firma de los tokens. Genera uno: `uv run python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `JWT_EXPIRES_SECONDS` | F1 | Vida del token (3600) |
| `NODE_IP` | F1 | **Obligatoria.** IP del nodo K3s. En `hostport` es la IP de exposición; en `dedicated-ip` es la IP que NP-5 excluye |
| `NGAP_NODEPORT` | F1 | NodePort SCTP del NGAP en `hostport` (30412) |
| `CHARTS_DIR` | F1 | Carpeta de los charts y de los values de ejemplo (`./charts`) |
| `HELM_BIN` | F1 | Ruta de `helm` (en Windows, la ruta completa a `helm.exe`) |
| `HELM_TIMEOUT` | F1 | Segundos de `helm --wait` (600) |
| `EXPOSURE_MODE` | F1/F4 | `hostport` o `dedicated-ip` |
| `HELM_RELEASE` | F1 | Nombre del release en cada namespace; dejar `core` |
| `POD_CIDR`, `SERVICE_CIDR` | F1 | Redes del clúster; deben coincidir con `contractChecks.reservedCidrs` del chart |
| `SEED_EMAIL`, `SEED_PASSWORD` | F1 | Estudiante que crea el seed |
| `MAX_TESTBEDS_PER_USER` | F2 | Testbeds no terminados por usuario (2) |
| `SEED_ADMIN_EMAIL`, `SEED_ADMIN_PASSWORD` | F2 | Administrador que crea el seed (debe ser otro email) |
| `MAX_CHART_BYTES` | F3 | Opcional; tamaño máximo de un chart subido (5 MiB). No figura en `.env.example` |
| `EXTERNAL_IP_POOL` | F4 | Rango `inicio-fin` de IPs externas; obligatorio en `dedicated-ip`; contenido en el pool de MetalLB |
| `RAN_DEFAULT_CIDR` | F4 | Origen RAN permitido si el testbed no indica `allowed_ran_cidr` |
| `SYSTEM_RESERVE_CPU`, `SYSTEM_RESERVE_MEM` | F5 | Reserva restada a la capacidad del clúster (2, 3Gi) |
| `MAX_CONCURRENT_DEPLOYS` | F5 | `helm install` simultáneos (3) |
| `WORKERS` | F5 | Debe valer 1 |
| `E2E_*` | F6 | Solo pruebas y scripts; el motor las ignora |

Valores del entorno de validación (modo `dedicated-ip`). Son **un ejemplo**: reemplaza IPs,
rangos y rutas por los de tu clúster.

```ini
EXPOSURE_MODE=dedicated-ip
EXTERNAL_IP_POOL=172.30.11.10-172.30.11.29
RAN_DEFAULT_CIDR=10.99.0.0/24
NODE_IP=10.20.11.9
POD_CIDR=10.42.0.0/16
SERVICE_CIDR=10.43.0.0/16
```

Con esa VM y la reserva por defecto caben tres testbeds `small` simultáneos.

### 4.4 Base de datos y datos iniciales

```bash
uv run alembic upgrade head
uv run python -m scripts.seed
```

El seed crea (o ajusta) los dos usuarios, los flavors `small` y `medium` y la plantilla
`open5gs-core-full` 1.1.0, que valida con `helm lint` y `helm template` (no necesita el
clúster). Es idempotente e informa por objeto si lo creó, actualizó, reactivó o dejó sin
cambios. Con `--with-test-flavors` añade además el flavor `tiny` (solo para la prueba de quota).

### 4.5 Arranque

```bash
uv run uvicorn app.main:app --workers 1
```

Siempre **un solo proceso**. Al arrancar, el Reconciler exige que el API de Kubernetes
responda: con el túnel caído el motor no arranca
([troubleshooting](troubleshooting.md#reconcile-aborted)).

La API queda en `http://127.0.0.1:8000` (documentación interactiva en `/docs`).

## 5. Comprobación

```bash
curl http://127.0.0.1:8000/healthz      # {"status":"ok","db":true,"k8s":true}
```

Prueba de humo (login → creación → `ACTIVE` → `connection-info` → borrado). Completa antes el
bloque `E2E_*` del `.env`; `E2E_DB_PATH` debe apuntar al mismo archivo que `DATABASE_URL`, y
`E2E_TEMPLATE_ID` es `1` en una base nueva:

```bash
uv run python -m scripts.smoke_e2e
```

Debe terminar en `HUMO EN VERDE`. Para conectar una RAN emulada y registrar un UE, sigue la
[sección 6](#ran-emulada). Las pruebas E2E completas están en
[validacion-e2e.md](validacion-e2e.md).

<a id="ran-emulada"></a>

## 6. RAN emulada (UERANSIM)

La RAN no la gestiona el motor. Hay dos formas de conectarla, y cada una usa archivos distintos:

| Camino | Estado | Configuración |
|---|---|---|
| [6.1 Dentro de la VM](#ran-en-la-vm), como pods | topología validada | manifiestos que genera `tests/chart/gate/gen_ueransim.py` |
| [6.2 Máquina externa](#ran-externa) | **no validada ([L13](design/arquitectura_motor_orquestacion.md))** | [ueransim/gnb.example.yaml](ueransim/gnb.example.yaml) y [ueransim/ue.example.yaml](ueransim/ue.example.yaml), editados a mano |

`gen_ueransim.py` solo emite manifiestos de Kubernetes: no tiene opción para generar los
archivos nativos `gnb.yaml`/`ue.yaml`.

<a id="ran-en-la-vm"></a>

### 6.1 RAN dentro de la VM (topología validada)

En los bloques, **[motor]** es una shell bash (Git Bash en Windows) en el equipo del motor,
situada en la raíz del repositorio, y **[VM]** es una shell en la VM. En el equipo del motor no
hace falta `kubectl`.

> **Este procedimiento escribe claves K/OPc reales en disco.** Las contienen el `202` guardado
> en `../ran-lab/testbed.json`, `pedido.json` si enviaste tus propias claves, el `values.yaml`
> del paso 2 (si lo guardas) y el manifiesto `ueransim.yaml`, también su copia en la VM. Son
> archivos **temporales**: bórralos al terminar ([paso 6](#ran-limpieza)). No los lleves al
> repositorio ni los incluyas en la evidencia sin redactar antes las claves; lo mismo vale para
> la salida de `kubectl get configmap` en `ran-lab`.

#### Requisitos

| Requisito | Detalle |
|---|---|
| Motor en `EXPOSURE_MODE=dedicated-ip` | El procedimiento arma la configuración para ese modo |
| IPPool `ran-emu` | `10.99.0.0/24`, fuera de la red de pods, sin NAT (§2) |
| Imagen `gradiant/ueransim:3.2.6` | Precargada en el nodo (§3) |
| `/dev/net/tun` en el nodo | Los UEs lo montan para crear `uesimtun0` |
| Namespace de la RAN | Aquí `ran-lab`. Lo crea el propio manifiesto, anotado con el IPPool: **no lo crees a mano**. Bórralo antes de ejecutar las pruebas E2E |
| IP del gNB | Una IP libre de `ran-emu`, dentro del `allowed_ran_cidr` del testbed (o de `RAN_DEFAULT_CIDR`). Aquí `10.99.0.10` |
| Testbed en `ACTIVE` | Con la respuesta del `POST` guardada en `../ran-lab/testbed.json` ([README](../README.md#inicio-rapido), paso 8) |

**[VM]** Comprueba el IPPool, la imagen y el dispositivo:

```bash
sudo k3s kubectl get ippools.crd.projectcalico.org ran-emu -o yaml
sudo k3s crictl images | grep ueransim
ls -l /dev/net/tun
```

Si falta la imagen: `sudo k3s crictl pull docker.io/gradiant/ueransim:3.2.6`.

#### Paso 1 — Datos del testbed

Salen de tres sitios: `connection-info` (IP del AMF, PLMN, TAC, slices, DNN, IMSIs), el detalle
(`ue_subnet`) y las claves K/OPc, que solo conoces tú: las generadas, en la respuesta `202`
(`testbed.json`), y las que enviaste, en el cuerpo del `POST` (`pedido.json`).

**[motor]**

```bash
API=http://127.0.0.1:8000
TOKEN=$(curl -s -X POST $API/auth/login -d username=estudiante@example.com -d password=<SEED_PASSWORD> | uv run python -c "import sys,json; sys.stdout.write(json.load(sys.stdin)['access_token'])")
TB=$(uv run python -c "import sys,json; sys.stdout.write(json.load(open(sys.argv[1],encoding='utf-8-sig'))['id'])" ../ran-lab/testbed.json)
curl -s $API/testbeds/$TB -H "Authorization: Bearer $TOKEN" -o ../ran-lab/detalle.json
curl -s $API/testbeds/$TB/connection-info -H "Authorization: Bearer $TOKEN" -o ../ran-lab/connection-info.json
uv run python -c "import sys,json; d=json.load(open(sys.argv[1],encoding='utf-8-sig')); print(d['state'], d['namespace'], d['external_ip'])" ../ran-lab/detalle.json
```

La última línea debe mostrar `ACTIVE`, el namespace del testbed (`<ns>` en lo que sigue) y su
IP externa. Si no está en `ACTIVE`, espera y repite las tres últimas líneas.

#### Paso 2 — Values y manifiestos

`gen_ueransim.py` recibe un archivo de values del release. Se arma con la misma función que usan
las pruebas E2E (`ran_values`, en `tests/integration/e2e_lib.py`).

**[motor]**

```bash
uv run python - ../ran-lab <<'EOF'
import json, sys, yaml
from pathlib import Path
from tests.integration.e2e_lib import ran_values

d = Path(sys.argv[1])
leer = lambda n: json.loads((d / n).read_text(encoding="utf-8-sig"))
claves = {s["imsi"]: (s["k"], s["opc"]) for s in leer("testbed.json").get("subscribers", [])}
if (d / "pedido.json").exists():
    enviados = leer("pedido.json")["network_config"]["subscribers"]
    claves |= {s["imsi"]: (s["k"], s["opc"]) for s in enviados if s.get("k")}
values = ran_values(leer("connection-info.json"), leer("detalle.json"), claves)
(d / "values.yaml").write_text(yaml.safe_dump(values), encoding="utf-8")
EOF
PYTHONIOENCODING=utf-8 uv run python tests/chart/gate/gen_ueransim.py ../ran-lab/values.yaml --namespace ran-lab --ip-pool ran-emu --gnb-ip 10.99.0.10 > ../ran-lab/ueransim.yaml
```

`no hay claves conocidas para el IMSI …` significa que ese suscriptor no está ni en
`testbed.json` ni, con claves, en `pedido.json`.

Argumentos de `gen_ueransim.py` (no tiene otros):

| Argumento | Significado |
|---|---|
| `values` (posicional) | Archivo YAML de values |
| `--namespace` | Namespace de la RAN (por defecto `ueransim`) |
| `--image` | Imagen (por defecto `docker.io/gradiant/ueransim:3.2.6`) |
| `--ip-pool` | IPPool de Calico para los pods de la RAN |
| `--gnb-ip` | IP fija del pod del gNB |

El manifiesto contiene un gNB y un UE por suscriptor (`ue1`, `ue2`, … en el orden de
`connection-info`). Si tienes `helm`, otra fuente de los mismos datos es el propio release
(`helm get values core -n <ns> -o yaml --kubeconfig <ruta> > ../ran-lab/values.yaml`).

#### Paso 3 — Aplicar en la VM

**[motor]**

```bash
scp ../ran-lab/ueransim.yaml <usuario>@<vm>:ueransim.yaml
```

**[VM]** *Captura de tráfico (opcional).* Si quieres una traza de N2, N3 y N4, arráncala antes
de aplicar el manifiesto (requiere `tcpdump`):

```bash
sudo -v
sudo tcpdump -i any -w /tmp/ran-lab.pcap 'sctp or udp port 2152 or udp port 8805' &
PCAP=$!
```

Después de los pasos 3 a 5, en la misma shell, detenla:

```bash
sudo kill $PCAP
```

> **La captura contiene el IMSI y la señalización NAS.** Se queda fuera del repositorio y se
> borra en la [limpieza del paso 6](#ran-limpieza) si no la guardas como evidencia local.

**[VM]** `k3s kubectl` usa el kubeconfig del clúster (`/etc/rancher/k3s/k3s.yaml`):

```bash
sudo k3s kubectl apply -f ueransim.yaml
sudo k3s kubectl -n ran-lab wait --for=condition=Available deploy --all --timeout=180s
sudo k3s kubectl -n ran-lab get pods -o wide
```

El pod `gnb` debe tener la IP `10.99.0.10`.

#### Paso 4 — NG Setup, registro y sesión PDU

**[VM]** (los mensajes pueden tardar unos segundos; repite si no aparecen):

```bash
sudo k3s kubectl -n ran-lab logs deploy/gnb | grep "NG Setup procedure is successful"
sudo k3s kubectl -n ran-lab logs deploy/ue1 | grep "Initial Registration is successful"
sudo k3s kubectl -n ran-lab logs deploy/ue1 | grep "PDU Session establishment is successful"
sudo k3s kubectl -n ran-lab logs deploy/ue1 | grep "TUN interface\[uesimtun0"
sudo k3s kubectl -n <ns> logs deploy/core-amf | grep "gNB-N2 accepted"
```

La última línea es el lado del core: el AMF debe ver al gNB con su IP real (`10.99.0.10`). Para
otros UEs, cambia `ue1` por `ue2`, etc. Si falla, ver
[problemas frecuentes](troubleshooting.md#ng-setup).

#### Paso 5 — Plano de usuario

**[VM]** Con `ue_subnet` `10.45.0.0/16`, el gateway del UPF es `10.45.0.1`:

```bash
sudo k3s kubectl -n ran-lab exec deploy/ue1 -- ip -br addr show uesimtun0
sudo k3s kubectl -n ran-lab exec deploy/ue1 -- ping -I uesimtun0 -c 4 -W 3 10.45.0.1
sudo k3s kubectl -n ran-lab exec deploy/ue1 -- ping -I uesimtun0 -c 4 -W 3 8.8.8.8
```

La IP de `uesimtun0` debe estar en `ue_subnet`. El último ping depende además de que la VM
tenga salida a Internet.

<a id="ran-limpieza"></a>

#### Paso 6 — Limpieza

Los ConfigMaps de `ran-lab` y los archivos generados contienen K/OPc reales: no des por
terminado el procedimiento sin borrarlos en los dos equipos.

**[VM]** El namespace y la copia del manifiesto:

```bash
sudo k3s kubectl delete namespace ran-lab
rm ueransim.yaml
```

Si capturaste tráfico y no vas a guardar la traza como evidencia local:

```bash
sudo rm -f /tmp/ran-lab.pcap
```

**[motor]** El testbed y la carpeta de trabajo, con `testbed.json` (el `202`), `pedido.json`,
`values.yaml` y `ueransim.yaml`:

```bash
curl -s -X DELETE $API/testbeds/$TB -H "Authorization: Bearer $TOKEN"
rm -r ../ran-lab
```

Si copiaste alguno de esos archivos a otro sitio, bórralo también.

<a id="ran-externa"></a>

### 6.2 RAN externa (no validada, L13)

> **Este camino no se ha ejecutado en el proyecto** (limitación [L13](design/arquitectura_motor_orquestacion.md) del doc maestro, §12). La validación se hizo con la RAN dentro de
> la VM; ni el anuncio ARP de MetalLB hacia otra máquina ni los comandos de este apartado están
> comprobados.

Requisitos en la red:

- La máquina externa (Linux, con SCTP y `/dev/net/tun`) alcanza la IP externa del testbed. El
  pool `172.30.11.x` del entorno de validación **solo** es alcanzable dentro de la VM: el pool
  de MetalLB debe estar en una red que la máquina externa vea (en OpenStack, declarado además
  como *allowed address pairs*).
- Abiertos SCTP/38412 hacia el testbed y UDP/2152 en ambos sentidos, sin NAT entre el gNB y el
  clúster.
- La IP de cada gNB está dentro del `allowed_ran_cidr` del testbed y fuera de la red de pods.
- **Una IP propia por gNB**: dos gNB en la misma máquina necesitan dos IPs (ambos usan
  UDP/2152).

Obtener UERANSIM 3.2.6, con la imagen o compilando la fuente:

```bash
docker pull docker.io/gradiant/ueransim:3.2.6
```

```bash
sudo apt install -y make gcc g++ cmake libsctp-dev lksctp-tools iproute2
git clone --branch v3.2.6 --depth 1 https://github.com/aligungr/UERANSIM
make -C UERANSIM          # binarios en UERANSIM/build/
```

(Requisitos de compilación: ver la documentación de UERANSIM.)

Preparar la configuración. Copia los dos ejemplos a una carpeta de trabajo de la máquina
externa y, en ella:

```bash
cp gnb.example.yaml gnb.yaml
cp ue.example.yaml ue.yaml
sed -i "s/__POD_IP__/<ip-del-gnb>/g" gnb.yaml
sed -i "s/__GNB_IP__/<ip-del-gnb>/g" ue.yaml
```

Edita además la dirección del AMF, PLMN, TAC, slices, DNN, IMSI y claves con la tabla de la
[guía de uso](uso-api.md#ueransim). Con la imagen, abre un contenedor en la red de la máquina:

```bash
docker run --rm -it --name ueransim --network host --cap-add NET_ADMIN --cap-add NET_RAW --device /dev/net/tun -v "$PWD:/config" --entrypoint /bin/bash docker.io/gradiant/ueransim:3.2.6
```

Dentro del contenedor, `nr-gnb -c /config/gnb.yaml`; en otra terminal,
`docker exec -it ueransim /bin/bash` y `nr-ue -c /config/ue.yaml`; en una tercera,
`ping -I uesimtun0 10.45.0.1`. Si los binarios no están en el `PATH`, búscalos en
`/usr/local/bin` o `/UERANSIM/build`. Compilado desde la fuente: `UERANSIM/build/nr-gnb -c gnb.yaml`
y `sudo UERANSIM/build/nr-ue -c ue.yaml`.
