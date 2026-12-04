# Validación del MVP (F1)

> Estado: **completada** — componente (F1a, 12/10/2026) y sistema (F1b, 17/10/2026): los 7
> criterios de éxito del MVP se cumplen con un testbed desplegado por el motor. Insumo directo de la
> sección 3.6.2 de la tesis.
> Criterios: doc maestro §10.3 (1–7) = checklist M-C1…M-C7 del plan de pruebas (gate manual F1a +
> validación MVP).

## 1. Qué se valida y en qué orden

El MVP se valida en dos niveles, en este orden:

| Nivel | Objeto bajo prueba | Cómo se despliega | Estado |
|---|---|---|---|
| **Componente** (gate F1a) | Plantilla `open5gs-core-full` 1.0.0 | `helm install -f valores-prueba.yaml` a mano | ✔ cerrado |
| **Sistema** (validación MVP) | Motor F1b + plantilla | `POST /testbeds` → BackgroundTask → `helm upgrade --install` con values de `ValuesBuilder` | ✔ cerrado |

El nivel de componente aísla los fallos del chart (configuración 5G, exposición, Jobs) de los del
motor (FSM, values, timeouts): si la validación de sistema falla, se sabe que el problema está en
el motor o en los values generados, no en la plantilla. Los criterios 4 y 5 son **criterios de
sistema** (requieren clúster y RAN emulada reales); las pruebas unitarias solo cubren sus
habilitadores (values correctos, connection-info, gating de readiness).

## 2. Entorno

| Elemento | Valor |
|---|---|
| Nodo | VM `k3s-testbed-host`: Ubuntu 24.04.5, 8 vCPU, 15 GiB, VirtualBox sobre Windows con Hyper-V activo |
| Clúster | K3s v1.31.7+k3s1, containerd 2.0.4, runc 1.2.5, Calico 3.28.2 (portmap) |
| Helm | v3.16.4 (en la VM y `helm.exe` en el host del motor) |
| Motor (F1b) | Windows 11, proceso único (`uvicorn --workers 1`), contra el API server de la VM (kubeconfig + reenvío del puerto 6443); suite unitaria 161 tests en verde |
| Plantilla | `open5gs-core-full-1.0.0.tgz` (Open5GS 2.7.5; upstream Gradiant `3f998fb`) |
| RAN emulada | UERANSIM v3.2.6 (`gradiant/ueransim:3.2.6`), gNB + 1 UE por suscriptor como pods en el namespace `ueransim` |
| Imágenes | todas precargadas (`images_preload`); sin acceso a registro durante el despliegue |
| Validez | latido de 1 s durante cada gate; corrida inválida si hay un hueco > 3000 ms (congelamiento del anfitrión, ver §6) |

<a id="resultados-por-criterio"></a>

## 3. Resultados por criterio

Leyenda: ✔ verificado · ◐ verificado solo a nivel de componente.

| # | Criterio (§10.3) | Componente (F1a) | Sistema (F1b) | Evidencia |
|---|---|---|---|---|
| M-C1 | `POST /testbeds` → 202 en < 2 s; PENDING→CREATING→ACTIVE sin intervención | — (no aplica al chart) | ✔ 202 en **28 ms**; progresión hasta ACTIVE sin intervención | `evidencia/f1b-api/01-*.json`, `02-get-detalle.json` |
| M-C2 | Todos los pods del core Running/Ready | ✔ 12 pods Ready; Jobs Completed (gate-install 23/0) | ✔ 12 pods CNF `Running`/`ready` con 0 reinicios; pods `subscribers` y `core-ready` en `Succeeded` (`kind: job`) | `evidencia/20261012-035655/`; `evidencia/f1b-api/02-get-detalle.json` |
| M-C3 | 202 → ACTIVE ≤ 10 min (imágenes precargadas) | ✔ `helm install --wait` 72 s; T_total 38 s (2 subs) / 41 s (10 subs) | ✔ **50 s** (`created_at` 23:06:20 → `updated_at` 23:07:10) | ídem + `docs/experimento-aprovisionamiento.md` |
| M-C4 | gNB UERANSIM externo: NG Setup con el AMF vía NodePort | ✔ NG Setup a `10.0.2.15:30412/SCTP` | ✔ NG Setup contra la dirección de `connection-info` (`10.0.2.15:30412/SCTP`) | `evidencia/ueransim-20261017-231228/` (gate 22/0, `gate.pcap`) |
| M-C5 | UE con IMSI aprovisionado: registro 5G + sesión PDU con IP de `ue_subnet` + ping por `uesimtun` | ✔ 2 UEs (gate 22/0) | ✔ 2 UEs registrados (5G-AKA) con sesión PDU: 10.45.0.2 y 10.45.0.3 ∈ 10.45.0.0/16; ping a gateway, pod del clúster e Internet con 0 % de pérdida. **UE2 con claves K/OPc generadas por el motor** (devueltas en el 202, idénticas a las del release) | ídem; `evidencia/f1b-api/01-post-202.json` |
| M-C6 | `DELETE` → TERMINATED; namespace, pods, Services, PVC y PV desaparecen | ◐ indicio: ciclos install/uninstall del experimento | ✔ 202 → TERMINATED; sin namespace `tb-*`, PVC, PV ni release | `evidencia/f1b-api/04-*.json`, `05-*.json`, `f1b-mc6-limpieza.txt` |
| M-C7 | Fallo inyectado (imagen inexistente) → ERROR con `state_reason`; rollback deja el clúster limpio | ◐ values inválidos abortan antes de crear recursos (`template-contract.md` §3) | ✔ plantilla `1.0.0-badimage` (UPF con imagen inexistente), `HELM_TIMEOUT=120`: ERROR a los 2 min 08 s con `state_reason` = `HelmError: helm upgrade --install … context deadline exceeded`; sin namespace, release ni PV residuales | `evidencia/f1b-api/06-get-error.json`, `f1b-mc7-limpieza.txt` |

