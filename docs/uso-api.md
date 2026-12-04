# Guía de uso de la API

Flujo completo de un estudiante: registrarse, crear un testbed, conectar una RAN emulada y
eliminarlo. La especificación completa (schemas y respuestas) está en
[openapi.json](openapi.json) y, con el motor en marcha, en `/docs`.

En los ejemplos de bash, `API=http://127.0.0.1:8000`. Cada llamada tiene su versión para
**Windows PowerShell 5.1**, donde `curl` es un alias de `Invoke-WebRequest` y `\` no continúa
la línea: se usa `Invoke-RestMethod`. Ante un error 4xx o 5xx, `Invoke-RestMethod` lanza una
excepción; el cuerpo `{"detail","code"}` queda en `$_.ErrorDetails.Message`.

## 1. Autenticación

```bash
# Registro (rol student). Contraseña de 8 caracteres o más.
curl -X POST $API/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"alumna@example.com","password":"una-clave-larga"}'

# Login: formulario, no JSON. El campo username es el email.
curl -X POST $API/auth/login -d username=alumna@example.com -d password=una-clave-larga
# → {"access_token":"…","token_type":"bearer","expires_in":3600}

TOKEN=…   # access_token
curl $API/users/me -H "Authorization: Bearer $TOKEN"
```

```powershell
$API = "http://127.0.0.1:8000"
@'
{"email":"alumna@example.com","password":"una-clave-larga"}
'@ | Out-File -Encoding ascii registro.json
Invoke-RestMethod -Method Post -Uri "$API/auth/register" -ContentType "application/json" -InFile registro.json

$login = Invoke-RestMethod -Method Post -Uri "$API/auth/login" -Body @{username="alumna@example.com"; password="una-clave-larga"}
$TOKEN = $login.access_token
$H = @{Authorization="Bearer $TOKEN"}
Invoke-RestMethod -Uri "$API/users/me" -Headers $H
```

El email se guarda en minúsculas. El token caduca según `JWT_EXPIRES_SECONDS` (1 h por
defecto). El rol que decide el acceso es el de la base de datos, no el del token. No existe un
endpoint para promover a administrador.

## 2. Catálogo

```bash
curl $API/templates -H "Authorization: Bearer $TOKEN"   # plantillas activas
curl $API/flavors   -H "Authorization: Bearer $TOKEN"   # flavors activos
```

```powershell
Invoke-RestMethod -Uri "$API/templates" -Headers $H
Invoke-RestMethod -Uri "$API/flavors" -Headers $H
```

El flavor es la **quota total** del namespace del testbed (no por función de red). `small`:
2 CPU, 4Gi, 15 pods; `medium`: 4 CPU, 8Gi, 20 pods.

## 3. Crear un testbed

```bash
curl -X POST $API/testbeds -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{
  "name": "lab-uno",
  "template_id": 1,
  "flavor_id": "small",
  "network_config": {
    "mcc": "999", "mnc": "70", "tac": 1,
    "slices": [{"sst": 1, "sd": "000001"}],
    "dnn": "internet",
    "ue_subnet": "10.45.0.0/16",
    "allowed_ran_cidr": "10.99.0.0/24",
    "subscribers": [{"imsi": "999700000000001"}]
  }
}'
```

En PowerShell, el cuerpo va en un archivo y la respuesta se guarda **fuera del repositorio**
(contiene las claves generadas):

```powershell
New-Item -ItemType Directory -Force ..\ran-lab | Out-Null
@'
{"name": "lab-uno", "template_id": 1, "flavor_id": "small",
 "network_config": {"mcc": "999", "mnc": "70", "tac": 1,
   "slices": [{"sst": 1, "sd": "000001"}], "dnn": "internet",
   "ue_subnet": "10.45.0.0/16", "allowed_ran_cidr": "10.99.0.0/24",
   "subscribers": [{"imsi": "999700000000001"}]}}
