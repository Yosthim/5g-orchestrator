# Especificación Técnica de Arquitectura — Motor de Orquestación Multiusuario de Testbeds Core 5G

> **Revisión 03/12/2026.** Incorpora los cambios que obligó la implementación de F2–F6 (`v0.2-multiuser` … `v0.6-e2e`), registrados en `propagacion-doc-maestro.md` con destino **DM**: catálogo de errores y orden de rechazos (3), registro de plantillas (3.2), aislamiento por modo de exposición y constructores puros (4.3, 7), NP-5 con `NODE_IP/32` (7.2), LimitRange (7.1), regla única de conteo `state ≠ TERMINATED` (4.4, 7.4), Reconciler y transición `PENDING → ERROR` (6.2, 6.3), proceso único (6.1), `health` y `external_ip` en el detalle (3.3, 7.5), semántica de `TERMINATED` (2.3), requisitos del entorno de validación (9) y limitaciones nuevas L13–L19 con L10 confirmada (12). Los resultados medidos y su análisis no forman parte de este documento: están en el informe de resultados de validación.
>
> **Revisión 18/11/2026.** Coherencia con el contrato v1.1 y la plantilla 1.1.0 en 8.2 y 11.2; las limitaciones de la sección 12 pasan a ser insumo del Capítulo 4 de la tesis.
>
> **Revisión 16/11/2026.** Exposición `dedicated-ip` ajustada a las condiciones de MetalLB verificadas en clúster (4.2.1 paso 3, 4.4, decisión cerrada 2): los dos Services comparten selector y piden la IP solo por anotación. Contrato de plantilla v1.1 y plantilla de referencia 1.1.0 (4.2). `allowed_ran_cidr` no puede solaparse con las redes del clúster (3.3, 7.2). Limitación L12.
>
> **Revisión 19/10/2026.** Criterios de aceptación de la solución completa (10.4); criterio 2 de 10.3 alineado con los Jobs hook del chart; 9.1 reducido a requisitos genéricos del entorno local.
>
> **Revisión 16/10/2026.** K/OPc opcionales con generación por el motor (3.3) y paso de las claves a la tarea de despliegue en memoria (2.1, 6.4).
>
> **Revisión 15/10/2026.** Incorpora los cambios de diseño derivados de la adaptación y validación de la plantilla Open5GS (contrato v1.0, `HelmClient`, readiness con hooks, probes, plano N6, limitaciones L9–L11) y actualiza las librerías de autenticación (PyJWT, pwdlib/Argon2).

**Documento fuente de verdad para implementación.** Nivel objetivo: prototipo académico que demuestra viabilidad técnica. Regla general de diseño: ante conflicto entre "mejor práctica de producción" y "simplicidad implementable", gana la simplicidad, dejando el camino de evolución documentado.

**Alcance acotado (según objetivos de la tesis):** orquestar exclusivamente Open5GS sobre un clúster K3s preexistente; interacción solo vía API REST (sin GUI); multiusuario con JWT; aislamiento por Namespaces + ResourceQuotas + NetworkPolicies; persistencia relacional del estado; validación externa con emulación RAN (UERANSIM como herramienta principal; srsRAN opcional). Fuera de alcance: instalación/gestión del clúster, observabilidad avanzada, facturación, alta disponibilidad, generación dinámica de charts.

---

## 1. Arquitectura de Software en Capas

```
┌─────────────────────────────────────────────────────────────────┐
│ CAPA 1 · ABSTRACCIÓN DE API (FastAPI)                           │
│  Routers: /auth /users /templates /flavors /testbeds            │
│  Schemas Pydantic (request/response) · Validación de entrada    │
│  Dependencias: get_current_user (JWT) · require_admin           │
│  Manejo uniforme de errores {detail, code}                      │
├─────────────────────────────────────────────────────────────────┤
│ CAPA 2 · LÓGICA DE NEGOCIO (Motor de Orquestación)              │
│  UserService        · registro, login, hashing (Argon2)         │
│  TemplateService    · registro/validación de Helm charts        │
│  TestbedService     · CRUD lógico, propiedad, FSM, cuotas/user  │
│  AdmissionService   · control de admisión por capacidad (7.4)   │
│  OrchestrationService · flujo de despliegue/eliminación         │
│    ├─ ValuesBuilder    · genera values.yaml por despliegue      │
│    ├─ isolation        · constructores de quota/limits/netpols  │
│    ├─ IPAllocator      · IP externa dedicada por testbed        │
│    └─ Reconciler       · resincroniza DB↔clúster al arrancar    │
│  TaskRunner         · BackgroundTasks + semáforo de despliegues │
├─────────────────────────────────────────────────────────────────┤
│ CAPA 3 · ADAPTADORES DE INFRAESTRUCTURA                         │
│  K8sClient   · wrapper sobre kubernetes-client (Python oficial) │
│  HelmClient  · wrapper sobre CLI `helm` v3 vía subprocess       │
│  Repositorio de charts · directorio local ./charts (tgz)        │
│  DB: SQLite (SQLAlchemy) — migrable a PostgreSQL por URL        │
├─────────────────────────────────────────────────────────────────┤
│ INFRAESTRUCTURA (preexistente, fuera de alcance)                │
│  K3s (--flannel-backend=none, sin ServiceLB) · Calico (CNI+NP)  │
│  MetalLB L2 · local-path provisioner (PVC MongoDB) · Open5GS    │
└─────────────────────────────────────────────────────────────────┘
```

### Responsabilidades por componente

**Capa 1 — API**
- `routers/auth.py`: `POST /auth/register`, `POST /auth/login`. Emite JWT (HS256).
- `routers/templates.py`: registro/listado/desactivación de plantillas (registro y desactivación solo rol `admin`).
- `routers/testbeds.py`: ciclo de vida de testbeds. Nunca contiene lógica de orquestación; delega a servicios.
- `deps.py`: `get_db`, `get_current_user` (decodifica JWT, carga usuario), `require_admin`.
- Toda operación de larga duración retorna `202 Accepted` inmediatamente; el trabajo se ejecuta en background.

**Capa 2 — Motor**
- `TestbedService`: valida propiedad (`testbed.user_id == current_user.id` salvo admin), aplica el límite por usuario (`MAX_TESTBEDS_PER_USER`, default 2, sobre testbeds con `state ≠ TERMINATED`), ejecuta la sección crítica de creación bajo el lock (6.1), calcula `health` (7.5) y persiste cada cambio de estado a través de la FSM.
- `AdmissionService`: aplica la regla de admisión por capacidad (7.4) dentro del lock de creación y audita los rechazos.
- `OrchestrationService`: implementa los flujos de la sección 2 componiendo los constructores de aislamiento → ValuesBuilder → HelmClient. Es la única capa que conoce el orden de operaciones sobre el clúster.
- `isolation` (`isolation.py`): funciones puras que construyen los objetos de aislamiento de la sección 7 (`build_resource_quota`, `build_limit_range`, `build_network_policies`) con `kubernetes-client` (no YAML en disco). No hay una clase gestora: aplicar los objetos es responsabilidad del `K8sClient`.
- `ValuesBuilder`: función pura que traduce la configuración del testbed al dict del contrato v1.1 (4.2). El flavor no produce values (el contrato no tiene clave de flavor): su efecto es la ResourceQuota (7.1). Sin efectos secundarios → trivialmente testeable.
- `Reconciler`: al arrancar el proceso, consulta la DB por testbeds en estados no terminales en curso (`PENDING`, `CREATING`, `DELETING`) y los resincroniza contra el clúster (ver 6.3). Compensa la volatilidad de BackgroundTasks ante reinicios.

**Capa 3 — Adaptadores**
- `K8sClient`: métodos estrechos y tipados: `create_namespace`, `delete_namespace`, `apply_resource_quota`, `apply_limit_range`, `apply_network_policies` (reciben los objetos construidos por `isolation`; create → ante `409 AlreadyExists` → replace), `get_pods_status(ns)`, `get_services(ns)`, `get_services_without_external_ip(ns)`, `get_cluster_allocatable()`, `namespace_exists`, `ping`. Traduce los errores de transporte, las respuestas 5xx y un kubeconfig ilegible a `ClusterUnavailable` (en el allocatable, cualquier error del API), y el 404 de un namespace a `NamespaceNotFound`. Interfaz inyectable (clase con constructor que recibe config) para permitir mocking.
- `HelmClient`: no existe SDK oficial de Helm para Python mantenido; se invoca el binario `helm` v3 vía `subprocess.run` con timeout. Métodos: `install(release, chart_path, namespace, values, timeout)`, `uninstall(release, namespace)`, `status(release, namespace)` (lo usa el Reconciler; un release inexistente devuelve `None`), `lint(chart_path, values_file)`, `template(chart_path, values_file)`, `show_chart(chart_path)`. Cada llamada usa `--namespace` explícito y `--wait --timeout <t>` en install, y recibe `KUBECONFIG` explícito en su entorno (Helm no usa el kubeconfig implícito de K3s). Portabilidad Windows/Linux (el motor corre en Windows durante la validación): salida decodificada como UTF-8 y archivo temporal de values cerrado antes de invocar a `helm` (`delete=False` + borrado explícito). Decisión deliberada: subprocess sobre bindings de Go — simple, estable, y el CLI es el contrato público de Helm.

---

## 2. Flujos del Ciclo de Vida (diagramas de secuencia en texto)

### 2.1 Aprovisionamiento — `POST /testbeds`

```
Usuario          API(FastAPI)      TestbedService     BackgroundTask(OrchestrationService)         K3s
  │ POST /testbeds     │                 │                        │                                 │
  │───────────────────▶│ valida JWT,     │                        │                                 │
  │                    │ schema Pydantic │                        │                                 │
  │                    │────────────────▶│ plantilla/flavor       │                                 │
  │                    │                 │ existen; redes válidas │                                 │
  │                    │                 │ ── CREATION_LOCK ──    │                                 │
  │                    │                 │ límite por usuario     │                                 │
  │                    │                 │ nombre único           │                                 │
  │                    │                 │ admisión (allocatable) │                                 │
  │                    │                 │ asigna IP externa      │                                 │
  │                    │                 │ INSERT testbed         │                                 │
  │                    │                 │ (state=PENDING) +      │                                 │
  │                    │                 │ evento None→PENDING    │                                 │
  │                    │                 │ ── fin del lock ──     │                                 │
  │                    │ encola tarea    │                        │                                 │
  │ 202 {id, state:    │◀────────────────│                        │                                 │
  │  PENDING, links}   │                 │                        │                                 │
  │◀───────────────────│                 │                        │                                 │
  │                    │                 │                        │ adquiere semáforo (max 3)       │
  │                    │                 │                        │ state=CREATING                  │
  │                    │                 │                        │ create Namespace ───────────────▶
  │                    │                 │                        │ apply ResourceQuota (flavor) ───▶
  │                    │                 │                        │ apply LimitRange ───────────────▶
  │                    │                 │                        │ apply NetworkPolicies ──────────▶
  │                    │                 │                        │   (solo en dedicated-ip)        │
  │                    │                 │                        │ values.yaml = ValuesBuilder(...) │
  │                    │                 │                        │ helm upgrade --install --wait ──▶
  │                    │                 │                        │   (CNFs + MongoDB + hooks:      │
  │                    │                 │                        │    subscribers, core-ready)     │
  │                    │                 │                        │◀── éxito ────────────────────────
  │                    │                 │                        │ verifica pods: CNF Ready y       │
  │                    │                 │                        │ pods de Jobs hook Succeeded      │
  │                    │                 │                        │ state=ACTIVE (o ERROR + reason)  │
```

**Orden determinista de rechazos del `POST`:** `404` (plantilla o flavor inexistente o inactivo) → `422` (validación, incluido el solape de redes) → `409 USER_QUOTA_EXCEEDED` → `409 NAME_ALREADY_EXISTS` → `409 INSUFFICIENT_CLUSTER_CAPACITY` → `409 IP_POOL_EXHAUSTED`. Las comprobaciones desde el límite por usuario en adelante se ejecutan dentro del lock de creación (6.1), así que un rechazo por capacidad se audita solo cuando la capacidad es la causa real. Si no se puede leer el allocatable del clúster, el `POST` responde `503 CLUSTER_UNAVAILABLE` sin auditoría ni testbed.

**Claves K/OPc en el flujo (no se persisten en la DB del motor):** `TestbedService.create` completa las claves que falten (generación aleatoria, ver 3.3), guarda `network_config` sin K/OPc y el router encola `deploy_testbed(testbed_id, subscribers)` pasando los suscriptores completos **en memoria** como argumento de la tarea; `ValuesBuilder` los recibe de ahí. Si el proceso se reinicia antes de que la tarea corra, las claves se pierden y el Reconciler deja el testbed en `ERROR` (no hay reintento automático), comportamiento coherente con 6.3.

`--wait` incluye los hooks del chart: con la plantilla de referencia, Helm devuelve éxito solo cuando los suscriptores están en MongoDB y las NFs registradas en el NRF (4.2). Los pods de esos Jobs terminan en `Succeeded` (`0/1 Completed`) y nunca quedan `Ready`; la verificación posterior los identifica por el label `job-name` y no les exige readiness.

Fallos: cualquier excepción en la tarea → `state=ERROR`, `state_reason` con el mensaje truncado, y **rollback best-effort**: `helm uninstall` + `delete namespace` (idempotente; ignora NotFound). Un fallo en los pasos de aislamiento lleva a `ERROR` con rollback sin llegar a invocar a Helm. Si Helm falla en `dedicated-ip` y algún Service LoadBalancer del namespace no recibió IP externa, el `state_reason` empieza por «Service `<x>` sin IP externa», porque el error de Helm por sí solo (`context deadline exceeded`) no dice la causa; el diagnóstico se toma antes del rollback, que borra el namespace. El registro en DB se conserva en `ERROR` para diagnóstico; el usuario puede hacer `DELETE` para limpiarlo.

### 2.2 Consulta de estado — `GET /testbeds/{id}`

```
Usuario        API           TestbedService                K8sClient
  │ GET /testbeds/{id}│            │                            │
  │──────────────────▶│ JWT + owner│                            │
  │                   │───────────▶│ SELECT testbed             │
  │                   │            │ si state==ACTIVE:          │
  │                   │            │   get_pods_status(ns) ────▶│  (lista pods, fase, ready)
  │                   │            │◀─── snapshot en vivo ──────│
  │                   │            │   health = f(pods) (7.5)   │
  │ 200 {estado DB +  │◀───────────│                            │
  │  health + pods}   │            │                            │
  │◀──────────────────│            │                            │
```

El estado autoritativo del ciclo de vida vive en la DB (FSM); el detalle de pods y `health` son informativos y se consultan en vivo solo bajo demanda (sin watchers ni caché — suficiente para laboratorio). Si el clúster no responde, el GET no falla: devuelve `health: "UNKNOWN"` con `pods` y `services` vacíos.

### 2.3 Desactivación — `DELETE /testbeds/{id}`

```
Usuario        API        TestbedService      BackgroundTask                K3s
  │ DELETE /testbeds/{id}│       │                  │                        │
  │─────────────────────▶│ JWT + │                  │                        │
  │                      │ owner │                  │                        │
  │                      │──────▶│ state∈{ACTIVE,   │                        │
  │                      │       │ ERROR}? → state= │                        │
  │ 202 {state:DELETING} │       │ DELETING; encola │                        │
  │◀─────────────────────│◀──────│                  │                        │
  │                      │       │                  │ helm uninstall ───────▶│
  │                      │       │                  │ delete Namespace ─────▶│  ← eliminación en
  │                      │       │                  │ (K8s borra en cascada  │    cascada real:
  │                      │       │                  │  pods, svc, PVC, netpol│    todo objeto del
  │                      │       │                  │  quota, secrets)       │    namespace muere
  │                      │       │                  │ libera endpoints       │
  │                      │       │                  │ state=TERMINATED,      │
  │                      │       │                  │ deleted_at=now         │
```

La **eliminación en cascada** se delega al mecanismo nativo de Kubernetes: borrar el Namespace destruye todo recurso contenido. `helm uninstall` previo mantiene limpio el historial de releases. Registros en DB se conservan (soft delete) como auditoría.

**Semántica de `TERMINATED`:** indica que el borrado se solicitó (release desinstalado y borrado del namespace emitido), no que terminó. Kubernetes elimina el namespace de forma asíncrona, decenas de segundos después; quien necesite confirmar la limpieza debe comprobar que el namespace ya no existe. La IP externa se libera al pasar a `TERMINATED` y puede reasignarse de inmediato: el Service del namespace que aún termina no la retiene (verificado en clúster).