### 3.1 Detalle del nivel de componente (F1a)

**Gate de instalación** (`tests/gate-install.sh`, 23 PASS / 0 FAIL):
- Verificaciones estáticas: `verify_contract.py`, `verify_robustness.py`, `helm lint`, `helm template`.
- Instalación con `--wait` (incluye hooks); 12 pods Ready; Jobs Completed.
- Suscriptores en MongoDB = 2 (sin K/OPc en specs de Pod); PFCP asociado y estable (0 de-associated).
- UPF con uid 999 y `CapEff=0`; MongoDB sin fallos de probes.

**Gate de plano de usuario** (`tests/gate-ueransim.sh`, 22 PASS / 0 FAIL, corrida válida, latido máx. 1041 ms):

| Interfaz | Verificación | Resultado |
|---|---|---|
| N2 | NG Setup gNB → `10.0.2.15:30412/SCTP` → (DNAT) AMF | ✔ |
| N1/N2 | Registro inicial con 5G-AKA (incluida resincronización SQN) ×2 UEs | ✔ AMF `Registration complete` ×2 |
| N2/N4 | Sesión PDU; `transportLayerAddress` = F-TEID del PFCP = 10.0.2.15 / TEID 0x0a9c | ✔ |
| N3 | GTP-U gNB → `10.0.2.15:2152` → (DNAT hostPort) UPF; ping a 10.45.0.1 | ✔ 0 % pérdida ×2 |
| N6 | UE → pod del clúster y → 8.8.8.8 vía MASQUERADE del UPF | ✔ 0 % pérdida ×2 |
| — | Tiempo `kubectl apply` de UERANSIM → UEs con sesión | 6 s |

### 3.2 Detalle del nivel de sistema (F1b, 17/10/2026)

Testbed `mvp-val-1` (namespace `tb-1-cfd0c950`, release `core`), PLMN 999/70, slice 1/000001,
DNN `internet`, `ue_subnet` 10.45.0.0/16; suscriptor 1 con K/OPc propias y suscriptor 2 **sin
claves** (las generó el motor).

| Comprobación | Resultado |
|---|---|
| Respuesta del `POST` | 202 en 28 ms; `subscribers` del 202 contiene **solo** el IMSI …002 con `generated: true` |
| Claves generadas → core | Las K/OPc del 202 coinciden con las del release (`helm get values`) y el UE2 se registró con ellas |
| Secretos fuera de la API | `GET` (`network_config`) y `connection-info` muestran solo IMSIs; K/OPc ausentes |
| `connection-info` | NGAP `10.0.2.15:30412/SCTP`, GTP-U `10.0.2.15:2152/UDP`, PLMN/TAC/slices/DNN del testbed |
| Mapa interno del `GET` | 14 pods (12 `cnf` + 2 `job`) con IP, `ready` y `restart_count`; 17 Services, incluido el PFCP del UPF headless (`cluster_ip: "None"`) y el NGAP con `node_port` 30412 |
| Gate UERANSIM sobre el testbed del motor | 22 PASS / 0 FAIL; latido máx. 1055 ms (corrida válida); UEs con sesión 14 s después de `kubectl apply` |
| Eliminación | 202 → TERMINATED; clúster sin residuos (ns, PVC, PV, release) |
| Fallo inyectado | ERROR en 2 min 08 s con `state_reason` legible; rollback completo |

## 4. Procedimiento para la validación de sistema (ejecutado el 17/10/2026)