'@ | Out-File -Encoding ascii ..\ran-lab\pedido.json
$tb = Invoke-RestMethod -Method Post -Uri "$API/testbeds" -Headers $H -ContentType "application/json" -InFile ..\ran-lab\pedido.json
$tb | ConvertTo-Json -Depth 6 | Out-File -Encoding utf8 ..\ran-lab\testbed.json
$ID = $tb.id
```

| Campo | Regla |
|---|---|
| `name` | `^[a-z0-9-]{3,30}$`; único entre tus testbeds, **incluidos los eliminados** |
| `template_id`, `flavor_id` | Existentes y activos |
| `mcc` / `mnc` | 3 dígitos / 2 o 3 dígitos (cadenas) |
| `tac` | 1 … 16777215 |
| `slices` | 1 a 8; `sst` 1…255; `sd` opcional, 6 hexadecimales. Los suscriptores usan la primera; una primera slice con `sst` distinto de 1 **sin** `sd` no la admite la plantilla (el testbed acaba en `ERROR`) |
| `dnn` | Formato de nombre de host |
| `ue_subnet` | CIDR IPv4 de red (bits de host a 0); no puede solaparse con las redes del clúster |
| `allowed_ran_cidr` | Opcional. Desde dónde se admite NGAP y GTP-U (solo se aplica en `dedicated-ip`). CIDR de red, sin solaparse con las redes del clúster. No se puede cambiar después. Por defecto, `RAN_DEFAULT_CIDR` |
| `subscribers` | 1 a 10; `imsi` de 15 dígitos que empiece por `mcc`+`mnc`, sin repetir |
| `k`, `opc` | Opcionales, 32 hexadecimales; se envían los dos o ninguno |

### Respuesta `202` y claves K/OPc

La respuesta es inmediata; el despliegue sigue en segundo plano.

```json
{
  "id": "…", "name": "lab-uno", "state": "PENDING", "namespace": "tb-1-1a2b3c4d",
  "template_id": 1, "flavor_id": "small", "created_at": "…",
  "subscribers": [
    {"imsi": "999700000000001", "k": "<32 hex>", "opc": "<32 hex>", "generated": true}
  ],
  "links": {"self": "/testbeds/…", "connection_info": "/testbeds/…/connection-info"}
}
```

**Las claves generadas se devuelven una sola vez.** `subscribers` solo contiene los
suscriptores que llegaron sin claves. El motor no las guarda: ni `GET` ni `connection-info`
las muestran. Si las pierdes, elimina el testbed y crea otro. Las claves que tú enviaste no se
repiten en la respuesta.

### Orden de los rechazos

Si una petición incumple varias reglas, se informa la primera en este orden:

1. `401` sin token válido.
2. `422 VALIDATION_ERROR` (formato del cuerpo).
3. `404 TEMPLATE_NOT_FOUND` / `FLAVOR_NOT_FOUND`.
4. `422 INVALID_NETWORK_CONFIG` (solapes con las redes del clúster).
5. `409 USER_QUOTA_EXCEEDED`.
6. `409 NAME_ALREADY_EXISTS`.
7. `409 INSUFFICIENT_CLUSTER_CAPACITY` (o `503 CLUSTER_UNAVAILABLE`).
8. `409 IP_POOL_EXHAUSTED` (en `hostport`, `IP_POOL_CONFLICT`).

Un rechazo no crea el testbed. No hay cola de espera: reintenta más tarde.

## 4. Ciclo de vida

```
PENDING → CREATING → ACTIVE → DELETING → TERMINATED
   └─────────┴──────────────────┴──→ ERROR ──→ DELETING