---

## 3. Especificación de la API REST

Convenciones: JSON UTF-8; autenticación `Authorization: Bearer <JWT>` en todo excepto `/auth/*`; errores con cuerpo `{"detail": str, "code": str}`; IDs de testbed = UUID4.

**Catálogo de códigos de error** (`code`): `400` `CHART_LINT_FAILED`, `CONTRACT_VERSION_UNSUPPORTED`; `401` `INVALID_CREDENTIALS`, `INVALID_TOKEN`; `403` `NOT_OWNER` (recurso de otro usuario) y `NOT_ADMIN` (operación de administración); `404` `TEMPLATE_NOT_FOUND`, `FLAVOR_NOT_FOUND`, `TESTBED_NOT_FOUND`; `409` `EMAIL_ALREADY_EXISTS`, `USER_QUOTA_EXCEEDED`, `NAME_ALREADY_EXISTS`, `INSUFFICIENT_CLUSTER_CAPACITY`, `IP_POOL_EXHAUSTED`, `IP_POOL_CONFLICT`, `INVALID_STATE_TRANSITION`, `TESTBED_NOT_ACTIVE`, `TEMPLATE_VERSION_EXISTS`; `413` `CHART_TOO_LARGE`; `422` `VALIDATION_ERROR` e `INVALID_NETWORK_CONFIG`; `500` `EXAMPLE_VALUES_MISSING` (configuración del motor incompleta); `503` `CLUSTER_UNAVAILABLE`, `DB_UNAVAILABLE`, `K8S_UNAVAILABLE`. Otras `HTTPException` llevan `HTTP_<status>`. Lista completa y uso: `docs/uso-api.md` §9 y `docs/openapi.json`.

### 3.1 Autenticación y usuarios

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| POST | `/auth/register` | — | Crea usuario rol `student` |
| POST | `/auth/login` | — | Retorna JWT |
| GET | `/users/me` | user | Perfil del usuario actual |

`POST /auth/register` — body: `{"email": str, "password": str(min 8)}` → `201 {"id", "email", "role"}`. Errores: `409` email duplicado.
`POST /auth/login` — body form OAuth2 (`username`, `password`) → `200 {"access_token": str, "token_type": "bearer", "expires_in": 3600}`. Error `401`.
El email se normaliza a minúsculas en el registro, el login y el seed. El rol que decide el acceso es el de la fila del usuario en la DB, no el claim del token.
JWT claims: `sub` (user id), `role`, `iat`, `exp` (1 h), `iss: "5g-orchestrator"`. Firma HS256 con secreto de entorno, con **PyJWT** (`jwt.encode`/`jwt.decode` con `algorithms=["HS256"]` explícito y verificación de `exp` e `iss`). Hashing de contraseñas con **pwdlib** y Argon2id (`PasswordHash.recommended()`). Se descartan `python-jose` y `passlib`: la documentación oficial de FastAPI las sustituyó por PyJWT y pwdlib; `passlib` no publica versiones desde 2020 y presenta incompatibilidades conocidas con versiones recientes de `bcrypt`, y `python-jose` arrastró un largo periodo sin mantenimiento con vulnerabilidades corregidas tarde. Usuarios `admin` se crean por script de seed (no hay endpoint de promoción).

### 3.2 Plantillas (admin) y flavors

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| POST | `/templates` | admin | Registra un Helm chart como plantilla |
| GET | `/templates` | user | Lista plantillas activas |
| DELETE | `/templates/{id}` | admin | Desactiva (soft) una plantilla |
| GET | `/flavors` | user | Lista flavors disponibles |

Un usuario sin rol `admin` recibe `403 NOT_ADMIN` en el registro y la desactivación.

`POST /templates` — `multipart/form-data`: campo `chart` (archivo `.tgz` empaquetado con `helm package`) + campos `name`, `description`, `cnf_list` (CSV informativo, ej. `"amf,smf,upf,nrf,ausf,udm,udr,pcf,mongodb"`). `name` es el nombre de catálogo (libre, patrón `^[a-z0-9-]{3,40}$`) y no se compara con el de `Chart.yaml`.

Flujo interno: el archivo se recibe con un tamaño máximo configurable (`MAX_CHART_BYTES`, 5 MiB; si lo supera → `413 CHART_TOO_LARGE`, sin crear el temporal ni invocar a Helm) → archivo temporal → `helm lint` + `helm template` con los values de ejemplo de **ambos modos** de exposición (`valores-prueba.yaml` y `valores-dedicated.yaml`) → `helm show chart` (extrae la versión) → se mueve a `./charts/{name}-{version}.tgz` → INSERT. La versión sale de `show chart`, por eso el archivo definitivo se escribe después de validar. Ambas comprobaciones son necesarias: `helm lint` degrada los `fail()` del chart a `[INFO]` y no detecta un values que viola el contrato (4.2); `helm template` sí. La anotación `contract` del `Chart.yaml` es **obligatoria**: si falta o su versión mayor no es 1 → `400 CONTRACT_VERSION_UNSUPPORTED`.

Respuestas: `201` con metadatos; `400 CHART_LINT_FAILED` si `lint`, `template` o `show chart` fallan; `400 CONTRACT_VERSION_UNSUPPORTED`; `413 CHART_TOO_LARGE`; `409` nombre+versión duplicado. Si el destino ya existe con bytes idénticos y no hay fila, se registra en sitio sin reescribir el archivo; con contenido distinto → `409`. Un rechazo no deja fila ni archivo: ante un `IntegrityError` concurrente se borra solo el archivo escrito en esa llamada.

`DELETE /templates/{id}` → `204`, también sobre una plantilla ya inactiva (idempotente).

`GET /flavors` → `200 [{"id":"small","cpu":"2","memory":"4Gi","max_pods":15}, {"id":"medium","cpu":"4","memory":"8Gi","max_pods":20}]`. Los flavors son datos de seed en DB (tabla), no hardcode, para poder ajustarlos sin redeploy.

### 3.3 Testbeds

| Método | Ruta | Auth | Códigos |
|---|---|---|---|
| POST | `/testbeds` | user | 202, 404, 409, 422, 503 |
| GET | `/testbeds` | user | 200 (propios; admin ve todos con `?all=true`) |
| GET | `/testbeds/{id}` | owner/admin | 200, 403, 404 |
| GET | `/testbeds/{id}/connection-info` | owner/admin | 200, 403, 404, 409 (si no ACTIVE) |
| DELETE | `/testbeds/{id}` | owner/admin | 202, 403, 404, 409 |

El límite de testbeds por usuario se rechaza con `409 USER_QUOTA_EXCEEDED`; el control de admisión por capacidad (7.4), con `409 INSUFFICIENT_CLUSTER_CAPACITY`; el agotamiento del pool de IPs, con `409 IP_POOL_EXHAUSTED`. El orden en que se evalúan está en 2.1.

`POST /testbeds` — request:

```json
{
  "name": "lab-sesion-3",
  "template_id": 1,
  "flavor_id": "small",
  "network_config": {
    "mcc": "716", "mnc": "01", "tac": 1,
    "slices": [{"sst": 1, "sd": "000001"}],
    "dnn": "internet",
    "ue_subnet": "10.45.0.0/16",
    "allowed_ran_cidr": "192.168.1.0/24",
    "subscribers": [
      {"imsi": "716010000000001",
       "k": "465B5CE8B199B49FAA5F0A2EE238A6BC",
       "opc": "E8ED289DEBA952E4283B54E88E6183CA"}
    ]
  }
}
```

Validaciones Pydantic: `mcc` 3 dígitos, `mnc` 2–3 dígitos, `imsi` = mcc+mnc+msin y longitud 15 (sin duplicados), `k`/`opc` hex de 32 chars **opcionales en pareja** (se envían las dos o ninguna; solo una → `422`), máximo 10 subscribers, `name` regex `^[a-z0-9-]{3,30}$` único por usuario (la unicidad incluye los testbeds ya eliminados: un nombre no se reutiliza, ver 5). `ue_subnet` puede repetirse entre testbeds simultáneos: cada UPF enmascara su propia subred.

`allowed_ran_cidr` es opcional: acota en NP-4 desde qué origen se acepta tráfico NGAP/GTP-U hacia este testbed (mitigación parcial de L1, sección 12). El formato y los bits de host (debe ser una dirección de red) se validan en el schema (`422`); que **no se solape con `POD_CIDR` ni `SERVICE_CIDR`** se valida en el servicio (`422 INVALID_NETWORK_CONFIG`), igual que `ue_subnet`: si se solapara, NP-4 admitiría como "RAN" a pods de otros testbeds (7.2). Sin valor enviado, el motor usa `RAN_DEFAULT_CIDR`, que se resuelve al desplegar y **no se persiste**: el GET devuelve lo que envió el usuario. El valor es **inmutable** tras crear el testbed: los flujos ya establecidos sobreviven a un cambio de política (L14), así que cambiarlo en caliente no cortaría a un gNB ya conectado.

**Claves K/OPc opcionales (usabilidad).** Un estudiante sin conocimiento de 5G-AKA puede omitir `k` y `opc`: el motor genera para ese suscriptor un par aleatorio (128 bits cada uno, `secrets.token_hex(16)` en mayúsculas; OPc directamente, sin OP) y lo devuelve **una única vez** en la respuesta `202`. Se descarta usar claves por defecto fijas: serían iguales en todos los testbeds (en la práctica, las públicas de los ejemplos de UERANSIM) y cualquiera que conociera un IMSI podría registrar un UE en un testbed ajeno; generar claves cuesta lo mismo y conserva credenciales propias por testbed. Quien ya domina el procedimiento envía sus propias claves, que no se repiten en la respuesta.

Response `202`:

```json
{
  "id": "e7b1...uuid", "name": "lab-sesion-3", "state": "PENDING",
  "namespace": "tb-4-e7b1a2c3", "template_id": 1, "flavor_id": "small",
  "created_at": "2026-07-06T15:00:00Z",
  "subscribers": [
    {"imsi": "716010000000002", "k": "<32 hex generados>", "opc": "<32 hex generados>", "generated": true}
  ],
  "links": {"self": "/testbeds/e7b1...", "connection_info": "/testbeds/e7b1.../connection-info"}
}
```

`subscribers` en la respuesta lista solo los suscriptores cuyas claves generó el motor (vacío si el usuario envió todas). Es la única vez que la API muestra claves: no se guardan en la DB del motor, y ni `GET /testbeds/{id}` ni `connection-info` pueden volver a mostrarlas. Si el usuario las pierde, elimina y vuelve a crear el testbed (mismo patrón que los tokens de API que se muestran una sola vez).

`GET /testbeds/{id}` response `200` (ACTIVE):

```json
{
  "id": "...", "name": "...", "state": "ACTIVE", "state_reason": null,
  "health": "HEALTHY", "unhealthy_pods": [],
  "external_ip": "192.168.1.60",
  "namespace": "tb-4-e7b1a2c3", "flavor_id": "small", "template_id": 1,
  "network_config": { "...": "eco de lo enviado, sin claves K/OPc" },
  "created_at": "...", "updated_at": "...",
  "pods": [
    {"name": "core-amf-7d9f...", "cnf": "amf", "phase": "Running", "ready": true, "pod_ip": "10.42.0.15"},
    {"name": "core-smf-5b2a...", "cnf": "smf", "phase": "Running", "ready": true, "pod_ip": "10.42.0.17"},
    {"name": "core-upf-9c1e...", "cnf": "upf", "phase": "Running", "ready": true, "pod_ip": "10.42.0.19"},
    {"name": "core-subscribers-9xrtt", "cnf": "subscribers", "kind": "job", "phase": "Succeeded", "ready": false, "pod_ip": null}
  ],
  "services": [
    {"cnf": "amf", "cluster_ip": "10.43.12.4",
     "ports": [{"name": "sbi",  "port": 7777,  "protocol": "TCP"},
               {"name": "ngap", "port": 38412, "protocol": "SCTP"}]},
    {"cnf": "smf", "cluster_ip": "10.43.9.11",
     "ports": [{"name": "sbi",  "port": 7777, "protocol": "TCP"},
               {"name": "pfcp", "port": 8805, "protocol": "UDP"}]},
    {"cnf": "upf", "cluster_ip": "None",
     "ports": [{"name": "pfcp", "port": 8805, "protocol": "UDP"}]},
    {"cnf": "upf", "cluster_ip": "10.43.8.20",
     "ports": [{"name": "gtpu", "port": 2152, "protocol": "UDP", "node_port": null}]}
  ]
}
```

(Ejemplo abreviado, en modo `dedicated-ip`. Cada pod lleva `kind: "cnf" | "job"`; los pods de los Jobs hook aparecen como `job` en `Succeeded`. El Service PFCP del UPF es headless —`cluster_ip: "None"`—: el SMF habla directamente con la IP del pod, ver 4.2.1 paso 3. `external_ip` es la IP dedicada del testbed, o la IP del nodo en modo `hostport`; `health` y `unhealthy_pods` se describen en 7.5.)

**Mapa interno del testbed (propósito educativo).** Los campos `pod_ip`, `cnf` y el array `services` conforman un mapa de topología interna que permite al usuario interpretar capturas de tráfico: mapear cada IP observada en una traza a su CNF y reconstruir flujos como el establecimiento de sesión PDU (NGAP→AMF por N2, SBI/HTTP2 puerto 7777 entre AMF↔SMF↔AUSF↔UDM vía NRF, PFCP/8805 SMF→UPF por N4, GTP-U/2152 por N3). Implementación: NO se persiste nada — las IPs de pod cambian en cada reinicio; el mapa se construye en vivo en cada GET combinando `get_pods_status(ns)` y `get_services(ns)` (el rol `cnf` se infiere del label estándar `app.kubernetes.io/name` del chart). Costo: una llamada adicional a la API de K8s por GET. **Alcance documentado:** estas IPs internas solo son observables en capturas realizadas DENTRO del clúster (ej. `kubectl debug`/tcpdump sobre un pod del propio namespace, o sobre la interfaz CNI del nodo); desde el exterior (lado del emulador RAN) solo es visible la IP externa del testbed — los CNFs internos son invisibles por diseño y por las NetworkPolicies. La documentación de usuario debe indicar explícitamente que las trazas de tráfico inter-CNF deben capturarse internamente.

`GET /testbeds/{id}/connection-info` — todo lo que el emulador RAN (UERANSIM gNB/UE) necesita para conectarse:

```json
{
  "amf_ngap": {"host": "<IP_externa_testbed>", "port": 38412, "protocol": "SCTP"},
  "upf_gtpu": {"host": "<IP_externa_testbed>", "port": 2152, "protocol": "UDP"},
  "plmn": {"mcc": "716", "mnc": "01"}, "tac": 1,
  "slices": [{"sst": 1, "sd": "000001"}], "dnn": "internet",
  "subscribers": [{"imsi": "716010000000001"}]
}
```

En modo `dedicated-ip` (solución completa) ambos planos comparten la IP externa dedicada del testbed en puertos estándar; en modo `hostport` (MVP) el host es la IP del nodo y el puerto NGAP es el NodePort 30412. Racional en 4.4 — el puerto GTP-U nunca es negociable: el gNB recibe la dirección del UPF en el F-TEID (solo IP, puerto estándar UDP/2152).

**Advertencia documentada sobre claves K/OPc:** el `connection-info` retorna solo IMSIs. Las claves K/OPc existen únicamente **dentro del namespace del testbed** —en su MongoDB (las consumen UDM/UDR/AUSF para 5G-AKA), en el Secret que el chart monta en el Job de suscriptores y en el registro del release que Helm guarda como Secret del namespace— y desaparecen con él al eliminar el testbed. El motor NO las almacena en su base de datos y solo las muestra una vez, en el `202`, cuando las generó él. La documentación de la API debe indicar explícitamente al usuario: *"conserva las claves K/OPc (las tuyas o las que te devolvió la creación del testbed) — deberás configurarlas idénticas en tu UE (ue.yaml de UERANSIM, o ue.conf de srsUE); el motor no puede volver a mostrártelas"*.

`DELETE /testbeds/{id}` → `202 {"id", "state": "DELETING"}`; `409 INVALID_STATE_TRANSITION` si ya está `DELETING`/`TERMINATED` o aún `PENDING`/`CREATING` (regla simple del prototipo: no se cancela un despliegue en curso; se espera a ACTIVE/ERROR). La semántica de `TERMINATED` está en 2.3.

