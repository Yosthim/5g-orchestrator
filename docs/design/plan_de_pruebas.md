# Plan de Pruebas Unitarias y de Integración — por Fases (F0→F7)

> **Revisión 16/11/2026.** Incorpora los casos derivados de la revisión de las specs F2–F7 y de F4a (spike de entrada, chart 1.1.0 en `dedicated-ip`): validación de plantillas con `lint` + `template` en los dos modos, `allowed_ran_cidr` sin solaparse con las redes del clúster, pods de Jobs hook en `health` y Reconciler, gate F4a, E2E-2/E2E-3 alineados con A6-2/A6-3 y E2E-7. Los casos nuevos o precisados llevan la marca **(16/11)**.

Complementa las specs `spec-fase-N.md`. Trazabilidad: todo caso referencia al menos un criterio de aceptación. Los criterios de aceptación se definen en el doc maestro y este plan solo los referencia: **C1–C7** para el MVP (sección 10.3) y **A2-1…A7-3** para la solución completa (sección 10.4). Los criterios A0-n del andamiaje se definen aquí porque no son criterios de aceptación de la solución. Un puñado de tests traza además a decisiones cerradas del apéndice del doc maestro (notación `D#n`).

**Niveles:** `[U]` unitario (pytest, sin clúster) · `[I]` integración (`@pytest.mark.integration`, clúster real) · `[M]` verificación manual documentada.

**Estrategia de mocking (aplica a todo el plan, sección 8 del doc maestro):**
- `FakeK8sClient` (in-memory, inyectado vía `dependency_overrides`/constructor): `namespaces: dict[str, labels]`, `pods_by_ns: dict[str, list[PodStatus]]`, `services_by_ns`, `allocatable` (F5+), y `fail_on: set[str]` — si un nombre de método está en `fail_on`, ese método lanza `ApiException(500)`; `get_pods_status` sobre ns inexistente lanza `NamespaceNotFound`. Registra el **orden de llamadas** en `call_log: list[str]` (clave para tests de secuencia). Desde F4 guarda además los objetos recibidos en `quotas`, `limit_ranges` y `netpols` por namespace **(16/11)**.
- `FakeHelmClient`: `install_result ∈ {ok, error, timeout}`; captura `last_values`, `last_release`, `last_namespace`; `uninstall` registra llamada y tolera "not found". Desde F3, `lint_result` y `template_result` configurables y registro de los archivos de values con los que se llamó a cada uno **(16/11)**.
- `HelmClient` real: se testea aparte con `unittest.mock.patch("subprocess.run")`.
- BackgroundTasks: el `TestClient` de Starlette ejecuta las tareas de background sincrónicamente al cerrar la respuesta → los tests de flujo POST verifican el estado final tras la request. Los tests del `OrchestrationService` lo invocan directo (sin HTTP).
- DB: SQLite in-memory por test (`Base.metadata.create_all`).

**Validez de las corridas en clúster `[I]`/`[M]` (16/11):** latido de 1 s durante toda la corrida; un hueco > 3000 ms la invalida (congelamiento del anfitrión) y se repite. Las pruebas negativas de red se hacen siempre con flujos nuevos.

---

## FASE 0 — Andamiaje

**Criterios de aceptación:** A0-1: la app arranca y `GET /healthz` responde 200 con `db:true, k8s:true`. A0-2: fallo de DB o de K8s → 503 con `code`. A0-3: `alembic upgrade head` crea las 4 tablas con sus constraints (UNIQUEs e índice parcial de `external_ip`).

| Test | Nivel | Criterio | Verifica | Mock K8s |
|---|---|---|---|---|
| test_healthz_ok | U | A0-1 | 200 y payload `{status, db, k8s}` | Fake con `ping()→True` |
| test_healthz_k8s_down_503 | U | A0-2 | 503 + `code` | Fake con `ping()→False` |
| test_healthz_db_down_503 | U | A0-2 | 503 si la sesión falla | Fake normal; se rompe `get_db` |
| test_migration_creates_schema | U | A0-3 | tablas+constraints via inspector de SQLAlchemy sobre DB migrada | n/a |

---