```

| Estado | Significado |
|---|---|
| `PENDING` | Aceptado; puede esperar turno si ya hay `MAX_CONCURRENT_DEPLOYS` despliegues |
| `CREATING` | Namespace, aislamiento y `helm install --wait` |
| `ACTIVE` | Core desplegado, suscriptores cargados y listo para registrar UEs |
| `ERROR` | Falló; ver `state_reason`. El motor ya intentó deshacer el despliegue. Sigue contando para tus límites hasta que lo elimines |
| `DELETING` | Eliminación en curso |
| `TERMINATED` | Eliminado. Es un borrado lógico: el testbed sigue en los listados |

**Qué garantiza `TERMINATED`:** el release se desinstaló y se pidió borrar el namespace;
Kubernetes **termina de borrarlo después**. La IP queda libre para el motor desde ese momento.

Un `PENDING → ERROR` con `state_reason` = `interrupted by restart` significa que el motor se
reinició antes de empezar el despliegue.

## 5. Consultar un testbed

```bash
curl $API/testbeds/$ID -H "Authorization: Bearer $TOKEN"
```

```powershell
Invoke-RestMethod -Uri "$API/testbeds/$ID" -Headers $H | ConvertTo-Json -Depth 6
```

Además de los datos del testbed (`network_config` sin claves), devuelve:

| Campo | Contenido |
|---|---|
| `state`, `state_reason` | Estado y motivo del último fallo |
| `external_ip` | IP asignada (`dedicated-ip`) o la del nodo (`hostport`) |
| `health` | Solo en `ACTIVE`, calculado en el momento (nunca se guarda). `null` en otros estados |
| `unhealthy_pods` | Pods de funciones de red que no están `Ready` |
| `pods` | `name`, `cnf`, `kind` (`cnf` o `job`), `phase`, `ready`, `pod_ip`, `restart_count` |
| `services` | `cnf`, `cluster_ip`, `ports` |

| `health` | Cuándo |
|---|---|
| `HEALTHY` | Todos los pods de funciones de red están `Ready` (los de Jobs completados no cuentan) |
| `DEGRADED` | Alguno no lo está, o no hay ninguno |
| `UNKNOWN` | El namespace ya no existe o el clúster no responde |

**Para interpretar trazas:** `pods` y `services` son un mapa interno en vivo. Las IPs de pod y
de Service solo tienen sentido dentro del clúster; sirven para identificar en una captura qué
función de red es cada extremo (SBI, PFCP, N3). Desde fuera del clúster solo se alcanza
`external_ip` en NGAP y GTP-U.

## 6. Listar

```bash
curl $API/testbeds            -H "Authorization: Bearer $TOKEN"   # los tuyos
curl "$API/testbeds?all=true" -H "Authorization: Bearer $TOKEN"   # todos (solo admin)
```

```powershell
Invoke-RestMethod -Uri "$API/testbeds" -Headers $H
Invoke-RestMethod -Uri "$API/testbeds?all=true" -Headers $H
```

Para un estudiante, `all=true` no tiene efecto: ve solo los suyos.

## 7. Conectar una RAN emulada

```bash
curl $API/testbeds/$ID/connection-info -H "Authorization: Bearer $TOKEN"
```

```powershell
Invoke-RestMethod -Uri "$API/testbeds/$ID/connection-info" -Headers $H | ConvertTo-Json -Depth 6
```

```json
{
  "amf_ngap": {"host": "172.30.11.10", "port": 38412, "protocol": "SCTP"},
  "upf_gtpu": {"host": "172.30.11.10", "port": 2152, "protocol": "UDP"},
  "plmn": {"mcc": "999", "mnc": "70"}, "tac": 1,
  "slices": [{"sst": 1, "sd": "000001"}], "dnn": "internet",
  "subscribers": [{"imsi": "999700000000001"}]
}
```

En `hostport`, `host` es la IP del nodo y el puerto NGAP es el NodePort (30412). Solo responde
en `ACTIVE`.

<a id="ueransim"></a>

### UERANSIM (v3.2.6)

El procedimiento completo está en la [guía de instalación, sección 6](instalacion.md#ran-emulada):

- **RAN dentro de la VM** (topología validada): los manifiestos los genera
  `tests/chart/gate/gen_ueransim.py` ([6.1](instalacion.md#ran-en-la-vm)).
- **RAN externa** (no validada, [6.2](instalacion.md#ran-externa)): parte de
  [ueransim/gnb.example.yaml](ueransim/gnb.example.yaml) y
  [ueransim/ue.example.yaml](ueransim/ue.example.yaml), que son para este caso, y sustituye:

| En el archivo | Valor |
|---|---|
| `__POD_IP__` (gNB) | IP local del gNB |
| `__GNB_IP__` (UE) | IP del gNB |
| `amfConfigs` | `amf_ngap.host` y `amf_ngap.port` |
| `mcc`, `mnc`, `tac`, `slices` | los de `connection-info` (`sd` va como entero: `"000001"` → `1`) |
| `supi` | `imsi-<IMSI>` |
| `key`, `op` (`opType: OPC`) | tus K y OPc (las del `POST` o las del `202`) |
| `sessions[].apn`, `slice`, `configured-nssai`, `default-nssai` | `dnn` y la primera slice |

Las claves e IPs de esos archivos son **de ejemplo**. En `dedicated-ip`, la IP del gNB debe
estar dentro de `allowed_ran_cidr` y fuera de la red de pods del clúster. Cada gNB necesita
una IP propia (ambos extremos usan UDP/2152).

```bash
nr-gnb -c gnb.yaml              # en la máquina de la RAN externa
sudo nr-ue -c ue.yaml
ping -I uesimtun0 8.8.8.8
```

## 8. Eliminar

```bash
curl -X DELETE $API/testbeds/$ID -H "Authorization: Bearer $TOKEN"
# 202 {"id":"…","state":"DELETING"}
```

```powershell
Invoke-RestMethod -Method Delete -Uri "$API/testbeds/$ID" -Headers $H
```

Solo desde `ACTIVE` o `ERROR`; en otro estado, `409 INVALID_STATE_TRANSITION`. Consulta el
detalle hasta ver `TERMINATED`.

## 9. Catálogo de errores

Todos los errores del motor tienen la forma `{"detail": "…", "code": "…"}`. Las rutas o
métodos inexistentes responden con el `404`/`405` estándar, solo con `detail`.

| HTTP | `code` | Dónde | Causa |
|---|---|---|---|
| 400 | `CHART_LINT_FAILED` | `POST /templates` | `helm lint`/`template` falla, metadatos ilegibles o versión inválida |
| 400 | `CONTRACT_VERSION_UNSUPPORTED` | `POST /templates` | Falta `annotations.contract` o su versión mayor no es la del motor |
| 401 | `INVALID_CREDENTIALS` | login | Email o contraseña incorrectos |
| 401 | `INVALID_TOKEN` | cualquier ruta protegida | Token ausente, inválido, expirado o de un usuario inexistente |
| 403 | `NOT_ADMIN` | plantillas | Operación reservada a administradores |
| 403 | `NOT_OWNER` | `/testbeds/{id}…` | El testbed es de otro usuario |
| 404 | `TEMPLATE_NOT_FOUND` | crear testbed, borrar plantilla | No existe o está inactiva |
| 404 | `FLAVOR_NOT_FOUND` | crear testbed | No existe o está inactivo |
| 404 | `TESTBED_NOT_FOUND` | `/testbeds/{id}…` | No existe |
| 409 | `EMAIL_ALREADY_EXISTS` | registro | Email ya registrado |
| 409 | `USER_QUOTA_EXCEEDED` | crear testbed | Alcanzaste `MAX_TESTBEDS_PER_USER` testbeds no terminados |
| 409 | `NAME_ALREADY_EXISTS` | crear testbed | Ya usaste ese nombre |
| 409 | `INSUFFICIENT_CLUSTER_CAPACITY` | crear testbed | No cabe; incluye `capacity` |
| 409 | `IP_POOL_EXHAUSTED` | crear testbed | No quedan IPs externas (`dedicated-ip`) |
| 409 | `IP_POOL_CONFLICT` | crear testbed | En `hostport`: ya hay un testbed no terminado (solo cabe uno) |
| 409 | `INVALID_STATE_TRANSITION` | `DELETE` | El estado no permite eliminar |
| 409 | `TESTBED_NOT_ACTIVE` | `connection-info` | Aún no está `ACTIVE` |
| 409 | `TEMPLATE_VERSION_EXISTS` | `POST /templates` | Ya existe ese nombre y versión |
| 413 | `CHART_TOO_LARGE` | `POST /templates` | El `.tgz` supera el máximo |
| 422 | `VALIDATION_ERROR` | cualquier ruta | Cuerpo o parámetros mal formados; `errors` indica los campos (sin repetir lo enviado) |
| 422 | `INVALID_NETWORK_CONFIG` | crear testbed | `ue_subnet` o `allowed_ran_cidr` solapan las redes del clúster |
| 500 | `EXAMPLE_VALUES_MISSING` | `POST /templates` | Faltan los values de ejemplo en `CHARTS_DIR` |
| 503 | `CLUSTER_UNAVAILABLE` | crear testbed | No se pudo consultar la capacidad del clúster |
| 503 | `DB_UNAVAILABLE`, `K8S_UNAVAILABLE` | `GET /healthz` | Base de datos o API de Kubernetes inalcanzables |

Ejemplo del rechazo por capacidad:

```json
{
  "detail": "El clúster no tiene capacidad para un testbed 'small' en este momento. …",
  "code": "INSUFFICIENT_CLUSTER_CAPACITY",
  "capacity": {"requested": {"cpu": "2", "memory": "4Gi"},
               "available": {"cpu": "0", "memory": "631Mi"}}
}
```