Endpoint operativo: `GET /healthz` → verifica DB y `K8sClient.ping()`.

---

## 4. Mecanismo de Orquestación (Helm + parametrización dinámica)

### 4.1 Modelo conceptual: Plantilla × Flavor × NetworkConfig → Release

Un despliegue es la combinación de tres insumos independientes:

```
   PLANTILLA (qué CNFs)       FLAVOR (cuánto recurso)      NETWORK_CONFIG (identidad de red)
   Helm chart pre-armado      ResourceQuota namespace      MCC/MNC/TAC/slice/DNN/subs/RAN
   registrado por admin       (total del core, no por CNF)  provisto por el usuario
          │                            │                             │
          └──────────────┬─────────────┘                             │
                         ▼                                           ▼
             helm install (release por testbed) ◀── values.yaml ◀── ValuesBuilder
                         ▲
             ResourceQuota + LimitRange (isolation, 7.1) ◀── flavor
```

- **Plantillas = charts pre-armados.** El motor NO genera ni compone charts. Un administrador empaqueta variantes de Open5GS (ej. `core-completo`, `core-minimo` con AMF/SMF/UPF/NRF/UDM/UDR/AUSF vs. subconjuntos) y las registra vía `POST /templates`. Añadir una arquitectura nueva = registrar otro tgz; cero cambios de código. La composición dinámica de charts queda explícitamente como trabajo futuro.
- **Flavor = ResourceQuota sobre el TOTAL del namespace.** Deliberadamente no hay asignación granular por CNF: (a) las plantillas varían en qué CNFs contienen, (b) la granularidad no aporta al objetivo de viabilidad. Los `requests/limits` por pod vienen de los defaults del propio chart (valores pequeños fijos); la quota acota la suma. El flavor no se traduce a values: llega al clúster solo como ResourceQuota.

### 4.2 Contrato de la plantilla (interfaz chart ↔ motor)

Para que el motor sea agnóstico a la plantilla, todo chart registrado DEBE aceptar este conjunto de values. La especificación completa —tipos y formatos, validaciones con sus mensajes de error, obligaciones de la plantilla y del motor, y versionado— está en `docs/template-contract.md` (**contrato v1.1**; los values son los mismos de v1.0). Plantilla de referencia que lo implementa: `open5gs-core-full` 1.1.0 (Open5GS 2.7.5); la 1.0.0 del MVP solo es válida en modo `hostport`.

```yaml
# values inyectados por el motor en cada despliegue (contrato v1.1)
global:                          # Helm propaga "global" a todos los subcharts (todas las NFs)
  plmn: {mcc: "716", mnc: "01"}  # strings ("01" ≠ 1)
  tac: 1
  slices: [{sst: 1, sd: "000001"}]
  dnn: "internet"
  ueSubnet: "10.45.0.0/16"       # dirección de RED; gateway = primera IP (10.45.0.1)
  exposure:
    mode: "hostport"             # "hostport" (MVP, 1 testbed por nodo) | "dedicated-ip" (MetalLB, F4)
    address: "192.168.1.60"      # OBLIGATORIA. IP externa del testbed: IP del nodo (hostport) o IP del pool MetalLB (dedicated-ip)
                                 #   SIEMPRE termina en gtpu.advertise del UPF (F-TEID anunciado al gNB)
    ngapNodePort: 30412          # SOLO hostport: nodePort SCTP del Service NGAP del AMF
                                 #   en dedicated-ip el NGAP va por la misma IP en el puerto estándar 38412
                                 #   y el motor no envía esta clave
subscribers:                     # en la RAÍZ: lo consume solo el Job post-install del chart
  - {imsi: "716010000000001", k: "...", opc: "..."}
  #   opcionales por suscriptor (extensión del chart; la API no los envía):
  #   slice: {sst, sd}  -> por defecto global.slices[0];  dnn -> debe coincidir con global.dnn
```

Decisiones de diseño del contrato:

- **`exposure` vive bajo `global`.** El AMF y el UPF son subcharts del umbrella y Helm solo propaga `global` a los subcharts; con `exposure` en la raíz, ninguna NF la vería. `subscribers[]`, en cambio, queda en la raíz a propósito: así las claves K/OPc no se propagan a los values de ninguna NF.
- **La plantilla valida el contrato antes de crear recursos.** Dos niveles: `values.schema.json` (tipos, formatos, rangos, campos desconocidos) y `templates/validate.yaml` (reglas entre campos: IMSI con prefijo mcc+mnc y sin duplicados, `ueSubnet` como dirección de red y sin solaparse con `POD_CIDR`/`SERVICE_CIDR`, slice del suscriptor ofrecido en `global.slices`, `exposure.address` obligatoria). Un values inválido hace fallar `helm upgrade --install` con un mensaje explícito → `ERROR` con `state_reason`, sin recursos creados. La API sigue validando con Pydantic (`422`); la del chart es la segunda barrera y cubre las reglas propias de la plantilla.
- **Conformidad al registrar una plantilla = `helm lint -f <values>` + `helm template -f <values>`, en ambos modos de exposición.** `helm lint` degrada los `fail()` de las plantillas a `[INFO]` (lint mode), por lo que por sí solo no detecta un values inválido. El seed y `POST /templates` (3.2) ejecutan ambos con los values de ejemplo del contrato, y exigen la anotación `contract` con versión mayor 1.
- **Aprovisionamiento de subscribers dentro del chart.** Job hook `post-install`/`post-upgrade` contra el MongoDB del propio testbed; el motor solo pasa la lista en values y nunca habla con MongoDB. Método por defecto **batch**: una sola sesión `mongosh` que escribe documentos idénticos a los de `open5gs-dbctl` 0.10.3 (verificado campo a campo); `dbctl` (un proceso por operación) queda como alternativa (`subscribersJob.method`). Motivo: cada arranque de `mongosh` (Node.js) es costoso y `dbctl` lanza 2N+1 procesos; batch lanza uno, por lo que su costo es prácticamente independiente del número de suscriptores (medición en `docs/experimento-aprovisionamiento.md`). El Job es idempotente (borra e inserta cada IMSI) y verifica al final que cada IMSI exista exactamente una vez. K/OPc viajan en un Secret montado como archivo (nunca en args/env del Pod) y persisten únicamente en el MongoDB del testbed.
- **`helm --wait` termina con el core listo para registrar UEs.** Además de las probes, un segundo hook (`core-ready`, peso posterior al de subscribers) exige que AMF, AUSF, BSF, NSSF, PCF, SCP, SMF, UDM y UDR estén registrados en el NRF. Consecuencia para el motor: los pods de ambos Jobs terminan en `Succeeded` (no `Ready`) y la verificación posterior de pods debe aceptarlos.
- **Connection-info determinista desde los values:** NGAP en `address:ngapNodePort/SCTP` (hostport) o `address:38412/SCTP` (dedicated-ip); GTP-U siempre en `address:2152/UDP`.
- **Lo que el aislamiento del motor exige a la plantilla (contrato v1.1, P10–P12).** El motor es agnóstico al contenido del chart, pero sus NetworkPolicies dependen de tres garantías: el pod que cursa el tráfico N6 lleva la etiqueta `app.kubernetes.io/name: upf` (selector de NP-5, 7.2); en `dedicated-ip` la exposición preserva la IP de origen del cliente (NP-4 filtra por ella); y en `dedicated-ip` la plantilla no ocupa puertos del nodo (condición para la concurrencia de testbeds).

### 4.2.1 Adaptación del chart base al contrato (tarea explícita de la Fase 1)

El motor es agnóstico a la plantilla, pero eso presupone un chart que consuma el contrato — y ningún chart público de Open5GS lo cumple tal cual. La adaptación es una tarea de primera clase del MVP y concentra la mayor parte del conocimiento 5G del proyecto. Plantilla de referencia: `open5gs-core-full` (1.0.0 en el MVP; 1.1.0 desde F4, que corrige el modo `dedicated-ip`).

1. **Punto de partida:** fork de Gradiant/5g-charts fijado al commit `3f998fb` (chart `open5gs` 2.3.8), reempaquetado como umbrella propio con subcharts vendorizados. 11 NFs (NRF, SCP, AMF, AUSF, UDM, UDR, PCF, NSSF, BSF, SMF, UPF) + MongoDB; fuera SEPP, WebUI y los componentes 4G. Se conserva el SCP (modelo C, el camino probado upstream). Imágenes fijadas: `gradiant/open5gs:2.7.5`, `gradiant/open5gs-dbctl:0.10.3`, `library/mongo:6.0`. `bitnami/common` 2.31.10 vendorizado una sola vez; `bitnami/mongodb` se sustituye por un MongoDB propio mínimo (solo lo usan UDR y PCF).
2. **Configuración de red templatizada:** una librería interna (`charts/o5gs-contract`) traduce `global.*` a las listas de configuración de AMF (`guami`, `tai`, `plmn_support`), NRF, NSSF (un `nsi` por slice), SMF y UPF (`session`). Se mantiene la decisión cerrada: el chart se adapta al motor; `ValuesBuilder` no acumula traducciones por chart.
3. **Exposición según `global.exposure.mode`:** `hostport` (MVP) — Service NGAP del AMF tipo NodePort/SCTP con `nodePort: ngapNodePort` y `externalTrafficPolicy: Local`, y `hostPort: 2152` en el pod UPF con `hostIP: address` (para que el DNAT del hostPort no capture el tráfico de bajada hacia un gNB que corra en el mismo nodo); `dedicated-ip` (F4) — dos Services LoadBalancer (AMF SCTP/38412 y UPF UDP/2152) que piden `address` a MetalLB **solo por anotación** (`metallb.io/loadBalancerIPs`), con `metallb.io/allow-shared-ip`, `allocateLoadBalancerNodePorts: false` y `externalTrafficPolicy: Local` — OBLIGATORIO: con `Cluster`, kube-proxy hace SNAT a la IP del nodo y NP-4 deja de filtrar (verificado en clúster). **Ambos Services llevan un selector idéntico** (`app.kubernetes.io/instance` + `o5gs-contract/exposed: "true"`, etiqueta común en los pods AMF y UPF) y `targetPort` por nombre (`ngap`, `gtpu`), de modo que cada puerto entrega solo al pod que lo declara. Dos restricciones de MetalLB, verificadas en clúster con v0.14.9, obligan a esta forma: (a) con `Local` solo comparte una IP entre Services que seleccionan los mismos pods —con un selector por CNF, el segundo Service queda sin IP—; (b) rechaza el Service que pide la IP a la vez por anotación y por `spec.loadBalancerIP`. En este modo no se usa `hostPort` ni NodePort, por lo que varios testbeds conviven en un nodo. En AMBOS modos `address` termina en `gtpu.advertise` del UPF: sin esto el UPF anuncia su IP de pod (10.42.x.x) en el F-TEID y el gNB externo jamás lo alcanza. **Service PFCP del UPF headless:** el Service PFCP del UPF debe ser *headless*. PFCP es bidireccional con el puerto 8805 en ambos extremos; a través del DNAT de un ClusterIP, los heartbeats que inicia el UPF chocan en conntrack con la tupla de respuesta y la asociación SMF↔UPF se cae y rehace en bucle. Con headless el SMF habla directamente con la IP del pod; el SMF lleva un initContainer que espera a que el nombre resuelva, porque Open5GS aborta (`ogs_assert`) si no lo resuelve al arrancar. Consecuencia: el SMF resuelve la dirección del UPF una sola vez (L10).
4. **Privilegios y NAT del UPF (plano de usuario N6), con privilegio mínimo:** todo lo privilegiado se concentra en un initContainer `tun-create`, que crea `ogstun` con dueño uid 999, le asigna el gateway de `ueSubnet`, aplica `iptables -t nat -A POSTROUTING -s <ueSubnet> -j MASQUERADE` (idempotente) y activa `ip_forward` (Calico lo deja en 0 dentro de los pods). El contenedor principal `open5gs-upfd` corre como uid 999 sin capabilities: como dueño de la interfaz TUN puede usarla sin `NET_ADMIN`. `/dev/net/tun` se monta por hostPath (requiere un runtime que permita ese dispositivo a contenedores no privilegiados, como runc ≥ 1.2). Sin el MASQUERADE y el forwarding, el registro y la sesión PDU funcionan pero el ping por el túnel falla silenciosamente.
5. **Job de subscribers:** `templates/subscribers-job.yaml`, hook `post-install`/`post-upgrade`, imagen `gradiant/open5gs-dbctl:0.10.3` (trae `open5gs-dbctl` y `mongosh` 2.4.2), initContainer que espera a MongoDB por TCP, método batch por defecto (ver 4.2). Contenedor no root, `readOnlyRootFilesystem`.
6. **Requests/limits:** declarados en TODOS los contenedores, incluidos initContainers y Jobs (requisito de la ResourceQuota de F4). Suma por testbed: requests 500m CPU / 1088 MiB, limits 2000m / 3456 MiB ≤ flavor `small`. Los requests son deliberadamente holgados frente al consumo en reposo porque el arranque (registro de NFs, Job de suscriptores) es la fase de mayor consumo.
7. **Probes:** `startupProbe` + liveness/readiness sin retardos iniciales fijos. Plano de control: `tcpSocket` al SBI 7777. UPF: `exec` que comprueba con `ss` que estén abiertos PFCP 8805 y GTP-U 2152 (en lugar de `pgrep`, que no detecta un proceso vivo sin sockets). MongoDB: solo TCP 27017 — una probe con `mongosh` resultó inviable bajo el límite de CPU (≈14 s de CPU por arranque de Node.js; MongoDB nunca llegaba a Ready). Readiness de servicio: hook `core-ready` (4.2). Detalle de parámetros en la sección 7.5.
8. **Validación aislada del chart (gate de F1):** antes de integrar con el motor, el chart se despliega manualmente (`helm install -f valores-prueba.yaml`) y debe pasar dos gates (`tests/chart/`): (a) instalación — pods Ready, Jobs hook completados, asociación PFCP estable, suscriptores presentes en MongoDB, UPF sin capabilities; (b) plano de usuario con UERANSIM configurado solo con la connection-info — NG Setup por la exposición, registro 5G-AKA, sesión PDU con IP en `ueSubnet` y ping por el túnel (N3/N6). Resultados y evidencia: `docs/validacion-mvp.md`. Recién entonces el motor tiene algo que orquestar.

### 4.3 Estructura de código de la capa de orquestación

```
app/orchestration/
├── helm_client.py      # subprocess sobre `helm` v3
│     install(release, chart_path, ns, values: dict, timeout=600)
│         → escribe values a tempfile → helm upgrade --install
│           <release> <chart_path> -n <ns> -f <tmp> --wait --timeout 10m
│         → captura stdout/stderr; raise HelmError(stderr) si rc != 0
│     uninstall(release, ns)        # --ignore-not-found semántico (tolera rc de "not found")
│     status(release, ns) -> str | None   # helm status -o json → info.status; "not found" → None
│     lint(chart_path, values_file) / template(chart_path, values_file)  # ambos al registrar
│     show_chart(chart_path) -> dict(name, version)
│     # toda invocación: env KUBECONFIG=Settings.KUBECONFIG_PATH; salida UTF-8; timeout HELM_TIMEOUT+60
├── k8s_client.py       # kubernetes-client oficial, config desde kubeconfig
│     create_namespace(name, labels)          # labels: owner-id, testbed-id, managed-by
│     delete_namespace(name)                   # idempotente (404 → ok)
│     apply_resource_quota(ns, quota: V1ResourceQuota)          # create → 409 → replace
│     apply_limit_range(ns, lr: V1LimitRange)                   # create → 409 → replace
│     apply_network_policies(ns, policies: list[V1NetworkPolicy])  # create → 409 → replace
│     get_pods_status(ns) -> list[PodStatus]   # incluye pod_ip, label cnf, kind, ready, restart_count
│     get_services(ns) -> list[ServiceInfo]    # cluster_ip, puertos, node_port (mapa interno)
│     get_services_without_external_ip(ns) -> list[str]   # diagnóstico del state_reason (2.1)
│     get_cluster_allocatable() -> (cpu, mem)  # suma de allocatable de nodos (admisión, 7.4)
│     namespace_exists(name) -> bool ; ping() -> bool
│     # errores: ClusterUnavailable (transporte, 5xx, kubeconfig ilegible) · NamespaceNotFound (404)
├── values_builder.py   # función pura → dict EXACTO del contrato v1.1 (global.*, global.exposure.*, subscribers)
├── isolation.py        # funciones puras: build_resource_quota, build_limit_range, build_network_policies (sección 7)
├── endpoints.py        # IPAllocator (sección 4.4)
├── fsm.py              # estados, transiciones válidas, guard central, evento por transición
└── service.py          # OrchestrationService: deploy_testbed(), delete_testbed(), reconcile(); DEPLOY_SEMAPHORE
```