## FASE 1 — MVP (lista completa)

Criterios C1–C7 (doc maestro 10.3). Nota de alcance: **C2–C5 son criterios de sistema** (clúster + emulador RAN reales; UERANSIM principal, srsRAN opcional); las pruebas unitarias verifican los *habilitadores* de esos criterios (values correctos, gating de readiness, endpoints de conexión), y su verificación plena es el gate manual de F1a + la validación manual del MVP (checklist al final de esta fase).

### Unitarios — autenticación y validación

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_login_ok | C1 (habilitador) | seed user → 200 + JWT decodificable (sub, role, exp, iss) | no interviene |
| test_login_wrong_password_401 | C1 (hab.) | 401 con credencial inválida | no interviene |
| test_expired_token_401 | C1 (hab.) | token con `exp` pasado → 401 en endpoint protegido | no interviene |
| test_schema_invalid_mcc_mnc_422 | C4/C5 (hab.) | mcc≠3 dígitos / mnc∉{2,3} → 422 | no interviene |
| test_schema_imsi_plmn_mismatch_422 | C5 (hab.) | imsi que no empieza con mcc+mnc → 422 (evita UE irregistrable) | no interviene |
| test_schema_k_opc_format_422 | C5 (hab.) | k/opc no-hex o ≠32 chars → 422; solo una de las dos → 422 (pareja opcional) | no interviene |
| test_schema_max_subscribers_422 | C1 | 11 subscribers → 422 | no interviene |
| test_schema_bad_name_422 | C1 | nombre fuera de `^[a-z0-9-]{3,30}$` → 422 | no interviene |
| test_schema_bad_ue_subnet_422 | C5 (hab.) | ue_subnet no-CIDR → 422 | no interviene |

### Unitarios — creación y flujo de despliegue

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_post_testbed_202_pending | C1 | 202 inmediato, body con id/state=PENDING/namespace `tb-{uid}-{8}` | Fake sin llamadas aún (la tarea corre después) |
| test_post_persists_row_before_task | C1 | fila en DB con state PENDING, `external_ip=NODE_IP`, network_config SIN k/opc | Fake; se inspecciona DB antes de ejecutar tarea |
| test_post_duplicate_name_409 | C1 | UNIQUE(user,name) → 409 NAME_ALREADY_EXISTS | no interviene |
| test_post_second_active_409 | C1 | índice parcial external_ip (hostport) → 409 IP_POOL_CONFLICT con un testbed no terminal existente | no interviene |
| test_deploy_happy_path_active | C1, C2 | secuencia: transition CREATING → `create_namespace` (labels managed-by/testbed-id/owner-id) → `helm.install` → pods listos (CNF Ready; pods de Jobs hook `Succeeded`) → ACTIVE | Fake: `pods_by_ns` con CNF ready + pods `kind=job` en Succeeded; FakeHelm ok; asserts sobre `call_log` y `last_values` |
| test_deploy_order_ns_before_helm | C1 | `call_log`: create_namespace precede a install | Fake (call_log) |
| test_deploy_pods_not_ready_error | C2 | helm ok pero un pod not-ready → ERROR + rollback | Fake: `pods_by_ns` con un pod ready=False |
| test_deploy_helm_error_rollback | C7 | FakeHelm `error` → uninstall + delete_namespace llamados, state ERROR, state_reason truncado ≤1000 | Fake registra rollback en call_log |
| test_deploy_helm_timeout_error | C7 | FakeHelm `timeout` → mismo camino de ERROR | Fake |
| test_deploy_ns_create_fails_error | C7 | `fail_on={create_namespace}` → ERROR sin llamar a helm | Fake con fail_on |
| test_rollback_tolerates_missing_ns | C7 | rollback con ns inexistente no lanza (idempotente) | Fake: delete_namespace 404→ok |

### Unitarios — FSM

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_fsm_all_valid_transitions | C1, C6 | tabla 6.2 completa transita | n/a (solo DB) |
| test_fsm_invalid_raises | C6 | p.ej. ACTIVE→CREATING lanza InvalidTransition | n/a |
| test_fsm_optimistic_guard | C1 | `transition(expected=X)` con estado real Y → False, 0 filas | n/a |