1. Desinstalar el testbed manual (`helm uninstall tb1 -n tb-prueba; kubectl delete ns tb-prueba`).
2. Arrancar el motor; `POST /auth/login`; `POST /testbeds` con la misma configuración que
   `valores-prueba.yaml` (PLMN 999/70, 2 suscriptores). Registrar el tiempo de respuesta (M-C1).
3. Sondear `GET /testbeds/{id}` hasta `ACTIVE`; registrar `created_at` → `updated_at` (M-C3).
4. `kubectl get pods -n <ns>` (M-C2).
5. Plano de usuario contra el testbed del motor (M-C4, M-C5): el gate lee la configuración del
   propio release, así que solo cambian el namespace y el nombre del release:
   ```bash
   sudo -v && NS=<namespace del testbed> REL=core bash tests/gate-ueransim.sh   # release fijo "core" (doc maestro 4.3)
   ```
   El gate configura UERANSIM con `helm get values`; para el informe, contrastar además con
   `GET /testbeds/{id}/connection-info` (debe dar la misma dirección y puertos).
6. `DELETE /testbeds/{id}` → esperar TERMINATED; `kubectl get ns`, `kubectl get pvc -A`, `kubectl get pv` (M-C6).
7. `POST /testbeds` con una plantilla de prueba que referencia una imagen inexistente → ERROR con
   `state_reason`; verificar que no quedan namespace ni release (M-C7).

M-C2 se comprobó con el mapa interno del `GET` y `kubectl`; no se usó un modo de solo verificación de
`gate-install.sh` (queda como mejora opcional para F6). El gate de UERANSIM se ejecutó desde la copia de
los scripts en la VM. La plantilla del paso 7 es `open5gs-core-full-1.0.0-badimage.tgz` (sha256
`1ea772e0…`, `upf.image.tag: no-existe`), registrada como segunda plantilla solo para esta prueba.

## 5. Conclusión

Los siete criterios de éxito del MVP (doc maestro §10.3) se cumplen. A nivel de componente, la
plantilla despliega un core Open5GS completo que acepta un gNB y UEs externos por la dirección de
exposición y cursa tráfico de usuario extremo a extremo; a nivel de sistema, el motor lo orquesta
sin intervención manual: responde en milisegundos, deja el testbed ACTIVE en menos de un minuto,
entrega la información de conexión (y las claves que generó), elimina el testbed sin residuos y,
ante un fallo de despliegue, termina en ERROR con un motivo legible y deja el clúster limpio.
**Viabilidad técnica del MVP demostrada** → luz verde a la extensión incremental (capítulo 4).

## 6. Amenazas a la validez y limitaciones conocidas

- **Congelamientos del anfitrión** (Hyper-V + VirtualBox) en ejecuciones desatendidas: se controlan
  con el criterio del latido; un intento del gate (19/2) se invalidó por esta causa y se repitió.
  El core se recuperó solo (re-registro en el NRF en ≈2,4 s).
- **UERANSIM v3.2.6 no se recupera de una pérdida de radio simulada**: tras un congelamiento hay que
  recrear sus pods (limitación del simulador, no del core).
- **Un solo testbed por nodo en modo hostport** (NodePort 30412 y hostPort 2152 únicos): es el
  alcance del MVP; la concurrencia llega con MetalLB en F4.
- **Baja aislada del SMF en el NRF (F1b):** durante la corrida de sistema, el NRF dio de baja solo al
  SMF por falta de heartbeat (23:12:02) y este se re-registró en 2,1 s, ~30 s antes de iniciar el
  tráfico del gate; no afectó a ningún criterio. A diferencia del congelamiento de F1a, no afectó a
  todas las NFs a la vez y el latido aún no estaba activo, así que la causa no se puede determinar
  (pausa breve del anfitrión o retraso puntual del SMF). Si se repite, revisar el *throttling* de CPU
  del SMF.
- **Codificación en el cliente:** el `state_reason` de M-C7 aparece como "fallÃ³" en el JSON guardado
  desde Windows PowerShell 5.1, que decodifica respuestas `application/json` sin `charset` como
  ISO-8859-1. Es un artefacto del cliente de prueba, no del motor: leído directamente de la DB, el
  valor es "falló" (`ascii()` → `fall\xf3`, UTF-8 correcto). Un cliente UTF-8 (curl, Python,
  PowerShell 7) lo muestra correcto. Copia de la DB de esta validación conservada fuera del
  repositorio (`evidencia/f1b-api/orchestrator-mvp-20261017.db`).
- **Tiempos absolutos** propios de una VM anidada en un portátil; la comparación relativa (batch vs
  dbctl) es lo transferible.