Constantes de aislamiento (`persistentvolumeclaims`, `requests.storage`, defaults del LimitRange) viven como constantes de módulo en `isolation.py`; los valores que dependen del entorno (`POD_CIDR`, `SERVICE_CIDR`, `NODE_IP`, `RAN_DEFAULT_CIDR`) llegan como argumentos desde `Settings`.

Naming determinista: `namespace = f"tb-{user_id}-{testbed_uuid[:8]}"`, `release = "core"` (único por namespace, por lo que no colisiona). Toda operación destructiva filtra por el label `managed-by=5g-orchestrator` como guardarraíl.

### 4.4 Exposición al exterior y asignación de endpoints

El gNB emulado (UERANSIM/srsRAN) corre FUERA del core del testbed → el AMF (NGAP, SCTP/38412) y el UPF (GTP-U, UDP/2152) deben ser alcanzables desde la red de la RAN. Restricción estructural del plano de usuario: el puerto GTP-U NO es configurable por el operador del gNB — el gNB recibe la dirección del UPF dinámicamente en el F-TEID (PDU Session Resource Setup), que transporta solo IP; el puerto está fijado por estándar en UDP/2152. Consecuencia: **cada testbed concurrente necesita una IP externa dedicada**.

Decisión (simplificada): **una sola IP externa por testbed para AMBOS planos**, en puertos estándar:

| Fase | Mecanismo | Racional |
|---|---|---|
| MVP (1 testbed) | modo `hostport`: NGAP por NodePort fijo 30412 + `hostPort: 2152` en el pod UPF; `exposure.address` = IP del nodo | Cero dependencias; válido porque solo existe un testbed a la vez |
| Solución completa (F4) | modo `dedicated-ip`: **MetalLB modo L2** con pool de IPs (`EXTERNAL_IP_POOL`, ej. `192.168.1.60-192.168.1.79`); dos Services LoadBalancer (NGAP 38412 + GTP-U 2152) comparten la IP del testbed vía `metallb.io/allow-shared-ip`, con **selector idéntico** (condición de MetalLB para compartir IP bajo `Local`; el reparto por CNF lo hace el `targetPort` por nombre, 4.2.1 paso 3) y `externalTrafficPolicy: Local` (preserva la IP de origen — requisito para que NP-4 evalúe al cliente real y no al nodo SNAT). K3s se arranca con `--disable servicelb` para no competir con MetalLB | Un único mecanismo de exposición, puertos estándar (el `connection-info` se reduce a una IP), y desaparece la gestión de rangos de NodePort |

Alternativa evaluada y **descartada**: Multus/macvlan (IP por pod en interfaz secundaria). Motivo: el tráfico por la interfaz secundaria pasa por fuera del CNI principal y por tanto NO es gobernado por las NetworkPolicies — rompería el argumento central de aislamiento de la tesis (sección 7). MetalLB mantiene todo el tráfico dentro del datapath del CNI.

`IPAllocator` (`endpoints.py`): asigna la menor IP libre del pool consultando los testbeds con `state ≠ TERMINATED` (un testbed en `ERROR` conserva su IP hasta borrarse, igual que su cupo y su capacidad: regla única de conteo, 7.4); se persiste en `testbeds.external_ip` dentro de la misma transacción de creación, bajo el lock de creación (6.1), con el índice UNIQUE parcial como segunda línea de defensa (`IntegrityError` → `409 IP_POOL_CONFLICT`, nunca `500`). Pool agotado → `409 IP_POOL_EXHAUSTED`. Liberación al pasar a `TERMINATED`. Capacidad: ~20 IPs — por encima de lo que el hardware del laboratorio sostiene. En modo `hostport` retorna la IP del nodo sin consumir pool (el índice único limita entonces a 1 testbed activo, coherente con el MVP). `EXTERNAL_IP_POOL` debe estar contenido en el pool de direcciones de MetalLB: el motor decide qué IP usa cada testbed y la plantilla la solicita a MetalLB; una IP fuera de ese pool deja el Service sin dirección externa y el despliegue termina en `ERROR` al agotar el timeout de Helm (con el `state_reason` de 2.1).

**Papel de `NODE_IP` según el modo:** en `hostport` es la dirección de exposición; en `dedicated-ip` ya no expone nada y es la dirección que NP-5 excluye (7.2).

---

## 5. Modelo de Datos y Persistencia

Motor: **SQLite** (archivo local, WAL habilitado) con SQLAlchemy 2.x. Justificación: un solo proceso escritor (la API), volumen ínfimo, cero operación. La URL de conexión es config de entorno → migración a PostgreSQL sin cambio de código si algún día hay múltiples réplicas. Migraciones con Alembic desde el día 1 (barato y evita dolores).

```
users
  id            INTEGER PK
  email         TEXT UNIQUE NOT NULL       -- normalizado a minúsculas
  password_hash TEXT NOT NULL              -- Argon2id (pwdlib)
  role          TEXT NOT NULL DEFAULT 'student'   -- 'student' | 'admin'
  created_at    DATETIME NOT NULL

templates
  id          INTEGER PK
  name        TEXT NOT NULL                -- nombre de catálogo (^[a-z0-9-]{3,40}$)
  version     TEXT NOT NULL                -- extraída con helm show chart
  chart_path  TEXT NOT NULL                -- ./charts/<name>-<version>.tgz
  description TEXT
  cnf_list    TEXT                         -- informativo, CSV
  is_active   BOOLEAN NOT NULL DEFAULT 1
  created_by  INTEGER FK->users.id
  created_at  DATETIME NOT NULL
  UNIQUE(name, version)

flavors
  id        TEXT PK                        -- 'small' | 'medium' | ...
  cpu       TEXT NOT NULL                  -- '2'  (formato K8s)
  memory    TEXT NOT NULL                  -- '4Gi'
  max_pods  INTEGER NOT NULL
  is_active BOOLEAN NOT NULL DEFAULT 1

testbeds
  id             TEXT PK                   -- UUID4
  user_id        INTEGER FK->users.id NOT NULL
  template_id    INTEGER FK->templates.id NOT NULL
  flavor_id      TEXT FK->flavors.id NOT NULL
  name           TEXT NOT NULL             -- UNIQUE(user_id, name)
  namespace      TEXT UNIQUE NOT NULL
  helm_release   TEXT NOT NULL DEFAULT 'core'
  state          TEXT NOT NULL             -- FSM (sección 6.2)
  state_reason   TEXT                      -- detalle de error, truncado a 1000 chars
  network_config TEXT NOT NULL             -- JSON serializado (sin K/OPc: ver nota)
  external_ip    TEXT                      -- IP externa dedicada (pool MetalLB) o IP del nodo (modo hostport)
  created_at     DATETIME NOT NULL
  updated_at     DATETIME NOT NULL
  deleted_at     DATETIME                  -- soft delete (auditoría)

testbed_events                             -- traza de auditoría de la FSM
  id          INTEGER PK
  testbed_id  TEXT FK->testbeds.id NOT NULL
  from_state  TEXT                         -- NULL en el evento de creación (→ PENDING)
  to_state    TEXT NOT NULL
  detail      TEXT                         -- state_reason de la transición, si lo hay
  created_at  DATETIME NOT NULL

admission_rejections                       -- auditoría del control de admisión (sección 7.4)
  id          INTEGER PK
  user_id     INTEGER FK->users.id NOT NULL
  flavor_id   TEXT NOT NULL
  requested   TEXT NOT NULL                -- JSON {cpu, memory} del flavor solicitado
  available   TEXT NOT NULL                -- JSON snapshot de capacidad libre al rechazar
  created_at  DATETIME NOT NULL
```

Notas:
- `network_config` almacena la configuración **sin** las claves criptográficas K/OPc de los subscribers (solo IMSIs). Las claves viajan del request (o de la generación en `TestbedService`) → argumento en memoria de la tarea de despliegue → values de Helm (archivo temporal, borrado tras la llamada) → Job de subscribers → MongoDB del testbed, y dentro del clúster solo existen en el namespace del testbed (ver 3.3); NO se persisten en la DB del motor — decisión de privacidad alineada con la sección 1.5.2 de la tesis. Implicación de UX documentada en 3.3: el usuario debe conservar sus K/OPc (propias o generadas, estas últimas devueltas una sola vez en el `202`).
- Índice UNIQUE parcial sobre `external_ip` `WHERE state NOT IN ('TERMINATED')` como segunda línea de defensa tras el lock de creación (6.1); en modo `hostport` limita naturalmente a 1 testbed activo, coherente con el MVP.
- `UNIQUE(user_id, name)` incluye los testbeds `TERMINATED` (soft delete): un usuario no reutiliza el nombre de un testbed eliminado (`409 NAME_ALREADY_EXISTS`). Se acepta por simplicidad y porque conserva la trazabilidad del historial.
- `testbed_events` registra toda transición de la FSM en la misma transacción que la transición, incluida la creación (`from_state` nulo → `PENDING`): da la auditoría con timestamps que exige el diseño (3.4.2).

---

## 6. Concurrencia y Procesamiento Asíncrono

### 6.1 Diseño

- FastAPI con **BackgroundTasks** para `deploy` y `delete`. Las tareas son funciones `sync` ejecutadas en el threadpool de Starlette (correcto, porque `subprocess`+`kubernetes-client` son bloqueantes; no contaminan el event loop). Los endpoints que toman el lock de creación también son `def` síncronos, por la misma razón.
- **Restricción de topología impuesta, no solo asumida:** todo el diseño de concurrencia (semáforo, lock de creación, Reconciler, SQLite) presume UN solo proceso. Se impone: la documentación de despliegue fija `uvicorn --workers 1`, y el arranque aborta con un mensaje claro si `WORKERS`, `WEB_CONCURRENCY` o `UVICORN_WORKERS` valen distinto de 1, o si la línea de comandos lleva `--workers N` con N > 1. Con varios workers, cada uno falla al arrancar y uvicorn detiene el proceso padre con código de salida 0: la señal es el mensaje en el log, no el código.
- **Lock de creación** (`threading.Lock` global): serializa la sección crítica del `POST /testbeds` completa — *límite por usuario → nombre único → control de admisión (7.4) → asignación de IP externa (4.4) → INSERT* (2.1). Elimina de raíz las carreras TOCTOU del camino de creación: dos POST simultáneos eligiendo la misma IP libre, dos admisiones que en conjunto exceden la capacidad y dos solicitudes del mismo usuario que superan su límite. Costo: milisegundos por request más una lectura del allocatable del clúster, sin caché (7.4); los índices UNIQUE quedan como segunda línea de defensa. Decisión deliberada: serializar el camino de creación es trivialmente correcto y suficiente a escala de laboratorio.
- **Errores de integridad mapeados, nunca 500:** cualquier `IntegrityError` residual (nombre duplicado por carrera, IP duplicada) se captura y traduce a `409` con código específico (`NAME_ALREADY_EXISTS`, `IP_POOL_CONFLICT`).
- **Semáforo global de despliegues** (`threading.Semaphore(MAX_CONCURRENT_DEPLOYS=3)`, a nivel de módulo): protege al nodo K3s de una estampida de `helm install` simultáneos (arranque de ~12 pods cada uno). La tarea adquiere el semáforo **antes** de pasar a `CREATING`: mientras espera, el usuario ve `PENDING`. Un cambio de `MAX_CONCURRENT_DEPLOYS` requiere reiniciar el motor.
- **Backstop del subprocess:** además del `--timeout` de Helm (que cubre el despliegue), cada invocación usa `subprocess.run(..., timeout=HELM_TIMEOUT + 60)` — cubre el caso de un binario helm colgado contra el API server; el `TimeoutExpired` cae en el camino de ERROR ya diseñado.
- Cada tarea abre su **propia sesión de DB** (nunca reutiliza la de la request).
- La FSM (6.2) + transiciones persistidas hacen a las tareas seguras ante duplicación accidental: toda transición valida el estado previo en la misma transacción (optimistic guard: `UPDATE ... WHERE state = :expected`) y registra su evento en `testbed_events` solo si se aplicó.

### 6.2 Máquina de estados

```
                    ┌──────────┐   reinicio del motor (solo Reconciler)
        POST ──────▶│ PENDING  ├──────────────────────────────────┐
                    └────┬─────┘                                  │
     semáforo adquirido  │                                        │
                    ┌────▼─────┐   helm/K8s falla    ┌─────────┐  │
                    │ CREATING ├────────────────────▶│  ERROR  │◀─┘
                    └────┬─────┘  (rollback best-    └────┬────┘
            helm --wait ok│         effort previo)        │ DELETE
             pods Ready   │                               │
                    ┌────▼─────┐        DELETE       ┌────▼─────┐  uninstall+delete ns ┌────────────┐
                    │  ACTIVE  ├────────────────────▶│ DELETING ├─────────────────────▶│ TERMINATED │
                    └──────────┘                     └────┬─────┘                      └────────────┘
                                                          │ fallo al borrar
                                                          ▼
                                                       ERROR (reintentable con DELETE)
```

Transiciones válidas (guard central en `fsm.py`): `PENDING→{CREATING,ERROR}`, `CREATING→{ACTIVE,ERROR}`, `ACTIVE→DELETING`, `ERROR→DELETING`, `DELETING→{TERMINATED,ERROR}`. `PENDING→ERROR` solo la usa el Reconciler (6.3). Todo lo demás → `409 INVALID_STATE_TRANSITION`.

### 6.3 Reconciler (arranque)

Al iniciar la API, después de las validaciones de configuración y de la comprobación de proceso único (6.1), el Reconciler comprueba primero que el API de Kubernetes responde. **Si no responde, el motor no arranca y ningún testbed cambia de estado** (código de salida 3): un túnel o un clúster caído no debe llevar todos los testbeds a `ERROR`. Si responde, recorre `SELECT * FROM testbeds WHERE state IN ('PENDING','CREATING','DELETING')`:
- `PENDING` → rollback idempotente → `ERROR ("interrupted by restart")`. Nunca tocó el clúster, porque el semáforo se adquiere antes de pasar a `CREATING` (6.1).
- `CREATING`: si existe el namespace, `helm status == deployed` y los pods están listos (CNF Ready, Jobs hook en `Succeeded`) → `ACTIVE`; en cualquier otro caso → rollback (uninstall+delete ns) → `ERROR ("interrupted by restart")`. No se reintenta el despliegue automáticamente: las K/OPc vivían en memoria y se perdieron con el proceso; el usuario re-lanza.
- `DELETING`: re-ejecuta uninstall+delete ns (idempotente) → `TERMINATED`; si el borrado falla → `ERROR`, el mismo camino que un `DELETE` normal fallido (el usuario puede volver a borrar).
- `ACTIVE`, `ERROR` y `TERMINATED` no se tocan.

Si el API deja de responder a mitad del recorrido, el Reconciler se aborta: los testbeds ya resueltos quedan resueltos y el resto no se toca. Solo usa transiciones válidas de la FSM (6.2).

Esto acota el principal riesgo real de BackgroundTasks (pérdida de tareas al reiniciar el proceso) sin introducir un broker.

### 6.4 Análisis de umbral: BackgroundTasks vs. gestor de colas

| Dimensión | Zona segura BackgroundTasks | Señal para migrar a cola (Celery/RQ/ARQ) |
|---|---|---|
| Duración de tarea | minutos (I/O-bound: helm espera pods) | tareas CPU-bound o > ~30 min |
| Concurrencia | ≤ ~10 tareas simultáneas (threadpool default ≈ 40 hilos; el semáforo ya limita a 3 los despliegues) | decenas de tareas en paralelo sostenido |
| Volumen de usuarios | laboratorio: ~10–30 usuarios, ráfagas de ~5 despliegues (inicio de sesión de lab) | cientos de usuarios / SLA de encolado |
| Durabilidad | pérdida ante reinicio tolerable porque el Reconciler resincroniza y el usuario reintenta | tareas que NO pueden perderse ni repetirse, reintentos automáticos con backoff |
| Topología | 1 réplica de la API (nuestro caso: SQLite lo impone de todos modos) | ≥2 réplicas de la API (workers compartidos) |
| Operación | cero componentes extra | aparecen broker (Redis) + workers + monitoreo → +~500 MB RAM y complejidad operativa |