### Unitarios — consulta y mapa interno

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_get_detail_active_pods_services | C2 | GET con ACTIVE incluye pods(pod_ip,cnf,ready,restart_count) + services(cluster_ip,ports,node_port) | Fake: pods_by_ns + services_by_ns poblados |
| test_get_detail_non_active_no_live_query | C1 | state≠ACTIVE → no se llama get_pods_status | Fake (call_log vacío) |
| test_get_detail_ns_missing_empty_lists | C6 | NamespaceNotFound → pods=[], services=[], sin 500 | Fake lanza NamespaceNotFound |
| test_get_detail_echo_without_secrets | D#9 | network_config eco sin k/opc | Fake |

### Unitarios — eliminación

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_delete_202_deleting | C6 | 202, state DELETING, tarea encolada | Fake |
| test_delete_task_order_and_terminated | C6 | uninstall → delete_namespace → TERMINATED + deleted_at | Fake (call_log) |
| test_delete_while_creating_409 | C6 | 409 INVALID_STATE_TRANSITION | Fake |
| test_delete_terminated_409 | C6 | repetir DELETE sobre TERMINATED → 409 | Fake |
| test_delete_from_error_ok | C7 | ERROR→DELETING permitido; limpia clúster | Fake |

### Unitarios — connection-info y HelmClient real

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_conninfo_hostport_values | C4, C5 | host=NODE_IP, ngap port=30412, gtpu port=2152, plmn/tac/slices/dnn eco | Fake |
| test_conninfo_not_active_409 | C4 | 409 fuera de ACTIVE | Fake |
| test_conninfo_only_imsis | D#9 | subscribers solo con imsi | Fake |
| test_values_builder_golden_hostport | C4, C5 | dict EXACTO del contrato v1.0 (global.*, **global.exposure**.mode/address/ngapNodePort, subscribers con k/opc en la raíz) | función pura, sin mocks |
| test_helmclient_argv | C1, C3 | subprocess.run recibe `upgrade --install -n <ns> -f <tmp> --wait --timeout` | patch subprocess.run |
| test_helmclient_rc_nonzero_raises | C7 | returncode≠0 → HelmError(stderr) | patch subprocess.run |
| test_helmclient_uninstall_not_found_ok | C6 | rc de "release: not found" no lanza | patch subprocess.run |

### Unitarios — añadidos tras la adaptación de la plantilla (detalle en spec-fase-1 §5)

| Test | Criterio | Verifica | Mock K8s |
|---|---|---|---|
| test_schema_ue_subnet_host_bits_422 / _overlaps_cluster_422 | C5 (hab.) | ue_subnet que no es dirección de red o solapa POD_CIDR/SERVICE_CIDR → 422 | no interviene |
| test_schema_duplicate_imsi_422 | C5 (hab.) | IMSI repetido → 422 | no interviene |
| test_create_generates_missing_keys | C5, D#9 | suscriptor sin k/opc → claves generadas devueltas una vez en el 202 (`generated: true`) | Fake |
| test_create_does_not_echo_user_keys | D#9 | claves enviadas por el usuario no aparecen en el 202 | Fake |
| test_generated_keys_not_persisted | D#9 | ni DB, ni GET, ni connection-info contienen k/opc | Fake |
| test_deploy_receives_full_subscribers | C5 | la tarea recibe los suscriptores con claves (en memoria) y `last_values` las contiene | Fake + FakeHelm |
| test_deploy_accepts_succeeded_job_pods / test_deploy_job_failed_goes_error | C2, C7 | pods de Jobs hook: `Succeeded` → ACTIVE; `Failed` → ERROR + rollback | Fake |
| test_helmclient_env_kubeconfig / _lint_template_argv / _utf8_stderr / _values_tempfile_removed | C1, C7 | KUBECONFIG en env; lint y template con `-f values`; stderr UTF-8 íntegro; archivo temporal borrado también si helm falla | patch subprocess.run |
| test_seed_rejects_template_when_template_fails | C7 | `template` falla ⇒ la plantilla no se registra | FakeHelm |

