# Problemas frecuentes

Fallos observados al construir y validar el prototipo. `<ns>` es el namespace del testbed
(campo `namespace`). Si ejecutas `kubectl` o `helm` fuera de la VM, necesitas el túnel y el
kubeconfig.

## Despliegue

### `ERROR` con `context deadline exceeded`

`helm --wait` agotó `HELM_TIMEOUT`.

1. **Lee primero el `state_reason`** (`GET /testbeds/{id}`). Si empieza por
   `Service <nombre> sin IP externa`, la causa ya está dicha: MetalLB no asignó la IP (ver
   [AllocationFailed](#allocation-failed)).
2. Si no, revisa los pods y eventos del namespace **antes de borrar el testbed**:

   ```bash
   kubectl -n <ns> get pods
   kubectl -n <ns> get events --sort-by=.lastTimestamp
   ```

   Un `DELETE` no los borra al instante, pero el **rollback automático sí**: cuando el testbed
   aparece en `ERROR`, el motor ya desinstaló el release y pidió borrar el namespace. Si ya no
   hay nada que ver, repite el despliegue y observa mientras está en `CREATING`
   (`kubectl -n <ns> get events --watch`).

| Lo que se ve | Causa | Solución |
|---|---|---|
| `ImagePullBackOff` / `ErrImagePull` | Imagen no disponible en el nodo | Precargarla ([instalacion §3](instalacion.md#imagenes)) |
| Service `LoadBalancer` en `<pending>` | MetalLB no asigna la IP | Ver abajo |
| `FailedCreate … exceeded quota` | La plantilla no cabe en el flavor | Usar un flavor mayor |
| Pods `Pending` por `Insufficient cpu/memory` | El nodo está más ocupado de lo que la admisión contabiliza | Liberar recursos; revisar `SYSTEM_RESERVE_*` |

Para probar fallos sin esperar 10 minutos, usa `HELM_TIMEOUT=120` y reinicia el motor.

### `exceeded quota: limits.cpu` al recrear el pod del UPF

Al recrear el pod, el reemplazo se rechaza durante unos 9 s: el pod viejo sigue contando
mientras termina. Después se admite solo. **No requiere acción** (en `small` el margen de
`limits.cpu` es pequeño). Tras recrear el UPF aplica además [L10](#l10-upf).

<a id="allocation-failed"></a>

### `AllocationFailed` de MetalLB

```bash
kubectl -n <ns> get svc
kubectl -n <ns> describe svc core-amf-ngap
```

| Causa | Solución |
|---|---|
| La IP no pertenece a ningún `IPAddressPool` | Hacer que el pool de MetalLB contenga `EXTERNAL_IP_POOL` |
| La IP sigue en un Service de un namespace que aún se está borrando | Esperar a que desaparezca (`kubectl get ns`) y reintentar |
| `can't change sharing key …, address also in use by …` | La plantilla usa selectores distintos en los dos Services; deben ser idénticos (contrato §9) |
| `service can not have both metallb.io/loadBalancerIPs and svc.Spec.LoadBalancerIP` | La plantilla debe pedir la IP solo por anotación |

## Arranque del motor

<a id="reconcile-aborted"></a>

### `ReconcileAborted` al arrancar (código de salida 3)

El API de Kubernetes no responde (túnel SSH o clúster caído). El proceso sale con código 3
(fallo de arranque de uvicorn) y **ningún testbed cambia de estado**. Levanta el túnel o el
clúster y vuelve a arrancar. Lo mismo aplica si el clúster deja de responder a mitad de la
reconciliación: lo ya resuelto queda y el resto se resuelve en el siguiente arranque.

### `el motor exige un único proceso`

Con `--workers N` mayor que 1, cada worker falla al arrancar y el proceso padre **sale con
código 0**. No te guíes por el código de salida: la señal es ese mensaje en el log. Arranca
con `--workers 1` y revisa que `WORKERS`, `WEB_CONCURRENCY` y `UVICORN_WORKERS` no valgan otra
cosa.

### El motor no arranca por la configuración

El mensaje nombra la variable. Las reglas están en
[guia-admin §4](guia-admin.md#exposicion-y-redes).

## Core 5G y RAN emulada

<a id="l10-upf"></a>

### Las sesiones PDU fallan tras recrear el UPF (L10)

El SMF no se reasocia por PFCP con un pod UPF nuevo, aunque `health` sea `HEALTHY`.

```bash
kubectl -n <ns> rollout restart deployment core-smf
```

Después, recrea los UEs.

### Reiniciar el contenedor de una función de red

Para probar la recuperación (por ejemplo, del AMF): `SIGTERM` al PID 1 del contenedor AMF **no
tiene efecto**. Lo que reinicia el contenedor es `SIGKILL` al proceso de la NF:

```bash
kubectl -n <ns> exec <pod-amf> -- sh -c 'kill -9 $(pidof open5gs-amfd)'
```

`restart_count` sube en 1 y `health` pasa por `DEGRADED` antes de volver a `HEALTHY`. No uses
`kill -9 1`. Para el uso normal, `kubectl -n <ns> rollout restart deployment core-amf` (recrea
el pod).

### UERANSIM no se recupera de una pérdida de radio

Tras una pausa del equipo anfitrión o un corte, UERANSIM v3.2.6 se queda sin recuperar la
radio simulada. Recrea sus pods (o reinicia `nr-gnb` y `nr-ue`). Es una limitación del
simulador, no del core.

<a id="ng-setup"></a>

### El gNB no completa el NG Setup

| Comprobar | |
|---|---|
| La IP del gNB está dentro de `allowed_ran_cidr` y fuera de `POD_CIDR` | NP-4 descarta el resto sin responder |
| PLMN y TAC iguales a los de `connection-info` | El AMF rechaza los ajenos |
| Dirección y puerto de `amf_ngap` | 38412 en `dedicated-ip`; NodePort en `hostport` |
| Un gNB recién recreado con el mismo identificador | El AMF puede conservar la asociación anterior durante un tiempo |

Una asociación SCTP ya establecida sobrevive a un cambio de la NetworkPolicy; prueba los
rechazos siempre con flujos nuevos.

### PFCP Heartbeat sin respuesta (8805/UDP)

Es normal: el UPF de Open5GS **no responde al Heartbeat de un peer no asociado**, ni siquiera
dentro de su propio namespace. Por tanto «sin respuesta» en 8805 **no prueba** que una política
lo esté bloqueando; el bloqueo se verificó con captura de paquetes
([spike-netpol §4.2](spike-netpol.md#g-9)).

## Pruebas E2E

| Síntoma | Causa y solución |
|---|---|
| `CORRIDA INVÁLIDA` | Hueco del latido > 3000 ms (equipo pausado o túnel cortado): repetir |
| Escenario `skipped` | Falta una precondición; ver el motivo con `-rs`. En E2E-1…E2E-5 un `skip` no cuenta como verde |
| Los tests no ven un cambio hecho en la shell | Leen la configuración del motor del archivo `.env` |

## Windows PowerShell 5.1

| Síntoma | Explicación y alternativa |
|---|---|
| Texto rojo `NativeCommandError` al redirigir `stderr` de un binario | Cosmético. Alternativa: `cmd /c "<comando> 2>&1"` |
| Una función llamada `h` (o `H`) no se ejecuta | `h` es alias de `Get-History`; usa otro nombre |
| Error de análisis en `"$var:"` | Escribe `"${var}:"` |
| Archivos ilegibles tras `Tee-Object` o `>` | Escriben UTF-16; usa `Out-File -Encoding utf8` |
| `helm` no encuentra el clúster | Desde el equipo del operador, pasa `--kubeconfig <ruta>` |
| Acentos rotos (`fallÃ³`) en respuestas guardadas | PowerShell 5.1 decodifica el JSON sin `charset` como ISO-8859-1; el motor emite UTF-8 (usa `curl.exe` o PowerShell 7) |

## Limpieza manual

Solo si quedó algo fuera del control del motor (en la VM):

```bash
kubectl get ns | grep -E '^(tb|ran|e2e)-'
kubectl get svc -A | grep LoadBalancer
helm list -A
kubectl get pv
```