**Veredicto:** tanto el MVP como la solución completa del prototipo quedan **dentro** de la zona segura de BackgroundTasks: carga de laboratorio (≤ ~5 despliegues concurrentes, acotados a 3 por semáforo), tareas I/O-bound de minutos, una sola réplica, y tolerancia a reintento manual gracias al Reconciler. Migrar a Celery/RQ se documenta como evolución futura y se dispara solo si aparece alguna señal de la columna derecha (en particular: segunda réplica de la API o necesidad de reintentos automáticos persistentes). El diseño ya deja la costura preparada: las tareas son funciones `deploy_testbed(testbed_id, subscribers)` / `delete_testbed(testbed_id)` que reciben el ID y, en el despliegue, los suscriptores con sus claves en memoria (no se persisten). Con un broker, ese argumento viajaría por la cola: migrar exigiría cifrar el payload o un almacén efímero de secretos, a anotar junto a la evolución hacia Celery.

---

## 7. Aislamiento y Equidad de Recursos

Los objetos de aislamiento los construyen las funciones puras de `isolation.py` y los aplica el `K8sClient` ANTES del `helm install`, en el orden **namespace → ResourceQuota → LimitRange → NetworkPolicies → Helm** (la quota debe existir antes de crear pods). Un fallo en cualquiera de estos pasos lleva el testbed a `ERROR` con rollback sin invocar a Helm.

**Aplicación por modo de exposición:** ResourceQuota y LimitRange se aplican en **ambos** modos; NP-1…NP-5 se aplican **solo en `dedicated-ip`**. En `hostport` la RAN del MVP corre con IP de `POD_CIDR` y NP-5 (que excluye `POD_CIDR`) cortaría la bajada GTP-U iniciada por el UPF; además, con un solo testbed por nodo no hay otro testbed del que aislarse. `hostport` queda como modo del MVP: un testbed a la vez y sin aislamiento de red (L16).

### 7.1 ResourceQuota (equidad — derivada del flavor)

```yaml
apiVersion: v1
kind: ResourceQuota
metadata: {name: testbed-quota, namespace: tb-4-e7b1a2c3}
spec:
  hard:
    requests.cpu: "2"        # = flavor.cpu
    limits.cpu: "2"
    requests.memory: 4Gi     # = flavor.memory
    limits.memory: 4Gi
    pods: "15"               # = flavor.max_pods
    persistentvolumeclaims: "2"
    requests.storage: 5Gi    # acota la CREACIÓN de PVCs por testbed
---
apiVersion: v1
kind: LimitRange
metadata: {name: testbed-limits, namespace: tb-4-e7b1a2c3}
spec:
  limits:
  - type: Container
    defaultRequest: {cpu: 100m, memory: 128Mi}   # solicitud por defecto
    default:        {cpu: 250m, memory: 256Mi}   # límite por defecto
```

Nota operativa: con una ResourceQuota activa, todo pod del namespace debe declarar requests/limits → es parte del contrato de plantilla (4.2) que el chart los defina; el `LimitRange` es la red de seguridad para contenedores que no los declaren (la plantilla de referencia los declara en todos sus contenedores, incluidos initContainers y Jobs: suma por testbed 500m/1088Mi de requests y 2000m/3456Mi de limits, dentro del flavor `small`).

**Margen de `limits.cpu` en `small`:** la suma de límites de la plantilla iguala el `limits.cpu` del flavor durante los hooks del arranque y deja un margen pequeño en régimen. Cuando un pod se recrea (borrado o reprogramación), el pod que termina sigue contando en la quota hasta desaparecer, así que el de reemplazo puede ser rechazado con `exceeded quota` durante unos segundos y se admite solo cuando el anterior termina. Es un comportamiento documentado, no un bloqueo; un flavor con margen lo evita.

Limitación conocida (ver sección 12): el StorageClass `local-path` de K3s NO impone el tamaño solicitado del PVC — la quota limita cuántos y de qué tamaño *declarado* se crean, pero el consumo real de disco no se restringe; la mitigación es operativa (monitoreo de disco del nodo).

### 7.2 NetworkPolicies (aislamiento de tráfico, GTP-U incluido)

Modelo de denegación por defecto + cuatro aperturas mínimas, con nombres fijos y `policyTypes` explícito en las cinco. **Prerrequisito de CNI:** las políticas incluyen reglas SCTP y bloques ipBlock con `except`; el enforcement completo se garantiza con **Calico** como CNI (ver sección 9) — el controlador de NetworkPolicy embebido de K3s tiene soporte irregular de SCTP y no se asume. Calico las aplica a SCTP, UDP y TCP (verificado en clúster antes de construir el aislamiento, A4-6).

```yaml
# NP-1: default deny total (ingress+egress)
kind: NetworkPolicy
metadata: {name: default-deny, namespace: <ns>}
spec: {podSelector: {}, policyTypes: [Ingress, Egress]}
---
# NP-2: permitir todo el tráfico INTERNO del testbed (SBA + GTP intra-core)
kind: NetworkPolicy
metadata: {name: allow-intra-namespace, namespace: <ns>}
spec:
  podSelector: {}
  policyTypes: [Ingress, Egress]
  ingress: [{from: [{podSelector: {}}]}]
  egress:  [{to:   [{podSelector: {}}]}]
---
# NP-3: DNS hacia CoreDNS (kube-system); 53 es el targetPort real de CoreDNS
kind: NetworkPolicy
metadata: {name: allow-dns, namespace: <ns>}
spec:
  podSelector: {}
  policyTypes: [Egress]
  egress:
  - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}}]
    ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}]
---
# NP-4: ingreso EXTERNO del RAN hacia AMF/UPF — acotado al CIDR permitido
kind: NetworkPolicy
metadata: {name: allow-external-ran, namespace: <ns>}
spec:
  podSelector: {}            # simplificación prototipo; afinable a labels amf/upf
  policyTypes: [Ingress]
  ingress:
  - from:
    - ipBlock: {cidr: <ALLOWED_RAN_CIDR>}   # allowed_ran_cidr del testbed o RAN_DEFAULT_CIDR
    ports:
    - {protocol: SCTP, port: 38412}   # NGAP
    - {protocol: UDP,  port: 2152}    # GTP-U
---
# NP-5: egress del PLANO DE USUARIO (N6) — los UEs salen a internet vía el UPF
kind: NetworkPolicy
metadata: {name: allow-upf-n6-egress, namespace: <ns>}
spec:
  podSelector: {matchLabels: {app.kubernetes.io/name: upf}}
  policyTypes: [Egress]
  egress:
  - to:
    - ipBlock: {cidr: 0.0.0.0/0, except: [<POD_CIDR>, <SERVICE_CIDR>, <NODE_IP>/32]}
```

Efecto neto: (a) *entre testbeds* — cualquier pod del testbed de B intentando alcanzar pods de A (SBA, PFCP o GTP-U) es denegado por NP-1, pues no calza NP-2 (otro namespace) ni NP-4 (su origen es una IP de `POD_CIDR`, fuera del `ALLOWED_RAN_CIDR`); interferencia recíproca imposible por construcción. (b) *Plano de usuario* — NP-5 permite al UPF (y solo al UPF) cursar el tráfico N6 de los UEs hacia internet/laboratorio, manteniendo denegado el egress hacia pods y Services de otros namespaces y hacia el propio nodo. Sin NP-5, el default-deny rompería silenciosamente el criterio "ping a través del túnel". (c) *Camino N6 hacia la IP externa de otro testbed* — un UPF que intenta alcanzar la IP externa de otro testbed encuentra **dos barreras independientes**: NP-5 en origen (tras el DNAT de kube-proxy, el destino es una IP de `POD_CIDR`) y NP-4 en destino (el origen del UPF no está en el `allowed_ran_cidr` ajeno). `POD_CIDR`/`SERVICE_CIDR`/`NODE_IP`/`RAN_DEFAULT_CIDR` son parámetros de configuración del motor (defaults de K3s: `10.42.0.0/16`, `10.43.0.0/16`).

**Por qué NP-5 excluye `NODE_IP/32`:** sin esa exclusión, el UPF (y con él los UEs de un testbed, a través del MASQUERADE) alcanzaba servicios del propio nodo, entre ellos el API server de Kubernetes en 6443 (verificado en clúster). La exclusión cierra ese camino; la red del laboratorio no se excluye, porque es el destino legítimo del tráfico N6.

Condiciones de las que depende ese efecto:

- **`ALLOWED_RAN_CIDR` nunca se solapa con `POD_CIDR` ni `SERVICE_CIDR`.** El argumento (a) descansa en que el origen de un pod ajeno queda fuera del CIDR permitido; por eso la API rechaza con `422` un `allowed_ran_cidr` solapado y el motor no arranca con un `RAN_DEFAULT_CIDR` solapado (3.3, 9).
- **La RAN tiene IP fuera de `POD_CIDR` y fuera del netns del nodo.** NP-5 es además la única política que permite al UPF *iniciar* tráfico hacia fuera del namespace, incluido el GTP-U de bajada hacia el gNB; como excluye `POD_CIDR` y `NODE_IP`, un gNB con IP de pod o que corra en el netns del nodo solo recibiría respuestas a flujos que él abrió (L15). Con RAN externa se cumple siempre; si la RAN se emula como pods del clúster para validar, debe tomar sus IPs de un rango propio fuera de `POD_CIDR` (un IPPool de Calico, 9).
- **`externalTrafficPolicy: Local` en los Services expuestos** (4.2.1 paso 3): con `Cluster`, kube-proxy hace SNAT a la IP del nodo y NP-4 evaluaría al nodo en vez del cliente.

`ue_subnet` repetido entre testbeds simultáneos es inocuo: cada UPF enmascara su propia subred hacia N6 y las NetworkPolicies no dependen de ella.

El selector de NP-5 (`app.kubernetes.io/name: upf`) es una obligación de la plantilla (contrato v1.1, P10).

### 7.3 RBAC

Los usuarios finales jamás tocan la API de Kubernetes (toda interacción pasa por el motor). El motor corre con un kubeconfig/ServiceAccount con permisos acotados: CRUD de `namespaces`, `resourcequotas`, `limitranges`, `networkpolicies`, y lectura de `pods`, `services`, `events` y `nodes` — más lo que Helm requiera dentro de los namespaces `tb-*` (en el prototipo se acepta cluster-admin del kubeconfig local documentándolo como simplificación; el ServiceAccount fino queda como endurecimiento futuro).

### 7.4 Control de admisión por capacidad del clúster

Sin este control, una solicitud que no cabe en el clúster deja pods `Pending` hasta que `helm install --wait` agota su timeout (~10 min) → `ERROR` con rollback. Funciona como red de seguridad, pero es mala experiencia y consume recursos en un despliegue condenado. Se añade una verificación **síncrona previa** en `AdmissionService`, antes de crear la fila y encolar la tarea.

**Regla de admisión** (contabilidad por flavors declarados, no por uso real — determinista y coherente con la equidad de 7.1):

```
Σ (cpu, mem de flavors de testbeds con state ≠ TERMINATED, incluidos PENDING, CREATING y ERROR)
  + (cpu, mem del flavor solicitado)
  ≤  Capacidad_reservable
```

**Regla única de conteo:** admisión, límite por usuario (2.1) e IP externa (4.4) cuentan el mismo conjunto, `state ≠ TERMINATED`. Un testbed en `ERROR` ya no tiene recursos en el clúster tras su rollback, pero sigue contando hasta que su dueño lo borra: es conservador (no sobreadmite si un rollback quedó incompleto) y la liberación es la misma acción para los tres límites.

**Fuente de la capacidad:** consulta en vivo del *allocatable* agregado de los nodos (`K8sClient.get_cluster_allocatable()` — un `list_node`, suma de `status.allocatable.cpu/memory`) menos una reserva configurable para el sistema (`SYSTEM_RESERVE_CPU=2`, `SYSTEM_RESERVE_MEM=3Gi`, env vars). Ventajas sobre una capacidad estática en config: se adapta sola a single-node o multi-nodo, y no se desactualiza si el laboratorio cambia la VM. Es una llamada barata por `POST`, **sin caché**. La verificación se ejecuta DENTRO del lock de creación (6.1), después del límite por usuario y del nombre, lo que elimina la carrera de dos admisiones simultáneas que en conjunto exceden la capacidad; el timeout de Helm queda como control de segundo nivel solo para desalineaciones entre lo declarado y lo real. Si el allocatable no se puede leer, el `POST` responde `503 CLUSTER_UNAVAILABLE` sin auditar ni crear nada.

**Respuesta al usuario: rechazo inmediato, sin cola de espera.** `409 Conflict`:

```json
{"detail": "El clúster no tiene capacidad para un testbed 'small' en este momento. Reintenta más tarde o elimina un testbed propio.",
 "code": "INSUFFICIENT_CLUSTER_CAPACITY",
 "capacity": {"requested": {"cpu": "2", "memory": "4Gi"},
              "available": {"cpu": "0", "memory": "631Mi"}}}
```

`available` se expresa en notación de Kubernetes y se acota a 0 cuando la reserva supera lo libre.

Justificación del rechazo sobre la cola de espera: una cola implicaría scheduler propio, expiración de solicitudes, notificación al usuario cuando le toca, y política de prioridades — complejidad desproporcionada para demostrar el *concepto* de control de disponibilidad en un prototipo. El rechazo con capacidad disponible en el cuerpo le da al usuario información accionable, y las ráfagas cortas de un laboratorio ya las absorbe el par `PENDING` + semáforo (6.1). La cola de espera se anota como trabajo futuro junto al gestor de colas de 6.4.

**Auditoría en el modelo de datos:** el rechazo NO crea fila en `testbeds` (nada se aprovisiona). Queda trazado en `admission_rejections` (sección 5): la fila se confirma antes de responder, en una transacción propia, para que sobreviva al rechazo. Cierra el ciclo de auditoría (quién pidió, cuándo, y por qué no se admitió) y genera datos para el análisis de utilización. El timeout de Helm permanece como control de segundo nivel para desalineaciones residuales entre lo declarado y lo real (L4).

### 7.5 Disponibilidad del testbed: operacionalización simplificada del modelo A = ∏ A_pod

El Capítulo 2 (sección 2.3.2) formaliza la disponibilidad de una instancia como el producto de las disponibilidades de sus m pods críticos, maximizada mediante Liveness Probes. El prototipo **conserva ese modelo pero lo operacionaliza en versión binaria**: no estima A numéricamente (requeriría telemetría de uptime continua — excluida del alcance según la matriz de la Tabla 1.2: "consulta de estado básico" sí, "dashboard de métricas avanzadas" no), sino que (a) maximiza cada A_pod con probes que reinician contenedores degradados, y (b) expone la conjunción lógica de readiness como indicador de salud. Nota para el documento de tesis: la sección 2.3.2 puede mantenerse tal cual añadiendo una línea que indique que el prototipo implementa la versión operacional binaria del modelo.

**(a) Probes en el chart (tarea 4.2.1 paso 7):**

| CNFs | Probes | Parámetros | Justificación |
|---|---|---|---|
| Plano de control SBA (NRF, SCP, AMF, AUSF, UDM, UDR, PCF, NSSF, BSF, SMF) | `startupProbe` + `livenessProbe` + `readinessProbe`, todas `tcpSocket` al puerto SBI 7777 | startup: `periodSeconds 2` · `failureThreshold 60` (hasta 120 s) · liveness: `period 10` · `timeout 3` · `failureThreshold 3` · readiness: `period 5` · `timeout 2` · `failureThreshold 3` · sin `initialDelaySeconds` | Open5GS no expone endpoint HTTP de health → el socket SBI es el proxy más simple. La `startupProbe` sustituye al retardo fijo: mientras no pasa, liveness/readiness no se evalúan, así un arranque lento en hardware compartido no provoca reinicios y uno rápido no espera 30 s. `3 × 10 s` = 30 s de fallo sostenido antes de reiniciar (evita reinicios en cascada por contención de CPU) |
| UPF | las tres por `exec`: `ss -lun` debe mostrar PFCP 8805 **y** GTP-U 2152 | iguales al plano de control (`timeout 3`) | Sus interfaces son UDP, no sondeables por `tcpSocket`. Se descartó `pgrep open5gs-upfd`: no detecta un proceso vivo que no tiene abiertos sus sockets |
| MongoDB | las tres `tcpSocket` 27017 | startup: `period 2` · `failureThreshold 90` (hasta 180 s, primer arranque sobre PVC nuevo) · liveness: `period 20` · readiness: `period 5` | `mongod` abre 27017 al terminar de inicializar. **Una probe con `mongosh` es inviable**: es Node.js y cuesta ~14 s de CPU arrancar; bajo el límite de CPU tardó 1m42s, MongoDB nunca quedaba Ready y bloqueaba a UDR/PCF. La comprobación funcional la hace el Job de suscriptores |
| Readiness de servicio | hook `core-ready` (Job post-install) | — | Exige AMF, AUSF, BSF, NSSF, PCF, SCP, SMF, UDM y UDR registrados en el NRF: "pods Ready" no implica "core listo para registrar UEs" |