### Gate manual F1a + validación MVP `[M]`

Checklist trazado 1-a-1 con 10.3 (se documenta en `docs/validacion-mvp.md` con evidencia: logs/`kubectl`/timestamps):
M-C1 respuesta 202 <2 s y progresión sin intervención · M-C2 `kubectl get pods -n tb-*` todo Running/Ready · M-C3 202→ACTIVE ≤10 min (imágenes pre-cargadas) · M-C4 NG Setup exitoso en logs del AMF con el gNB de UERANSIM · M-C5 registro UE + sesión PDU + ping por la interfaz uesimtun de UERANSIM (opcional: repetir con srsRAN ZMQ como demostración) · M-C6 DELETE → namespace, svc y PVC desaparecen, y también el PV (`kubectl get pv`) · M-C7 despliegue con imagen inexistente → ERROR + clúster limpio.

**(18/11) Alcance de la validación por versión del chart:** el MVP se validó en clúster con la plantilla 1.0.0 en `hostport` (gates 23/0 y 22/0, tag `v0.1-mvp`). La 1.1.0, que añade una etiqueta a los pods AMF y UPF también en `hostport`, se valida en clúster en `dedicated-ip` (F4a) y en `hostport` solo a nivel de render (`verificar-chart-1.1.0.sh`: sin regresión de exposición). No se repiten los gates de F1 en `hostport` con la 1.1.0.

---

## FASE 2 — Multiusuario (solo nuevos/modificados)

**Criterios (doc maestro 10.4):** A2-1 registro y login · A2-2 propiedad de testbeds · A2-3 límite por usuario · A2-4 listado propio/admin · A2-5 operaciones de admin.

| Test | Nivel | Criterio | Verifica | Mock K8s |
|---|---|---|---|---|
| test_register_ok / test_register_duplicate_409 | U | A2-1 | 201 role=student / 409 | no interviene |
| test_register_email_case_insensitive_409 **(16/11)** | U | A2-1 | `A@x.pe` tras registrar `a@x.pe` → 409 (email normalizado a minúsculas) | no interviene |
| test_register_integrity_race_409 **(16/11)** | U | A2-1 | `IntegrityError` forzado en el INSERT → 409 `EMAIL_ALREADY_EXISTS`, no 500 | no interviene |
| test_users_me | U | A2-1 | perfil del token | no interviene |
| test_get_foreign_testbed_403 (+delete,+conninfo) | U | A2-2 | 403 NOT_OWNER con user2 | Fake |
| test_admin_can_access_any | U | A2-2 | admin pasa ownership | Fake |
| test_role_read_from_db_not_token **(16/11)** | U | A2-2, A2-5 | token con `role: admin` de un usuario cuya fila es `student` → 403 | Fake |
| test_user_quota_exceeded_409 | U | A2-3 | 2 no-terminales → tercero 409. Las filas de apoyo se insertan con `external_ip` distintas: el índice único impide dos no terminales con la IP del nodo **(16/11)** | Fake |
| test_quota_checked_before_ip_conflict **(16/11)** | U | A2-3 | usuario en el límite y además IP ocupada → 409 `USER_QUOTA_EXCEEDED` (no `IP_POOL_CONFLICT`) | Fake |
| test_terminated_not_counted_in_quota | U | A2-3 | TERMINATED libera cupo | Fake |
| test_list_own_only / test_list_all_admin | U | A2-4 | filtrado por owner; `?all` solo admin | Fake |
| test_namespace_includes_user_id | U (M) | A2-2 | `tb-{user.id}-…` por usuario correcto | Fake |

---

## FASE 3 — Plantillas y Flavors (solo nuevos)

**Criterios (doc maestro 10.4):** A3-1 registro de plantilla conforme (lint + template) · A3-2 rechazo sin residuos · A3-3 duplicado · A3-4 plantilla desactivada · A3-5 flavors (en F3 llega a values/DB; la quota, en F4).

