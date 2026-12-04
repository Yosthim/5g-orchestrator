# Guía de administración

Para quien opera el motor: plantillas, flavors, redes, arranque y auditoría. La instalación
está en [instalacion.md](instalacion.md).

## 1. Usuarios y roles

Roles `student` y `admin`. El registro por API crea siempre `student`. El administrador sale
del seed (`SEED_ADMIN_EMAIL`, `SEED_ADMIN_PASSWORD`); no hay endpoint de promoción. El admin
puede ver y eliminar cualquier testbed y listar todos con `GET /testbeds?all=true`.

Volver a ejecutar el seed **ajusta** el rol y la contraseña de esas dos cuentas a lo que diga
el `.env` (si el email del admin ya existía como estudiante, lo promueve).

## 2. Plantillas

Una plantilla es un Helm chart empaquetado que cumple el
[contrato de plantilla v1.1](template-contract.md). El motor no genera charts ni conoce la
configuración interna de las NFs.

### 2.1 Registrar

```bash
helm package <chart>
curl -X POST $API/templates -H "Authorization: Bearer $ADMIN_TOKEN" \
  -F chart=@<chart>-<version>.tgz -F name=<nombre> \
  -F description="…" -F cnf_list="amf,smf,upf"
```

`name`: `^[a-z0-9-]{3,40}$`. `cnf_list` es informativo. La versión se toma de `Chart.yaml`.

El registro comprueba, en este orden:

1. Tamaño: máximo `MAX_CHART_BYTES` (5 MiB por defecto) → `413 CHART_TOO_LARGE`. Es una
   política de registro del motor.
2. Que existan en `CHARTS_DIR` los values de ejemplo `valores-prueba.yaml` (`hostport`) y
   `valores-dedicated.yaml` (`dedicated-ip`) → `500 EXAMPLE_VALUES_MISSING`.
3. `helm lint` **y** `helm template` con los dos archivos → `400 CHART_LINT_FAILED`. Hacen
   falta ambos: `lint` convierte los `fail()` del chart en avisos.
4. `version` válida en `Chart.yaml` → `400 CHART_LINT_FAILED`.
5. Anotación obligatoria `annotations.contract` (p. ej. `"1.1"`) con versión mayor 1 →
   `400 CONTRACT_VERSION_UNSUPPORTED`.
6. Nombre y versión no registrados → `409 TEMPLATE_VERSION_EXISTS`.

Un registro rechazado no deja fila ni archivo. Si pasa, el `.tgz` queda en `CHARTS_DIR` como
`<nombre>-<versión>.tgz` y nunca se sobrescribe: para cambiar un chart, sube la versión.

### 2.2 Lo que la validación no comprueba

`lint` y `template` no demuestran que el chart funcione en el clúster. Antes de publicar una
plantilla, revisa las obligaciones P1–P12 del contrato; las que el aislamiento y el despliegue
dan por hechas:

- P3/P4: `helm install --wait` termina con los suscriptores cargados y el core listo (Jobs hook).
- P5: todo contenedor declara `requests` y `limits`, y la suma cabe en el flavor.
- P6: solo imágenes precargadas.
- P10: los pods del UPF llevan `app.kubernetes.io/name: upf` (selector de NP-5).
- P11/P12: en `dedicated-ip`, dos Services LoadBalancer que preservan el origen, con la IP
  pedida solo por anotación, sin `hostPort` ni NodePort.

### 2.3 Desactivar

`DELETE /templates/{id}` → `204`. La plantilla deja de listarse y de poder desplegarse; la fila
y el `.tgz` se conservan y los testbeds existentes no se ven afectados.

## 3. Flavors

No hay API de gestión: los flavors son datos del seed.

| id | CPU | Memoria | Pods | Cuándo |
|---|---|---|---|---|
| `small` | 2 | 4Gi | 15 | siempre |
| `medium` | 4 | 8Gi | 20 | siempre |
| `tiny` | 1 | 2Gi | 15 | solo con `uv run python -m scripts.seed --with-test-flavors` |

`tiny` es **menor** que la suma de la plantilla: existe para probar que la quota se cumple (un
testbed con él termina en `ERROR`).

El seed hace *upsert*: iguala CPU, memoria y pods a los del código y reactiva el flavor; sin el
flag no toca `tiny`. La capacidad se calcula sumando los flavors de los testbeds vivos, así que
**cambiar un flavor con testbeds activos altera la contabilidad de admisión** (la quota ya
aplicada en sus namespaces no cambia). Para desactivar un flavor:

```sql
UPDATE flavors SET is_active = 0 WHERE id = 'tiny';
```

<a id="exposicion-y-redes"></a>

## 4. Exposición y redes

| Modo | Exposición | Testbeds simultáneos | Aislamiento |
|---|---|---|---|
| `hostport` | NGAP por NodePort `NGAP_NODEPORT`, GTP-U por `hostPort` 2152, IP = `NODE_IP` | 1 | Quota y LimitRange, **sin NetworkPolicies** |
| `dedicated-ip` | Una IP de `EXTERNAL_IP_POOL` por testbed (MetalLB), puertos estándar 38412/SCTP y 2152/UDP | los que quepan | Quota, LimitRange y NP-1…NP-5 |

El motor **no arranca** si:

- `RAN_DEFAULT_CIDR` no es una dirección de red válida o se solapa con `POD_CIDR` o `SERVICE_CIDR`;
- en `dedicated-ip`: `EXTERNAL_IP_POOL` vacío, mal formado o solapado con las redes del clúster;
  `NODE_IP` no es IPv4, o está dentro del pool o de `RAN_DEFAULT_CIDR`;
- `SYSTEM_RESERVE_CPU`/`MEM` no son cantidades de Kubernetes, o `MAX_CONCURRENT_DEPLOYS` < 1.

`EXTERNAL_IP_POOL` debe estar contenido en el `IPAddressPool` de MetalLB; **el motor no lo
verifica**. Cada testbed recibe la menor IP libre y la conserva hasta `TERMINATED` (también en
`ERROR`).

La RAN debe tener IP **fuera de `POD_CIDR`**: NP-5 permite la bajada GTP-U del UPF solo hacia
fuera del clúster.

## 5. Aislamiento aplicado a cada namespace

- **ResourceQuota** (`testbed-quota`): CPU y memoria del flavor (requests = limits), pods del
  flavor, 2 PVC y 5Gi de almacenamiento declarado.
- **LimitRange** (`testbed-limits`): por defecto 100m/128Mi de request y 250m/256Mi de límite.
- **NetworkPolicies** (`dedicated-ip`):

| Política | Efecto |
|---|---|
| NP-1 `default-deny` | Niega toda entrada y salida |
| NP-2 `allow-intra-namespace` | Permite el tráfico dentro del testbed |
| NP-3 `allow-dns` | DNS hacia `kube-system` |
| NP-4 `allow-external-ran` | Entrada SCTP/38412 y UDP/2152 solo desde `allowed_ran_cidr` |
| NP-5 `allow-upf-n6-egress` | Salida del UPF hacia fuera de `POD_CIDR`, `SERVICE_CIDR` y `NODE_IP/32` |

Los namespaces son `tb-<user_id>-<8 caracteres>` y se gestionan **solo a través del motor**:
los cambios hechos con `kubectl` no se reflejan en su base de datos.

## 6. Capacidad y concurrencia

Se admite un testbed si la suma de los flavors de todos los testbeds no terminados (incluidos
`ERROR`) más el solicitado cabe en el *allocatable* del clúster menos `SYSTEM_RESERVE_CPU` y
`SYSTEM_RESERVE_MEM`. Es contabilidad por flavors declarados, no por uso real. Cada rechazo
queda en la tabla `admission_rejections`.

Se ejecutan como máximo `MAX_CONCURRENT_DEPLOYS` despliegues a la vez; el resto espera en
`PENDING`.

## 7. Proceso único

```bash
uv run uvicorn app.main:app --workers 1
```

El lock de creación, el semáforo, el Reconciler y SQLite presuponen un solo proceso. El motor
rechaza `WORKERS`, `WEB_CONCURRENCY`, `UVICORN_WORKERS` o `--workers` distintos de 1. No
arranques dos instancias sobre la misma base de datos o el mismo clúster: la comprobación no
detecta ese caso.

## 8. Reconciler (al arrancar)

Antes de aceptar peticiones comprueba que el clúster responde; si no, no arranca y no cambia
ningún estado. Después resuelve lo que un reinicio dejó a medias:

| Estado encontrado | Resolución |
|---|---|
| `PENDING` | Limpieza → `ERROR` (`interrupted by restart`) |
| `CREATING` con namespace, release `deployed` y pods listos | `ACTIVE` |
| `CREATING` en otro caso | Rollback → `ERROR` (`interrupted by restart`) |
| `DELETING` | Repite el borrado → `TERMINATED` (o `ERROR` si falla; se puede reintentar el `DELETE`) |
| `ACTIVE`, `ERROR`, `TERMINATED` | No se tocan |

No reintenta despliegues: las claves K/OPc vivían en memoria. El usuario elimina el testbed y
lo crea de nuevo.

## 9. Limitación conocida: recreación del UPF (L10)

Si el **pod** del UPF se recrea (nueva IP), el SMF no restablece la asociación PFCP y las
sesiones PDU fallan, aunque `health` vuelva a `HEALTHY`. Mitigación: reiniciar el SMF.

```bash
kubectl -n <namespace> rollout restart deployment core-smf
```

Un reinicio del **contenedor** (misma IP) no la afecta. Los UEs deben volver a establecer su
sesión.

## 10. Auditoría y datos

| Tabla | Contenido |
|---|---|
| `testbed_events` | Una fila por creación y por transición de estado (`from_state`, `to_state`, `detail`, fecha) |
| `admission_rejections` | Usuario, flavor, pedido, disponible y fecha de cada rechazo por capacidad |
| `testbeds` | Estado actual; `network_config` **sin K/OPc** |

```bash
sqlite3 orchestrator.db "SELECT * FROM testbed_events WHERE testbed_id='…' ORDER BY id"
```

Las claves K/OPc no se guardan en la base del motor; dentro del clúster existen solo en el
namespace de su testbed y desaparecen con él.

Para actualizar el motor: detenerlo, `git pull`, `uv sync`, `uv run alembic upgrade head` y
arrancar. Copia la SQLite con el motor detenido.