La `readinessProbe` es lo que alimenta el campo `ready` que el motor consulta.

**(b) Salud en la API — campo calculado, NO estado de la FSM.** Decisión de diseño: la FSM modela el **ciclo de vida controlado por el motor** (quién dispara las transiciones es el motor); la salud es una dimensión **observada del clúster**, transitoria y auto-reparable (el propio liveness reinicia el pod sin intervención del motor). Mezclarlas crearía un estado `DEGRADED` que entra y sale solo, en carrera con las transiciones del motor — complejidad sin beneficio para el prototipo. En su lugar:

```json
GET /testbeds/{id} →  "state": "ACTIVE",          // FSM, persistido (autoritativo del ciclo de vida)
                      "health": "DEGRADED",        // calculado en vivo, NO persistido
                      "unhealthy_pods": ["core-upf-9c1e..."]
```

`health = HEALTHY` si todos los pods `kind: cnf` del namespace están `Ready` (los pods de Jobs hook en `Succeeded` no cuentan); `DEGRADED` en cualquier otro caso, incluido un namespace sin ningún pod CNF (versión booleana del producto: A > 0 ⟺ ∧ ready_i); solo aplica cuando `state == ACTIVE` (en otros estados, `null`). Casos de deriva y de conectividad: si el namespace fue eliminado por fuera del motor (ej. kubectl de un admin) o el clúster no responde, el GET no falla — responde `health: "UNKNOWN"` con `pods: []` (limitación L8: no hay reconciliación en caliente de drift externo). Cero cambios en la FSM, cero persistencia (misma filosofía que el mapa interno de 3.3), y el `restart_count` de cada pod — ya disponible en `get_pods_status` — sirve como evidencia empírica de la acción de los probes. El monitoreo continuo con historial de degradaciones (watch de la API de K8s + persistencia de eventos) queda documentado como trabajo futuro.

---

## 8. Estrategia de Pruebas Unitarias

Framework: **pytest** + `httpx.AsyncClient`/`TestClient` de FastAPI. Base de datos: SQLite **en memoria** por test (fixture que crea el schema con SQLAlchemy); las pruebas de concurrencia usan SQLite en archivo, una conexión por sesión, con hilos reales. Principio: la frontera de mocking son las interfaces `K8sClient` y `HelmClient` — todo lo que está por encima se testea real. El catálogo completo de casos está en el plan de pruebas.

### 8.1 Mocking del clúster

`K8sClient` y `HelmClient` se inyectan vía el sistema de dependencias de FastAPI (`app.dependency_overrides`) o por constructor en los servicios; el arranque (`lifespan`) también es inyectable, para que los tests no lancen el Reconciler contra un clúster real. Dobles de prueba:

```python
class FakeK8sClient:
    """Doble en memoria: registra llamadas y simula estado del clúster."""
    def __init__(self):
        self.namespaces: dict[str, dict] = {}
        self.quotas, self.netpols = {}, {}
        self.allocatable = (Decimal(64), 256 * 2**30)   # capacidad configurable (7.4)
        self.unreachable = False                        # simula ClusterUnavailable
        self.fail_on: set[str] = set()      # ej. {"create_namespace"} para inyectar fallos
    def create_namespace(self, name, labels):
        if "create_namespace" in self.fail_on: raise ApiException(500)
        self.namespaces[name] = labels
    ...

class FakeHelmClient:
    def __init__(self, install_result="ok"): ...
    def install(self, release, chart, ns, values, timeout):
        self.last_values = values           # inspeccionable por asserts
        if self.install_result == "timeout": raise HelmError("timed out")
```

Para pruebas del wrapper real `HelmClient` (capa 3): mock de `subprocess.run` con `unittest.mock.patch`, verificando argv construido (`--namespace`, `-f`, `--wait`), `env["KUBECONFIG"]`, decodificación UTF-8 de stderr, borrado del archivo temporal de values (también si helm falla) y el manejo de `returncode != 0`. Para `K8sClient` real: `unittest.mock` sobre `kubernetes.client.CoreV1Api` — no se usa clúster real en la suite unitaria.

### 8.2 Qué se testea por módulo

| Módulo | Casos clave |
|---|---|
| `auth` | registro ok / email duplicado (409); login ok / credenciales malas (401); JWT expirado → 401; rol student en endpoint admin → 403 `NOT_ADMIN`; email normalizado |
| `schemas` | validación MCC/MNC/IMSI/K/OPc (pareja opcional: solo una → 422); nombre inválido → 422; >10 subscribers → 422; `allowed_ran_cidr` con bits de host → 422 |
| `testbeds API` (claves) | suscriptor sin K/OPc → claves generadas (32 hex, distintas entre suscriptores) devueltas en el `202` con `generated: true`; claves enviadas por el usuario no se devuelven; ninguna clave en DB, GET ni connection-info; la tarea recibe los suscriptores completos |
| `values_builder` | función pura: entradas fijas → dict esperado (golden dict) con la estructura del contrato v1.1 (`global.exposure` = mode/address, más `ngapNodePort` solo en `hostport`; `subscribers` en la raíz); slices sin `sd` sin clave `sd`; K/OPc presentes en values pero ausentes de lo persistido |
| `endpoints.IPAllocator` | asigna menor IP libre del pool; agotamiento → error controlado (409); liberación al TERMINATED; no reusa IPs de testbeds con `state ≠ TERMINATED`; modo hostport retorna IP del nodo sin consumir pool |
| `fsm` | toda transición válida pasa (incluida `PENDING→ERROR`); toda inválida lanza; guard optimista (UPDATE WHERE state=expected) ante carrera simulada; cada transición aplicada registra su evento |
| `isolation` | los objetos V1NetworkPolicy generados (nombres fijos, `policyTypes` explícitos) contienen deny-all + intra-ns + DNS + NP-4 con el `allowed_ran_cidr` correcto + NP-5 (egress UPF con `except=[POD_CIDR, SERVICE_CIDR, NODE_IP/32]`); ResourceQuota refleja el flavor incluyendo PVCs/storage; LimitRange con los defaults de 7.1 |
| `testbeds API` | POST feliz → 202 + fila PENDING + evento inicial + tarea encolada; orden de rechazos (2.1); cuota por usuario excedida → 409, también con dos solicitudes concurrentes; acceso a testbed ajeno → 403; DELETE en CREATING → 409; detalle con `health` y `external_ip` |
| `OrchestrationService` | flujo deploy con fakes → secuencia de llamadas (ns→quota→limitrange→netpol→helm en `dedicated-ip`; sin netpol en `hostport`) y estado final ACTIVE; fallo de aislamiento → ERROR sin Helm; fallo de helm → rollback llamado + ERROR + state_reason (con «Service sin IP externa» si aplica); semáforo: un despliegue retenido sigue en PENDING; delete idempotente sobre ns inexistente |
| `admission` (7.4) | capacidad suficiente → admite; insuficiente → 409 `INSUFFICIENT_CLUSTER_CAPACITY` + fila en `admission_rejections` que sobrevive al rechazo + NO se crea testbed ni tarea; la suma cuenta PENDING/CREATING/ERROR y no TERMINATED; reserva del sistema descontada; clúster inalcanzable → 503 sin fila |
| `health` (7.5) | todos ready → HEALTHY; un pod no-ready → DEGRADED + listado en `unhealthy_pods`; pods de Jobs en Succeeded no cuentan; namespace inexistente o clúster inalcanzable → UNKNOWN; solo se calcula con state==ACTIVE |
| `reconciler` | PENDING → ERROR; CREATING sin ns o helm≠deployed → ERROR; CREATING desplegado y listo → ACTIVE; DELETING → re-borra y TERMINATED (o ERROR si falla); ACTIVE/ERROR/TERMINATED intactos; clúster inalcanzable → aborta sin cambios |
| `arranque` | proceso único: `WORKERS`, `WEB_CONCURRENCY`, `UVICORN_WORKERS` y `--workers` > 1 → no arranca |

Cobertura objetivo del prototipo: ≥ 80 % en `app/` (excluye adaptadores triviales), exigida en CI. Las pruebas de integración contra un K3s real NO son unitarias: se ejecutan manualmente contra el entorno de validación (marcadas `@pytest.mark.integration`, excluidas por defecto).

---

## 9. Prerrequisitos de Infraestructura (asumidos disponibles — fuera de alcance)

Lista de precondiciones documentadas; el motor NO las instala ni gestiona:

1. **K3s ≥ v1.28** (canal stable; validado con v1.31.7), single-node suficiente; multi-nodo posible con las salvedades de L7 y L12. **CNI: Calico** (validado con v3.28.2, dataplane iptables) — K3s instalado con `--flannel-backend=none --disable-network-policy` + manifiesto de Calico (procedimiento estándar documentado por ambos proyectos). Motivo: las NetworkPolicies del diseño incluyen reglas SCTP e ipBlock, cuyo enforcement completo garantiza Calico; el controlador embebido de K3s (Flannel + kube-router netpol) tiene soporte irregular de SCTP. Nota: con Calico el `POD_CIDR` se define en su instalación (mantener `10.42.0.0/16` por consistencia). Resto de componentes por defecto activos: `local-path` StorageClass (PVC de MongoDB — nota multi-nodo: ata el PVC al nodo donde se creó), CoreDNS y `metrics-server`.
2. **Capacidad mínima del clúster** (agregada entre nodos): 8 vCPU, 16 GB RAM, 100 GB SSD → sostiene 3 testbeds `small` concurrentes con la reserva de sistema por defecto (7.4). Recomendado 12 vCPU/32 GB para sesiones de laboratorio de ~5 testbeds.
3. **Kernel con módulo SCTP cargado en TODOS los nodos** (`modprobe sctp` + persistencia en `/etc/modules`) — necesario para NGAP.
4. **MetalLB modo L2** (validado con v0.14.9, la primera con el prefijo de anotaciones `metallb.io/` que usa la plantilla) con un pool reservado para testbeds que contenga a `EXTERNAL_IP_POOL` y con **`autoAssign: false`**, para que ningún Service ajeno al motor tome IPs del pool. En K3s: arrancar con `--disable servicelb`. Con la RAN en la red del laboratorio, el pool debe pertenecer a esa red (el anuncio L2 lo hace alcanzable); con la RAN emulada dentro del nodo, el pool puede quedar fuera de la subred del nodo, porque kube-proxy resuelve la IP localmente. El modo `hostport` (MVP) no lo necesita.
5. **Red/firewall:** alcanzables desde la red de la RAN: en `hostport`, la IP del nodo en SCTP/30412 y UDP/2152; en `dedicated-ip`, el pool de IPs MetalLB en puertos estándar (SCTP/38412, UDP/2152); y TCP/8000 para la API del motor.
6. **Host del motor** (puede ser el nodo server o una estación aparte): Python ≥ 3.11, binario `helm` v3.14+ (validado con 3.16.4), `kubeconfig` con permisos suficientes (`/etc/rancher/k3s/k3s.yaml` en el nodo, o una copia en el host del motor; si el motor corre fuera del nodo, el API server debe ser alcanzable, por ejemplo con un túnel SSH al puerto 6443). El motor pasa ese archivo explícitamente a Helm (`KUBECONFIG`) y a `kubernetes-client`. El motor es agnóstico al sistema operativo y a dónde corra (Linux o Windows; en el nodo, en una VM local o en la nube): lo único que depende del entorno son los valores de configuración (`.env`). Recomendación: en hosts con pausas o latencia variable hacia el API server, dimensionar `HELM_TIMEOUT` con margen, porque `helm --wait` mantiene la conexión durante todo el despliegue. El motor corre SIEMPRE como proceso único (`--workers 1`, ver 6.1) y no arranca si el API de Kubernetes no responde (6.3).
   **Validaciones de arranque** (el motor no arranca si fallan): `RAN_DEFAULT_CIDR` no se solapa con `POD_CIDR` ni `SERVICE_CIDR` (en ambos modos); en `dedicated-ip`, además, `EXTERNAL_IP_POOL` no vacío, con formato `a-b` y sin solaparse con `POD_CIDR`/`SERVICE_CIDR`, y `NODE_IP` IPv4 válida, fuera del pool y fuera de `RAN_DEFAULT_CIDR`. Que `EXTERNAL_IP_POOL` esté contenido en el pool de MetalLB es una obligación de despliegue que el motor no puede verificar (4.4).
7. **Imágenes de contenedor** pre-cargadas en el nodo (`images_preload` de la Guía Infra 1): `gradiant/open5gs:2.7.5`, `gradiant/open5gs-dbctl:0.10.3`, `library/mongo:6.0`, `rancher/mirrored-library-busybox:1.36.1` (helper del provisionador local-path; precargarla evita esperar su descarga al crear el primer PVC) y, solo para validación, `gradiant/ueransim:3.2.6` y `python:3.12-alpine` (sondas de red y latido).
8. **Emulador RAN** con conectividad IP a la dirección de exposición del testbed — solo herramienta de validación externa, no gestionada por el motor. Puede correr en una máquina externa o como pods en un namespace propio del clúster, siempre alcanzando el core solo por la dirección de exposición. **Si corre como pods, sus IPs deben salir de un rango propio fuera de `POD_CIDR`** (un IPPool de Calico reservado, con IP fija por gNB), para que NP-4 y NP-5 lo traten como una RAN externa (7.2); el gNB no debe correr en el netns del nodo (L15). En modo `hostport`, con un gNB en el mismo nodo, el gNB debe correr como pod (no en el host): con la IP del nodo como dirección GTP-U, el DNAT del hostPort 2152 capturaría su tráfico de bajada. **Principal: UERANSIM** (gNB+UE que implementan NGAP/NAS/RRC/GTP sin capa PHY): huella mínima (~decenas de MB y CPU despreciable por par gNB+UE), soporta múltiples UEs por instancia (`nr-ue -n N`, IMSIs incrementales calzando con la lista `subscribers`) y múltiples gNBs concurrentes — imprescindible para los escenarios multi-testbed de F6. Nota operativa multi-gNB: cada gNB hace bind local de GTP-U en UDP/2152, por lo que gNBs concurrentes en la misma máquina requieren una IP local propia cada uno (IPs secundarias en la interfaz; `linkIp/ngapIp/gtpIp` por gnb.yaml). **Opcional: srsRAN** (modo ZMQ, con PHY realista) para una corrida demostrativa; limitado a un UE por srsUE y con consumo de CPU/RAM alto — no apto para escenarios concurrentes.

### 9.1 Entorno de validación

La validación del MVP se hizo en una VM local y la de la solución completa en una VM del laboratorio (slice de la nube privada), con la RAN emulada como pods dentro de la misma VM. Requisitos genéricos:

- **Equipo anfitrión (VM local):** CPU x86-64 con virtualización por hardware (VT-x/AMD-V) y al menos 12 hilos; ≥ 24 GB de RAM (16 GB para la VM más el sistema anfitrión); SSD con ≥ 100 GB libres.
- **Hipervisor:** cualquiera de tipo 2 que ejecute un kernel Linux completo. **Descartado WSL2**: su kernel no incluye el módulo SCTP (requeriría un kernel propio). Los congelamientos del anfitrión falsean las pruebas de red; toda corrida de validación lleva un latido de 1 s que la invalida si hay un hueco mayor a 3 s.
- **VM:** los mínimos de la sección 9 punto 2 (8 vCPU, 16 GB RAM, 100 GB de disco) con una distribución soportada por K3s (p. ej. Ubuntu Server LTS). Margen suficiente para correr **UERANSIM dentro de la misma VM** como pods de un namespace propio con IPs del IPPool reservado (sección 9 punto 8). srsRAN en modo ZMQ también cabe para la corrida demostrativa opcional.
- **Red de la VM:** si el emulador RAN corre DENTRO de la VM (recomendado), basta NAT, y es la única configuración compatible con NAT: el reenvío de puertos de los hipervisores de escritorio no soporta SCTP. Con gNB/UE FUERA de la VM, **bridged es obligatorio**, para que la IP del nodo y los puertos SCTP/UDP sean alcanzables directamente.
- **Host del motor:** la propia VM o un equipo aparte; en este caso, con acceso al API server de la VM (reenvío o túnel del puerto TCP 6443) y una copia del kubeconfig (sección 9 punto 6).
- **Preparación:** `modprobe sctp` persistido; imágenes precargadas (sección 9 punto 7), porque el criterio de ≤ 10 min de aprovisionamiento asume imágenes locales; para las pruebas de aislamiento, `calicoctl` y el IPPool de la RAN.