| Test | Nivel | Criterio | Verifica | Mock K8s/Helm |
|---|---|---|---|---|
| test_template_register_ok | U | A3-1 | 201; FakeHelm.lint+template+show_chart llamados; tgz movido a CHARTS_DIR (tmp_path) | FakeHelm ok |
| test_template_register_validates_both_modes **(16/11)** | U | A3-1 | `lint` y `template` se llaman con los dos archivos de values de ejemplo (`hostport` y `dedicated-ip`) | FakeHelm registra los values |
| test_template_lint_fails_400 / test_template_template_fails_400 | U | A3-2 | 400; sin fila; sin archivo (tampoco el temporal) | FakeHelm.lint o .template → HelmError |
| test_template_fails_in_dedicated_only_400 **(16/11)** | U | A3-2 | `template` pasa con values `hostport` y falla con `dedicated-ip` → 400, sin residuos | FakeHelm con resultado por archivo de values |
| test_template_contract_major_unsupported_400 **(16/11)** | U | A3-1 | `annotations.contract: "2.0"` → 400 `CONTRACT_VERSION_UNSUPPORTED`; `"1.1"` → acepta. Sin anotación: comportamiento pendiente de decisión (spec-fase-3 §5) | FakeHelm.show_chart con anotación |
| test_template_duplicate_409 | U | A3-3 | UNIQUE(name,version); el tgz ya registrado no se sobrescribe **(16/11)** | FakeHelm |
| test_template_upload_too_large_4xx **(16/11)** | U | A3-2 | subida por encima del máximo → rechazo sin escribir en CHARTS_DIR | — |
| test_template_register_requires_admin_403 | U | A2-5 | student → 403 | — |
| test_template_deactivate_blocks_deploy | U | A3-4 | DELETE template → POST /testbeds con ese id → 404; el tgz permanece **(16/11)** | Fake |
| test_flavors_listed / test_deploy_uses_selected_flavor | U | A3-5 | GET /flavors; flavor_id persiste y llega como argumento a build_values. No se espera ninguna clave de flavor en `last_values`: el contrato no la tiene **(16/11)** | Fake+FakeHelm(last_values) |

---

## FASE 4 — Aislamiento y Multi-Testbed (solo nuevos/modificados)

**Criterios (doc maestro 10.4):** A4-1 objetos de aislamiento · A4-2 orden de aplicación · A4-3 IP dedicada · A4-4 pool agotado · A4-5 modo `dedicated-ip` · A4-6 enforcement del CNI (spike, `[I]`).

La fase se parte en **F4a** (spike + chart 1.1.0 + gate manual, sin código del motor) y **F4b** (motor); detalle en `spec-fase-4.md`.

### F4b — unitarios

| Test | Nivel | Criterio | Verifica | Mock K8s |
|---|---|---|---|---|
| test_quota_object_from_flavor | U | A4-1 | hard: cpu/mem=flavor, pods, pvc=2, storage=5Gi | constructor puro, sin mock |
| test_limitrange_defaults | U | A4-1 | defaults 100m/250m, 128Mi/256Mi | puro |
| test_netpols_np1_to_np5 | U | A4-1 | 5 políticas; NP-4 ipBlock=allowed_ran_cidr y puertos SCTP38412/UDP2152; NP-5 selector upf + except CIDRs. Nombres de 7.2 y `policyTypes` explícito; golden = `tests/chart/spike/np.yaml` **(16/11)** | puro |
| test_netpol_default_cidr_when_absent | U | A4-1 | sin allowed_ran_cidr → RAN_DEFAULT_CIDR | puro |
| test_schema_bad_allowed_cidr_422 | U | A4-1 | CIDR inválido → 422 | — |
| test_schema_allowed_cidr_overlaps_cluster_422 **(16/11)** | U | A4-1 | `allowed_ran_cidr` solapado con POD_CIDR/SERVICE_CIDR (incluido `0.0.0.0/0`) → 422 | — |
| test_schema_allowed_cidr_host_bits_422 **(16/11)** | U | A4-1 | `192.168.1.5/24` → 422 (misma regla que `ue_subnet`) | — |
| test_settings_dedicated_ip_requires_pool **(16/11)** | U | A4-3 | `EXPOSURE_MODE=dedicated-ip` con `EXTERNAL_IP_POOL` vacío, o `RAN_DEFAULT_CIDR` solapado → el motor no arranca | — |
| test_deploy_order_isolation_before_helm | U | A4-2 | call_log: ns→quota→lr→netpol→install | Fake (call_log) |
| test_deploy_isolation_failure_no_helm **(16/11)** | U | A4-2 | `fail_on={apply_network_policies}` → ERROR + rollback, sin `install` | Fake con fail_on |
| test_ipallocator_lowest_free | U | A4-3 | con .60 y .62 ocupadas → .61 | n/a (DB) |
| test_ipallocator_ignores_terminated | U | A4-3 | IP de TERMINATED es reutilizable | n/a |
| test_ipallocator_exhausted_409 | U | A4-4 | pool lleno → 409, sin INSERT | n/a |
| test_ipallocator_hostport_returns_node_ip | U | A4-3 | modo hostport no consume pool | n/a |
| test_post_pool_race_409 **(16/11)** | U | A4-3 | `IntegrityError` sobre `external_ip` → 409 `IP_POOL_CONFLICT`, no 500 (única defensa hasta el lock de F5) | Fake |
| test_values_builder_golden_dedicated_ip | U | A4-5 | global.exposure.mode=dedicated-ip, address=IP asignada; la clave `ngapNodePort` no existe **(16/11)** | puro |
| test_conninfo_dedicated_ip | U (M) | A4-5 | host=IP dedicada, ngap port=38412 | Fake |
| test_two_users_two_testbeds_concurrent_rows | U (M) | A4-3 | reemplaza test_post_second_active_409: ahora 2 activos con IPs distintas | Fake |