---

## 10. Delimitación del MVP (walking skeleton)

Objetivo: atravesar TODAS las capas de punta a punta con el mínimo absoluto, para validar la viabilidad de la cadena `FastAPI → SQLite → kubernetes-client/Helm → K3s → Open5GS operativo` antes de construir el resto.

### 10.1 Dentro del MVP

- **1 usuario técnico** fijo (seed en DB; login JWT real pero sin endpoint de registro).
- **1 plantilla** (chart Open5GS completo) cargada en `./charts/` por archivo — sin endpoint de registro; fila insertada por script de seed.
- **1 flavor** (`small`) fijo.
- Endpoints: `POST /auth/login`, `POST /testbeds` (network_config completo, incluidos subscribers), `GET /testbeds/{id}` (estado DB + pods), `DELETE /testbeds/{id}`, `GET /testbeds/{id}/connection-info`, `GET /healthz`.
- Flujo asíncrono completo: BackgroundTask + FSM completa (los 6 estados; es el esqueleto del sistema, no un atajo) + rollback ante fallo de helm.
- **Adaptación del chart Open5GS al contrato 4.2 (tarea 4.2.1, con su gate de validación manual previa)** — el mayor bloque de esfuerzo de F1.
- Creación de Namespace + `helm upgrade --install --wait` (incluye los hooks del chart). Exposición en modo `hostport`: NGAP por NodePort fijo (30412) y GTP-U por `hostPort: 2152` en el pod UPF, anunciando la IP del nodo — válido porque el MVP opera un solo testbed a la vez; sin IPAllocator ni MetalLB.
- Eliminación en cascada (uninstall + delete namespace).
- `GET /testbeds/{id}` ya incluye el mapa interno (pod_ip/cnf/services) — es solo enriquecer la consulta en vivo, sin costo de diseño.

### 10.2 Diferido a la solución completa

Registro de usuarios y multiusuario real · ownership/roles · registro de plantillas vía API y multi-plantilla · múltiples flavors · **ResourceQuotas, LimitRange y NetworkPolicies (NP-1..NP-5)** · IPAllocator + MetalLB (multi-testbed concurrente, modo `dedicated-ip`) · lock de creación y semáforo de concurrencia · Reconciler · tabla de eventos de auditoría · límite de testbeds por usuario · control de admisión y `health`.

(El aislamiento se difiere deliberadamente: el MVP demuestra viabilidad del ciclo de vida; el aislamiento es incremento de la Fase 4 y se valida con dos usuarios concurrentes, como exige el objetivo específico 7.)

### 10.3 Criterios de éxito del MVP (verificables)

| # | Criterio | Verificación |
|---|---|---|
| 1 | `POST /testbeds` responde 202 en < 2 s y el estado progresa PENDING→CREATING→ACTIVE sin intervención | logs + `GET /testbeds/{id}` |
| 2 | Todos los pods CNF del Core (AMF, SMF, UPF, NRF, UDM, UDR, AUSF, MongoDB…) alcanzan Running/Ready y los Jobs hook del chart (suscriptores, core-ready) terminan completados | `kubectl get pods -n tb-*` y respuesta del GET |
| 3 | Tiempo total de aprovisionamiento (202 → ACTIVE) ≤ 10 min con imágenes pre-cargadas | timestamps de `created_at`/`updated_at` |
| 4 | Un gNB UERANSIM externo al testbed (fuera de su namespace, configurado solo con la connection-info) establece la asociación NGAP con el AMF por la exposición publicada | logs del AMF y del gNB: NG Setup ok |
| 5 | Un UE UERANSIM con el IMSI aprovisionado completa registro 5G y establece sesión PDU con IP del `ue_subnet` | logs nr-ue/AMF/SMF; `ping` por la interfaz uesimtun |
| 6 | `DELETE` → TERMINATED y el namespace desaparece con TODOS sus recursos (pods, svc, PVC) y el PV asociado | `kubectl get ns`; `kubectl get pvc -A`; `kubectl get pv` (el PV es cluster-scoped; lo borra el provisionador) |
| 7 | Fallo inyectado (chart con imagen inexistente) → estado ERROR con `state_reason`, y rollback deja el clúster limpio | test manual documentado |

Cumplidos 1–7 ⇒ viabilidad técnica demostrada ⇒ luz verde a la extensión incremental (Capítulo 4 de la tesis).

### 10.4 Criterios de aceptación de la solución completa (verificables)

Extienden 10.3 a las capacidades diferidas (10.2). Los criterios 1–7 de 10.3 siguen vigentes para cada testbed de la solución completa. El identificador `A<fase>-n` indica la fase del plan incremental (11.1) que introduce la capacidad; las pruebas trazan a estos identificadores (matriz de trazabilidad, A7-2). Nivel de verificación: **U** prueba unitaria (sin clúster), **I** verificación en clúster real con emulador RAN, **M** revisión manual documentada.

**Multiusuario y control de acceso**

| # | Criterio | Nivel |
|---|---|---|
| A2-1 | Un usuario nuevo se registra y se autentica; un email ya registrado se rechaza (`409`) | U |
| A2-2 | Un usuario no accede a testbeds ajenos: GET, DELETE y connection-info sobre un testbed de otro usuario → `403`; el admin accede a todos | U |
| A2-3 | Un usuario no puede superar el límite de testbeds con `state ≠ TERMINATED` (`MAX_TESTBEDS_PER_USER`) → `409 USER_QUOTA_EXCEEDED`; un testbed en `ERROR` cuenta hasta borrarse y los `TERMINATED` no cuentan | U |
| A2-4 | El listado muestra solo los testbeds propios; el admin ve todos con `?all=true` | U |
| A2-5 | Las operaciones de administración (registro y desactivación de plantillas) responden `403` a un `student` | U |

**Plantillas y flavors**

| # | Criterio | Nivel |
|---|---|---|
| A3-1 | El admin registra una plantilla `.tgz` conforme al contrato (4.2): se comprueba con `helm lint` + `helm template` sobre values de ejemplo, se extrae la versión del chart y la plantilla queda disponible | U |
| A3-2 | Una plantilla que no supera `lint` o `template` se rechaza (`400`) sin dejar fila ni archivo | U |
| A3-3 | Una plantilla con nombre y versión ya registrados se rechaza (`409`) | U |
| A3-4 | Una plantilla desactivada no se lista ni se puede desplegar (`404`) | U |
| A3-5 | Los flavors se listan y el elegido determina los recursos del testbed (ResourceQuota, 7.1) | U |

**Aislamiento y multi-testbed**

| # | Criterio | Nivel |
|---|---|---|
| A4-1 | Cada testbed recibe exactamente los objetos de aislamiento de 7.1–7.2: ResourceQuota y LimitRange derivados del flavor en ambos modos, y en `dedicated-ip` NP-1…NP-5 (NP-4 con el `allowed_ran_cidr` del testbed o el de configuración; NP-5 excluye `POD_CIDR`, `SERVICE_CIDR` y `NODE_IP/32`) | U |
| A4-2 | Se aplican en el orden namespace → ResourceQuota → LimitRange → NetworkPolicies → Helm | U |
| A4-3 | Cada testbed recibe una IP externa dedicada del pool (la menor libre), que no se reutiliza mientras su testbed no sea terminal y se libera al pasar a `TERMINATED` | U |
| A4-4 | Con el pool agotado, la creación se rechaza (`409 IP_POOL_EXHAUSTED`) sin crear nada | U |
| A4-5 | En modo `dedicated-ip`, los values y la connection-info usan la IP dedicada, con NGAP en el puerto estándar 38412 | U |
| A4-6 | El CNI aplica en el clúster real las reglas SCTP e `ipBlock` de las NetworkPolicies (verificación previa a construir el aislamiento) | I |

**Robustez**

| # | Criterio | Nivel |
|---|---|---|
| A5-1 | Control de admisión (7.4): una solicitud que no cabe en la capacidad reservable se rechaza al instante (`409 INSUFFICIENT_CLUSTER_CAPACITY`, con la capacidad disponible en el cuerpo), queda registrada y no crea testbed ni tarea; la suma incluye los testbeds con `state ≠ TERMINATED` y descuenta la reserva del sistema | U |
| A5-2 | La sección límite por usuario → nombre → admisión → IP → INSERT está serializada, ningún conflicto de integridad produce un `500` (siempre `409`) y los despliegues concurrentes respetan el semáforo | U |
| A5-3 | `health` (7.5): `HEALTHY` si todos los pods CNF están Ready (los pods de Jobs completados no cuentan); `DEGRADED` con `unhealthy_pods` si alguno no lo está; `UNKNOWN` si el namespace ya no existe o el clúster no responde; solo se calcula en `ACTIVE` | U |
| A5-4 | Reconciler (6.3): al arrancar, un testbed interrumpido en `PENDING` o `CREATING` queda en `ERROR` con rollback (o en `ACTIVE` si su despliegue había terminado), uno en `DELETING` termina en `TERMINATED`, los `ACTIVE` no se tocan y, si el clúster no responde, el motor no arranca sin cambiar ningún estado | U |
| A5-5 | Toda transición de la FSM queda registrada en `testbed_events` | U |
| A5-6 | El motor se niega a arrancar con más de un worker | U |
| A5-7 | Un `helm` colgado (vence el timeout del subprocess) lleva el testbed a `ERROR` por el camino normal | U |

**Validación de sistema**

| # | Criterio | Nivel |
|---|---|---|
| A6-1 | Concurrencia multiusuario: al menos dos usuarios con testbeds `ACTIVE` simultáneos, cada uno con su IP dedicada; en cada uno se cumplen los criterios 4 y 5 de 10.3 (NG Setup, registro 5G, sesión PDU y ping por el túnel) | I |
| A6-2 | Aislamiento de tráfico: desde un pod del testbed A no se alcanzan los puertos SBI (7777), PFCP (8805) ni GTP-U (2152) del testbed B; el NGAP y el GTP-U que llegan desde fuera de `allowed_ran_cidr` se rechazan; el tráfico propio de cada testbed y su salida N6 siguen funcionando | I |
| A6-3 | Equidad y capacidad: un testbed cuya plantilla requiere más recursos que su flavor no sobrepasa la ResourceQuota: los pods excedentes se rechazan (`exceeded quota` en los eventos del namespace), el testbed termina en `ERROR` con rollback y el otro testbed activo no se ve afectado (verificable con un flavor de prueba menor que la suma de la plantilla); una solicitud de testbed que no cabe en el clúster se rechaza con `409` sin crear recursos (A5-1 sobre el clúster real) | I |
| A6-4 | Recuperación: tras reiniciar el motor durante un `CREATING`, el testbed queda en `ERROR` y el clúster limpio; al forzar la caída de un contenedor CNF de un testbed `ACTIVE`, Kubernetes lo reinicia (`restart_count` aumenta), `health` pasa a `DEGRADED` y vuelve a `HEALTHY` | I |

**Calidad y documentación**

| # | Criterio | Nivel |
|---|---|---|
| A7-1 | Cobertura de pruebas unitarias ≥ 80 % sobre `app/` (excluidos adaptadores triviales), exigida en CI | U |
| A7-2 | Todo criterio de 10.3 y 10.4 tiene al menos una prueba o evidencia trazada (matriz de trazabilidad) y no hay pruebas omitidas sin justificación | M |
| A7-3 | Documentación replicable: README de instalación y uso, especificación de arquitectura, plan de pruebas, contrato de plantilla y especificación completa de la API | M |

Cumplidos 10.3 y 10.4 ⇒ prototipo funcional validado ⇒ insumo de la validación técnica del Capítulo 4 de la tesis.

---

## 11. Plan de Implementación Incremental

### 11.1 Fases

```
F0 Andamiaje ──▶ F1 MVP ──▶ F2 Multiusuario ──▶ F3 Plantillas/Flavors ──▶ F4 Aislamiento ──▶ F5 Robustez ──▶ F6 Validación E2E ──▶ F7 Cierre
```

| Fase | Se construye | Depende de |
|---|---|---|
| **F0 Andamiaje** | Estructura de repo, config por entorno (pydantic-settings), SQLAlchemy + Alembic (migración inicial: users/templates/flavors/testbeds), esqueleto FastAPI + `/healthz`, `K8sClient.ping()`, CI mínima (pytest + ruff) | — |
| **F1 MVP** | Todo 10.1. Sub-hito F1a: chart Open5GS adaptado al contrato 4.2 (tarea 4.2.1) validado a mano contra UERANSIM. Sub-hito F1b: login, FSM, deploy/delete en BackgroundTask, HelmClient, GET con mapa interno. **Hito: criterios 10.3** | F0 |
| **F2 Multiusuario** | `POST /auth/register`, roles, ownership en endpoints, `MAX_TESTBEDS_PER_USER`, namespace con user_id, listado propio | F1 |
| **F3 Plantillas y Flavors** | `POST/GET/DELETE /templates` (upload tgz + lint + template en ambos modos), tabla+seed de flavors, `GET /flavors` | F2 |
| **F4 Aislamiento y multi-testbed** | Dividida como F1: **F4a** — spike de entrada (enforcement de NP con SCTP + ipBlock en Calico, comprobación de la forma de exposición con MetalLB) + plantilla 1.1.0 en `dedicated-ip` + gate manual con dos testbeds, sin código del motor; **F4b** — motor: constructores de aislamiento (ResourceQuota+LimitRange desde flavor, NP-1..NP-5, `allowed_ran_cidr`), IPAllocator con MetalLB (modo `dedicated-ip`, índice único), orden ns→quota→limitrange→netpol→helm | F3 |
| **F5 Robustez** | Semáforo de despliegues, Reconciler de arranque, tabla `testbed_events`, guard optimista de FSM, **control de admisión por capacidad (7.4)**, **campo `health` calculado (7.5)**, proceso único, manejo fino de errores/timeouts; prueba de recreación del pod UPF (limitación L10) | F4 |
| **F6 Validación E2E** | Suite de integración contra el clúster real: concurrencia multiusuario, aislamiento de red (alcance cruzado y rechazo por `allowed_ran_cidr`), equidad por quota, admisión, ciclo de vida y salud; registro UE + sesión PDU por testbed vía UERANSIM; captura de métricas (tiempos, CPU/RAM, latencia de la API) para el Cap. 4. La recuperación tras reinicio del motor se valida en F5; la prueba con gNB en una máquina externa queda fuera (RAN emulada dentro del nodo, L13) | F5 |
| **F7 Cierre** | Cobertura de pruebas ≥ objetivo en CI, matriz de trazabilidad, documentación de instalación/uso/administración/troubleshooting (guías replicables — objetivo específico 8), seed idempotente, README, `v1.0.0` | F6 |

Reglas: cada fase termina con la suite verde, los criterios de 10.3/10.4 que introduce verificados y un tag de git (`v0.1-mvp`, `v0.2-multiuser`, `v0.3-templates`, `v0.4-isolation`, `v0.5-robustness`, `v0.6-e2e`, `v1.0.0`). No se inicia una fase con la anterior en rojo. Nota de secuenciación: durante F2 y F3 la exposición sigue en modo `hostport`, por lo que el sistema opera deliberadamente con UN solo testbed activo a la vez (impuesto por el índice único sobre `external_ip`); la concurrencia real de testbeds llega con MetalLB en F4 — no es un defecto, es el orden incremental.

### 11.2 Estructura del repositorio (contrato para generación de código)