### F4a — spike, chart y gate (clúster real)

| Test | Nivel | Criterio | Verifica | Estado |
|---|---|---|---|---|
| spike_metallb_sharing (`h1.sh`) **(16/11)** | I/M | hab. A4-5 | Qué formas de Service acepta MetalLB con `externalTrafficPolicy: Local`: IP por anotación y por `spec.loadBalancerIP` a la vez → rechazado; selectores distintos → el segundo sin IP; selector idéntico → ambos con la misma IP | **Ejecutado 16/11/2026** (MetalLB v0.14.9) |
| chart_dedicated_ip_static (`verificar-chart-1.1.0.sh`) **(16/11)** | I/M | hab. A4-5 | Chart 1.1.0: lint y render en los dos modos; `dedicated-ip` sin `hostPort`, NodePort ni `spec.loadBalancerIP`; `hostport` sin regresión de exposición; MetalLB asigna la misma IP a los dos Services renderizados | **Ejecutado 16/11/2026** |
| chart_dedicated_ip_install (`instalar-dedicated-ip.sh`) **(16/11)** | I/M | hab. A4-5, C2, C3 | Instalación completa en `dedicated-ip`; EndpointSlices con `ngap` solo hacia el AMF y `gtpu` solo hacia el UPF; destinos de kube-proxy; UPF sin `hostPort` | **Ejecutado 16/11/2026** (48 s) |
| gate_ueransim_dedicated_ip **(16/11)** | I/M | hab. A6-1 (C4, C5 en `dedicated-ip`) | `gate-ueransim.sh` adaptado: NG Setup por la IP dedicada:38412, registro, sesión PDU, ping N3/N6; AMF y UPF ven al gNB con su IP real | **Ejecutado 16/11/2026: 17/0**, sin aislamiento y con la RAN en POD_CIDR |
| `verify_contract.py --mode dedicated-ip` **(16/11)** | chart | A4-5 | Comprobaciones C1–C8 de spec-fase-4 §3 sobre el render | Pendiente |
| spike_netpol_calico | I/M | A4-6 | doc `docs/spike-netpol.md`: SCTP e ipBlock aplicados entre 2 ns de prueba. Procedimiento: S-A de spec-fase-4 §2.4, con la RAN emulada en el IPPool `ran-emu` **(16/11)** | Pendiente |
| spike_ran_source_ip | I/M | A4-6 | el tráfico NGAP y GTP-U del emulador RAN llega al AMF y al UPF de un testbed `dedicated-ip` con la IP de origen del gNB (sin SNAT a la IP del nodo), de modo que NP-4 evalúe al cliente real: con `allowed_ran_cidr` = IP del gNB se acepta, con otro CIDR se rechaza. Se documenta en `docs/spike-netpol.md`. Procedimiento: S-B (§2.5) + G-4…G-8 del gate F4a **(16/11)** | Pendiente (falta con la RAN fuera de POD_CIDR y NP-4 activa) |
| gate_f4a **(16/11)** | I/M | A4-6, hab. A6-1/A6-2 | G-1…G-11 de spec-fase-4 §4: instalación bajo quota + NP-1…NP-5, origen NGAP/GTP-U, rechazo por CIDR, dos testbeds simultáneos con el mismo `ue_subnet`, limpieza | Pendiente |