```
5g-orchestrator/
├── pyproject.toml                  # deps: fastapi, uvicorn, sqlalchemy, alembic,
│                                   #   pydantic-settings, pyjwt, pwdlib[argon2],
│                                   #   kubernetes, httpx (tests), pytest, ruff
├── README.md
├── CHANGELOG.md                    # fase → tag
├── .env.example                    # DATABASE_URL, JWT_SECRET, KUBECONFIG_PATH,
│                                   #   NODE_IP, POD_CIDR, SERVICE_CIDR, CHARTS_DIR, MAX_CHART_BYTES,
│                                   #   EXPOSURE_MODE, EXTERNAL_IP_POOL, RAN_DEFAULT_CIDR,
│                                   #   SYSTEM_RESERVE_CPU, SYSTEM_RESERVE_MEM,
│                                   #   MAX_CONCURRENT_DEPLOYS, MAX_TESTBEDS_PER_USER, WORKERS,
│                                   #   HELM_BIN, HELM_TIMEOUT, NGAP_NODEPORT, HELM_RELEASE,
│                                   #   bloque E2E_* de la suite de integración
├── alembic/                        # migraciones
├── charts/                         # plantillas registradas (*.tgz) — gitignored salvo la default
│   ├── open5gs-core-full-1.1.0.tgz # plantilla de referencia (default; la 1.0.0 del MVP queda en el tag v0.1-mvp)
│   ├── valores-prueba.yaml         # values de ejemplo, modo hostport (lint/template, pruebas manuales)
│   ├── valores-dedicated.yaml      # values de ejemplo, modo dedicated-ip
│   └── src/open5gs-core-full/      # fuente del chart (reempaquetar con `helm package`)
├── docs/                           # template-contract.md (contrato v1.1), guías de uso y operación,
│   │                               #   openapi.json, matriz de trazabilidad, evidencias resumidas
│   │                               #   (validacion-mvp.md, spike-netpol.md, validacion-e2e.md)
│   └── design/                     # este documento y el plan de pruebas
├── scripts/
│   ├── seed.py                     # admin, flavors, plantilla default (idempotente)
│   ├── smoke_e2e.py                # despliegue de humo contra el clúster
│   └── collect_metrics.py          # métricas de validación → CSV
├── app/
│   ├── main.py                     # create_app(), lifespan → validaciones, proceso único, Reconciler
│   ├── core/
│   │   ├── config.py               # Settings (pydantic-settings) + validaciones de arranque
│   │   └── security.py             # JWT encode/decode, hashing
│   ├── api/
│   │   ├── deps.py                 # get_db, get_current_user, require_admin, get_services
│   │   └── routers/  auth.py · users.py · templates.py · flavors.py · testbeds.py · health.py
│   ├── schemas/                    # Pydantic: auth.py · template.py · testbed.py (NetworkConfig…)
│   ├── db/
│   │   ├── session.py              # engine, SessionLocal (WAL para SQLite)
│   │   ├── models.py               # ORM (sección 5)
│   │   └── crud.py                 # acceso a datos por entidad
│   ├── services/
│   │   ├── users.py · templates.py · testbeds.py · admission.py · errors.py
│   └── orchestration/
│       ├── fsm.py · endpoints.py · values_builder.py · isolation.py
│       ├── helm_client.py · k8s_client.py
│       └── service.py              # OrchestrationService + tareas deploy/delete + reconcile
└── tests/
    ├── conftest.py                 # app factory, DB in-memory, FakeK8sClient/FakeHelmClient
    ├── unit/                       # una suite por módulo (8.2)
    ├── integration/                # @pytest.mark.integration (manual): conftest, e2e_lib, sondas, E2E-1..E2E-6
    └── chart/        # gates y verificadores del chart (bash/python, fuera de pytest): gate-install.sh,
                      #   gate-ueransim.sh, gen_ueransim.py, verify_contract.py, verify_robustness.py,
                      #   spike/ (enforcement de NetworkPolicies) y gate/ (gate F4a con dos testbeds)
```

Convenciones para los modelos generadores de código: tipado estricto (mypy-friendly), servicios reciben dependencias por constructor (nunca instancian adaptadores dentro), ninguna llamada a K8s/Helm fuera de `app/orchestration/` (salvo la suite de integración, que inspecciona el clúster directamente), ninguna lógica de negocio en routers, y toda constante operativa sale de `Settings`.

---

## 12. Limitaciones conocidas del diseño (insumo para el Capítulo 4 de la tesis)

Limitaciones identificadas en la revisión crítica de arquitectura y en la validación, aceptadas deliberadamente por el alcance de prototipo. Se documentan para (a) mantenerlas presentes durante la implementación y validación, y (b) reportarlas en el Capítulo 4 como hallazgos del diseño y la implementación: las de seguridad (L1, L3, L9, L11, L15, L17) en la sección de ciberseguridad y el resto junto a los resultados de la validación técnica. Son distintas de las limitaciones de alcance declaradas en la sección 1.3.2:

- **L1 — Exposición NGAP/GTP-U compartida en la red del laboratorio:** NP-4 acota el origen del tráfico RAN a un CIDR (`allowed_ran_cidr`, default `RAN_DEFAULT_CIDR`), pero dentro de ese CIDR cualquier host puede enviar tráfico GTP-U (protocolo sin autenticación) o intentar asociación SCTP contra la IP externa de cualquier testbed. El AMF rechaza gNBs con PLMN/TAC ajeno, pero la superficie existe. Mitigación disponible: cada usuario puede fijar un `allowed_ran_cidr` más estrecho (ej. /32 de su máquina de emulación RAN). La autenticación del plano RAN (ej. NGAP sobre IPsec) excede el alcance — coherente con la exclusión de "amenazas sofisticadas" ya declarada en 1.3.2.
- **L2 — Consumo real de disco no restringido:** la ResourceQuota limita número y tamaño *declarado* de PVCs, pero el StorageClass `local-path` de K3s no impone el tamaño en el consumo real: un MongoDB podría llenar el disco del nodo. Mitigación operativa: monitoreo de disco por el personal del laboratorio. (A explicitar en el Capítulo 4: el aislamiento garantizado cubre CPU, memoria y red; el almacenamiento solo parcialmente.)
- **L3 — Fuga menor de información por DNS:** NP-3 permite resolver nombres de servicios de otros namespaces (`core-amf.tb-X.svc`), aunque sin conectividad alguna hacia ellos. Riesgo práctico nulo; se documenta por transparencia.
- **L4 — Carrera residual admisión↔realidad:** el control de admisión contabiliza flavors declarados contra el allocatable; desalineaciones (pods del sistema creciendo, presión de memoria real, pods de la RAN emulada que no cuentan en la suma) pueden dejar pasar un despliegue que no cabe — lo captura el timeout de Helm con rollback (`ERROR`), no un fallo silencioso.
- **L5 — Pérdida de tareas en vuelo ante reinicio del motor:** inherente a BackgroundTasks; el Reconciler resincroniza al arranque dejando los testbeds interrumpidos en `ERROR` para relanzamiento manual por el usuario (no hay reintento automático).
- **L6 — Proceso único:** el motor no escala horizontalmente por diseño (lock/semáforo in-process, SQLite). Documentado como decisión, impuesto en el arranque (6.1).
- **L7 — PVC atado al nodo (multi-nodo):** `local-path` fija el MongoDB al nodo donde nació; la caída de un nodo degrada los testbeds que alojaba (sin reprogramación automática). Aceptable: no hay requisito de alta disponibilidad (1.3.2 ya lo excluye).
- **L8 — Deriva externa no reconciliada en caliente:** si un administrador modifica o elimina recursos de un testbed directamente con kubectl, la DB del motor no lo detecta hasta un reinicio (Reconciler) o se refleja como `health: UNKNOWN` en el GET. Regla operativa: los namespaces `tb-*` se gestionan exclusivamente vía el motor.
- **L9 — MongoDB del testbed sin autenticación:** la imagen oficial se usa sin `MONGO_INITDB_ROOT_*`; solo es accesible desde dentro del clúster y el aislamiento entre testbeds depende de las NetworkPolicies (NP-1/NP-2). Insumo para la sección de ciberseguridad del Capítulo 4.
- **L10 — Recreación del pod UPF (confirmada):** el SMF de Open5GS resuelve la dirección del UPF (Service PFCP headless) una sola vez, al arrancar. Si el pod UPF se recrea con otra IP, el SMF sigue reintentando la asociación PFCP contra la IP antigua indefinidamente: el registro de UEs sigue funcionando, pero las sesiones PDU nuevas fallan. Un reinicio del contenedor UPF, que conserva la IP, no la afecta. Mitigación verificada: reiniciar el SMF (`rollout restart`) tras la recreación del UPF. Mitigación automática posible (trabajo futuro): liveness del SMF ligada a la asociación PFCP.
- **L11 — initContainer privilegiado en el UPF:** crear `ogstun`, aplicar el MASQUERADE y activar `ip_forward` (Calico lo deja en 0 en los pods) requiere privilegio; se confina a un initContainer y el proceso `open5gs-upfd` corre sin capabilities.
- **L12 — Exposición `dedicated-ip` en multi-nodo (no verificada):** con `externalTrafficPolicy: Local`, la IP del testbed la anuncia un solo nodo y solo entrega tráfico a pods de ese nodo; si el AMF y el UPF de un testbed quedaran en nodos distintos, uno de los dos planos no sería alcanzable. La plantilla de referencia no fija esa afinidad. Aceptable: la topología objetivo es de nodo único; en multi-nodo habría que planificar AMF y UPF en el mismo nodo.
- **L13 — Anuncio L2 de MetalLB y gNB externo no validados:** la validación se hizo con la RAN emulada dentro del nodo, donde kube-proxy resuelve la IP externa localmente y el tráfico nunca sale del nodo. El anuncio ARP de MetalLB hacia la red del laboratorio y un gNB en otra máquina no se ejercitaron.
- **L14 — Los flujos establecidos sobreviven a un cambio de NP-4:** Calico evalúa las políticas al crear un flujo; una asociación SCTP o un flujo GTP-U ya establecidos siguen pasando aunque la política cambie después. Por eso `allowed_ran_cidr` es inmutable tras crear el testbed (3.3), y las pruebas negativas se hacen siempre con flujos nuevos.
- **L15 — RAN en el netns del nodo:** si un gNB corriera en el espacio de red del propio nodo, NP-5 (que excluye `NODE_IP/32`) cortaría el GTP-U de bajada que inicia el UPF. Es una condición de despliegue (9, punto 8), coherente con L1: la RAN debe estar en la red del laboratorio o en un rango propio fuera de `POD_CIDR`.
- **L16 — Modo `hostport` sin aislamiento de red:** en `hostport` no se aplican NP-1…NP-5 (7); queda como modo del MVP, con un solo testbed a la vez.
- **L17 — Tráfico con origen en el nodo:** el tráfico que llega a un testbed con la IP del nodo como origen (por ejemplo, un Service con `externalTrafficPolicy: Cluster`, o procesos del propio nodo) no lo filtra NP-4 como si fuera la RAN. Es la razón por la que `Local` es obligatorio en los Services expuestos (4.2.1 paso 3).
- **L18 — `state_reason` opaco ante un rechazo por quota:** si los pods de un testbed son rechazados por la ResourceQuota, el despliegue termina por timeout de Helm y el `state_reason` solo dice `context deadline exceeded`; la causa (`exceeded quota`) está en los eventos del namespace, que el rollback borra. Mejora posible (trabajo futuro): capturar esos eventos en el `state_reason` antes del rollback, como ya se hace con el Service LoadBalancer sin IP (2.1).
- **L19 — Bloqueo de PFCP no verificable por respuesta de aplicación:** el UPF de Open5GS no responde a un Heartbeat PFCP de un peer no asociado, ni siquiera dentro de su propio namespace. Una prueba de caja negra no puede distinguir "bloqueado por la política" de "ignorado por el UPF" en 8805/UDP; el bloqueo de ese puerto se verificó con captura de tráfico en el nodo.

---

## Apéndice — Decisiones cerradas (no reabrir durante implementación)

1. Helm vía subprocess (no bindings; el CLI es la interfaz pública estable de Helm) · 2. Exposición unificada: UNA IP externa por testbed para ambos planos en puertos estándar (SCTP 38412 + UDP 2152) vía MetalLB L2 con `allow-shared-ip` (dos Services con selector idéntico e IP solicitada solo por anotación: condiciones de MetalLB bajo `externalTrafficPolicy: Local`, obligatorio); en MVP, modo `hostport` (NodePort 30412 + hostPort 2152 sobre la IP del nodo). El puerto GTP-U nunca es negociable (el F-TEID solo transporta IP). Multus/macvlan descartado: su interfaz secundaria elude las NetworkPolicies y rompería el argumento de aislamiento · 3. Namespace por testbed (no por usuario) · 4. Flavor = ResourceQuota total (no recursos por CNF); el flavor no produce values · 5. Charts pre-armados registrados y adaptados al contrato 4.2 (no composición dinámica — trabajo futuro) · 6. SQLite + 1 réplica (PostgreSQL solo si se escala) · 7. BackgroundTasks + Reconciler (cola dedicada solo ante señales de 6.4) · 8. Subscribers vía Job del chart (el motor no toca MongoDB; K/OPc solo existen dentro del namespace del testbed); método batch (una sesión `mongosh`, documento idéntico a `open5gs-dbctl`) por defecto · 9. K/OPc no se persisten en la DB del motor; son opcionales en el `POST` (si faltan, el motor genera un par aleatorio por suscriptor) y la API solo las devuelve una vez, en el `202`, cuando las generó; viajan a la tarea de despliegue en memoria (el usuario las conserva para su UE) · 10. Mapa interno de topología (pod_ip/cnf/services) en el GET, construido en vivo y nunca persistido; trazas inter-CNF deben capturarse dentro del clúster · 11. Control de admisión = rechazo inmediato 409 con capacidad en el cuerpo (sin cola de espera — trabajo futuro); contabilidad por flavors declarados contra allocatable en vivo menos reserva, sin caché; `503` si el clúster no responde · 12. Salud del testbed = campo `health` calculado en vivo (HEALTHY/DEGRADED/UNKNOWN, conjunción de readiness), NUNCA un estado de la FSM ni persistido; el modelo A = ∏ A_pod del Cap. 2 se operacionaliza en versión binaria vía Liveness Probes · 13. CNI = Calico (enforcement completo de SCTP e ipBlock en NetworkPolicies) · 14. Proceso único impuesto (verificado en el arranque); lock global de creación serializando límite por usuario → nombre → admisión → IP → INSERT; IntegrityError siempre mapeado a 409 · 15. Plano N6 dentro del chart: TUN + MASQUERADE del ue_subnet + `ip_forward`, con el privilegio confinado a un initContainer del UPF y `open5gs-upfd` sin capabilities (uid 999); Service PFCP del UPF headless; NP-5 abre su egress salvo hacia `POD_CIDR`, `SERVICE_CIDR` y el propio nodo · 16. Limitaciones aceptadas y documentadas en la sección 12 (no corregir en el prototipo) · 17. Sin GUI, sin métricas avanzadas, sin HA — fuera de alcance de la tesis · 18. Contrato de plantilla v1.1 (`docs/template-contract.md`): `exposure` bajo `global`, `subscribers` en la raíz; la plantilla valida el contrato (`values.schema.json` + `validate.yaml`) y su registro exige `helm lint` + `helm template` con values de ejemplo de ambos modos y la anotación `contract`; desde v1.1, la plantilla garantiza además la etiqueta del UPF que selecciona NP-5 y la exposición `dedicated-ip` con IP de origen preservada y sin puertos del nodo · 19. Regla única de conteo `state ≠ TERMINATED` para el límite por usuario, la admisión y la IP externa · 20. NetworkPolicies solo en `dedicated-ip`; ResourceQuota y LimitRange en ambos modos; `hostport` queda como modo del MVP · 21. Reconciler conservador: si el clúster no responde, el motor no arranca y ningún estado cambia; `PENDING` interrumpido → `ERROR` sin reintento.

**Recomendaciones de evolución (trabajo futuro, no implementar):** (a) sustituir el wrapper subprocess por un microservicio auxiliar en Go que consuma el SDK oficial de Helm (errores tipados, sin dependencia del binario en el host); (b) migración a Celery/RQ ante las señales de 6.4; (c) composición dinámica de charts por componentes; (d) ServiceAccount con RBAC fino en lugar del kubeconfig admin; (e) liveness del SMF ligada a la asociación PFCP (L10); (f) `state_reason` con los eventos de quota (L18); (g) cola de espera para solicitudes sin capacidad (7.4).