A4-6 se da por cumplido con `spike_netpol_calico` y `gate_f4a` en verde.

---

## FASE 5 — Robustez (solo nuevos/modificados)

**Criterios (doc maestro 10.4):** A5-1 control de admisión · A5-2 serialización y semáforo · A5-3 `health` (pods de Jobs no cuentan) · A5-4 Reconciler · A5-5 auditoría de la FSM · A5-6 proceso único · A5-7 helm colgado.

| Test | Nivel | Criterio | Verifica | Mock K8s |
|---|---|---|---|---|
| test_admission_accepts_when_fits | U | A5-1 | check() no lanza | Fake `allocatable=(8, 16Gi)` |
| test_admission_rejects_and_audits | U | A5-1 | 409 + fila con requested/available; sin fila testbeds; sin tarea. La fila de auditoría sigue en la DB tras el rechazo (sesión nueva) **(16/11)** | Fake allocatable pequeño |
| test_admission_counts_pending_creating | U | A5-1 | no-terminales suman en Σ | Fake |
| test_admission_subtracts_reserve | U | A5-1 | allocatable − SYSTEM_RESERVE | Fake |
| test_parse_k8s_quantity | U | A5-1 | "500m"/"4Gi"/"2" normalizados | puro |
| test_creation_lock_serializes | U | A5-2 | 2 hilos POST concurrentes: exactamente 1 admitido cuando queda capacidad para 1 (sin IntegrityError) | Fake; threading + barrier |
| test_creation_lock_serializes_ip **(16/11)** | U | A5-2, A4-3 | 2 hilos POST con una sola IP libre: uno recibe la IP y el otro 409 `IP_POOL_EXHAUSTED`, sin `IntegrityError` | Fake; threading + barrier |
| test_integrity_error_mapped_409 | U | A5-2 | IntegrityError forzado → 409, no 500 | Fake |
| test_health_healthy/degraded/unknown | U | A5-3 | 3 casos + unhealthy_pods; null si state≠ACTIVE | Fake (pods_by_ns / NamespaceNotFound) |
| test_health_ignores_succeeded_job_pods **(16/11)** | U | A5-3 | 12 pods CNF Ready + 2 pods `kind=job` en Succeeded (ready=False) → HEALTHY | Fake (pods_by_ns) |
| test_reconciler_creating_to_error | U | A5-4 | rollback llamado; reason "interrupted by restart" | Fake sin ns o helm≠deployed |
| test_reconciler_creating_deployed_to_active **(16/11)** | U | A5-4 | ns existe, helm deployed, CNF Ready y pods de Jobs en Succeeded → ACTIVE (los Jobs no bloquean) | Fake (pods_by_ns) |
| test_reconciler_pending_to_error **(16/11)** | U | A5-4 | `PENDING` que nunca empezó → ERROR (las claves en memoria se perdieron; no se reintenta) | Fake |
| test_reconciler_deleting_to_terminated | U | A5-4 | re-uninstall+delete idempotentes | Fake |
| test_reconciler_leaves_active_untouched | U | A5-4 | 0 llamadas para ACTIVE | Fake (call_log) |
| test_fsm_writes_event | U | A5-5 | transition → fila from/to/detail | n/a |
| test_creation_writes_event **(16/11)** | U | A5-5 | crear un testbed deja el evento inicial (from nulo → PENDING) | n/a |
| test_startup_workers_guard | U | A5-6 | Settings(WORKERS=2) → lifespan lanza RuntimeError; también con `WEB_CONCURRENCY=2` **(16/11)** | Fake |
| test_helmclient_subprocess_timeout | U | A5-7 | patch subprocess.run→TimeoutExpired → HelmError; deploy termina en ERROR | patch subprocess |
| test_deploy_semaphore_limits | U | A5-2 | con Semaphore(1), dos deploys no se solapan (call_log intercalado imposible) | Fake + threading |
| test_deploy_stays_pending_while_waiting **(16/11)** | U | A5-2 | mientras espera el semáforo, el testbed sigue en PENDING (pasa a CREATING al adquirirlo) | Fake + threading |
| prueba_recreacion_pod_upf **(16/11)** | M | L10 (doc maestro 12) | `kubectl delete pod` del UPF en un testbed ACTIVE: ¿el SMF recupera la asociación PFCP sin reiniciarse? Resultado y mitigación documentados | clúster real |

---

## FASE 6 — Validación E2E `[I]`

**Criterios (doc maestro 10.4):** A6-1 concurrencia multiusuario · A6-2 aislamiento de tráfico · A6-3 equidad y capacidad · A6-4 recuperación. Además **cierra la trazabilidad de los criterios de sistema del MVP (C2–C5) y re-verifica en real los de fases 2–5.** Mapeo de los escenarios definidos en spec-fase-6: E2E-1→A6-1 (+C1–C5, A4-3, A4-5) · E2E-2→A6-2 (+A4-6, C5 vía N6) · E2E-3→A6-3 (quota: plantilla que excede el flavor de prueba → ERROR con rollback) · E2E-4→A6-3 (+A5-1) · E2E-5→A6-4 (+C6, A5-3: probes/restart_count) · E2E-6→A6-4 (+A5-4) · E2E-7→A6-1 (gNB en una máquina externa; solo en el laboratorio) **(16/11)**. Métricas capturadas trazan a C1 (latencia 202) y C3 (tiempo a ACTIVE). Sin mocks: clúster K3s+Calico+MetalLB real y UERANSIM con IP fuera de POD_CIDR (pods del IPPool `ran-emu` con una IP fija por gNB, o una máquina externa con una IP local por gNB) **(16/11)**; los detalles de fixtures están en spec-fase-6 §4.

Precisiones de la revisión **(16/11)**:
- **E2E-2** tiene tres partes: (a) alcance cruzado entre namespaces por IP de pod y por IP externa; (b) rechazo por `allowed_ran_cidr` (gNB con IP fuera del CIDR no completa el NG Setup); (c) tráfico propio y salida N6. El pod de prueba lleva recursos explícitos mínimos (el namespace tiene quota).
- **E2E-3** necesita un flavor de prueba menor que la suma de la plantilla y `HELM_TIMEOUT` corto: el fallo solo aparece al agotar el timeout de Helm.
- **E2E-4** necesita al menos dos usuarios (o subir `MAX_TESTBEDS_PER_USER`) para agotar la capacidad.
- **E2E-5** verifica también el PV y que la IP externa vuelve a estar libre.
- **E2E-7** es la única prueba que ejercita el anuncio L2 de MetalLB.

## FASE 7 — Cierre

**Criterios (doc maestro 10.4):** **A7-1** cobertura ≥ 80 %: `--cov-fail-under=80` en CI sobre `app/` (excluyendo adaptadores triviales). **A7-2** trazabilidad: cero tests `skip` sin justificación y cero criterios (C1–C7, A2–A6) sin al menos una prueba o evidencia trazada, verificado con la tabla final `docs/matriz-trazabilidad-tests.md` (criterio ↔ tests ↔ evidencia), insumo directo para la sección 4.3.3 de la tesis. **A7-3** documentación: revisión `[M]` de que README, especificación de arquitectura, plan de pruebas, contrato de plantilla y especificación de la API están completos y coherentes con el código.

**(16/11)** La matriz incluye como evidencia las corridas en clúster ya ejecutadas en F4a (tabla de F4a) y los documentos `spike-netpol.md`, `validacion-mvp.md` y `validacion-e2e.md`.
