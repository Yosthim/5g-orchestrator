# Matriz de trazabilidad: criterios ↔ tests ↔ evidencia

Cierra A7-2. Fuente de los criterios: doc maestro [§10.3 y §10.4](design/arquitectura_motor_orquestacion.md); los A0-n del andamiaje, en el [plan de pruebas](design/plan_de_pruebas.md). Referencia: versión `1.0.0` (rama `fase-7`, sobre el tag `v0.6-e2e`).

## 1. Cómo leerla

- **Nivel** (el del criterio): `U` prueba unitaria sin clúster · `I` clúster real con RAN emulada · `M` revisión manual documentada.
- **Tests:** `archivo::función`; un nombre sin parámetros incluye todos sus casos. Unitarios en `tests/unit/`, integración en `tests/integration/`. *(hab.)* = prueba un habilitador del criterio, no el criterio completo.
- **Evidencia en clúster:** `<campaña>/<ID>`. Si el documento está en el repositorio, el ID es un enlace. Los resultados sin documento en el repositorio se citan como «Informe de resultados de validación (Project), §N». La evidencia en bruto no se versiona.
- **Estado:** los resultados en clúster son «verde según informe» salvo que se indique otra cosa.

| Campaña | Contenido | Informe |
|---|---|---|
| `f1-mvp` | M-C1…M-C7 y gates de F1 | §2 |
| `f4a-spike` | S-A, S-B | §3 |
| `f4a-gate` | G-1…G-12 | §4 |
| `f4b-api` | Validación por la API (29/11/2026) | §5 |
| `f5` | V-1…V-6, V-2a/b/c | §6 |
| `f6` | E2E-1…E2E-6, D-1…D-4 | §7 |
| `f7` | V7-3 (réplica de las guías en el slice) y digests | §10 |
| — | Métricas · hallazgos y limitaciones | §8 · §9 |

## 2. Criterios de aceptación

### MVP — criterios C1–C7 (doc maestro 10.3)

C2–C5 son criterios de sistema: los unitarios cubren sus habilitadores y la verificación plena es en clúster. La plantilla 1.0.0 se validó en `hostport` (f1-mvp); la 1.1.0, en clúster solo en `dedicated-ip` (en `hostport`, a nivel de render).

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **C1** | `202` en < 2 s y progresión PENDING→CREATING→ACTIVE sin intervención | I | `test_testbeds_api.py::test_post_testbed_202_pending`<br>`test_testbeds_api.py::test_post_persists_row_before_task`<br>`test_testbeds_api.py::test_post_duplicate_name_409`<br>`test_testbeds_api.py::test_post_second_active_409`<br>`test_testbeds_api.py::test_post_requires_auth`<br>`test_testbeds_api.py::test_post_unknown_template_or_flavor_404`<br>`test_testbeds_api.py::test_post_after_terminated_is_allowed`<br>`test_testbeds_api.py::test_full_flow_active_then_deleted`<br>`test_testbeds_api.py::test_get_detail_non_active_no_live_query`<br>`test_testbeds_api.py::test_list_testbeds`<br>`test_orchestration.py::test_deploy_happy_path_active`<br>`test_orchestration.py::test_deploy_order_ns_before_helm`<br>`test_orchestration.py::test_deploy_skips_when_not_pending`<br>`test_fsm.py::test_fsm_all_valid_transitions`<br>`test_fsm.py::test_fsm_table_matches_design`<br>`test_fsm.py::test_fsm_optimistic_guard`<br>`test_fsm.py::test_fsm_missing_row_returns_false`<br>`test_helm_client.py::test_helmclient_argv`<br>`test_helm_client.py::test_helmclient_env_kubeconfig`<br>`test_k8s_client.py::test_k8s_create_namespace_labels`<br>`test_schemas.py::test_schema_bad_name_422`<br>`test_schemas.py::test_schema_max_subscribers_422`<br>`test_auth.py::test_login_ok` *(hab.)*<br>`test_auth.py::test_login_wrong_password_401` *(hab.)*<br>`test_auth.py::test_login_unknown_user_401` *(hab.)*<br>`test_auth.py::test_expired_token_401` *(hab.)*<br>`test_auth.py::test_missing_or_garbage_token_401` *(hab.)*<br>`test_auth.py::test_token_wrong_signature_or_issuer_rejected` *(hab.)*<br>`test_auth.py::test_password_hash_roundtrip` *(hab.)*<br>`test_auth.py::test_verify_password_corrupt_hash_false` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys` | [f1-mvp/M-C1](validacion-mvp.md#resultados-por-criterio)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **C2** | Pods CNF `Running`/`Ready` y Jobs hook completados | I | `test_orchestration.py::test_deploy_happy_path_active`<br>`test_orchestration.py::test_deploy_accepts_succeeded_job_pods`<br>`test_orchestration.py::test_deploy_job_failed_goes_error`<br>`test_orchestration.py::test_deploy_pods_not_ready_error`<br>`test_orchestration.py::test_deploy_no_cnf_pods_goes_error`<br>`test_testbeds_api.py::test_get_detail_active_pods_services`<br>`test_k8s_client.py::test_k8s_pod_kind_from_job_label` *(hab.)*<br>`test_k8s_client.py::test_k8s_get_services_headless_and_nodeport` *(hab.)*<br>`test_k8s_client.py::test_k8s_pods_namespace_missing_raises` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys` | [f1-mvp/M-C2](validacion-mvp.md#resultados-por-criterio)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **C3** | 202 → ACTIVE ≤ 10 min con imágenes precargadas | I | `test_helm_client.py::test_helmclient_argv` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys` | [f1-mvp/M-C3](validacion-mvp.md#resultados-por-criterio)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>f6/D-3 (métricas) (Informe de resultados de validación (Project), §8) | cubierto (U+evidencia) |
| **C4** | gNB UERANSIM externo al testbed: NG Setup vía el NodePort publicado ¹ | I | `test_testbeds_api.py::test_conninfo_hostport_values`<br>`test_testbeds_api.py::test_conninfo_not_active_409`<br>`test_values_builder.py::test_values_builder_golden_hostport`<br>`test_schemas.py::test_schema_invalid_mcc_mnc_422` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys` | [f1-mvp/M-C4](validacion-mvp.md#resultados-por-criterio)<br>[f4a-gate/G-4](spike-netpol.md#gate-f4a)<br>f4b-api: testbed `dedicated-ip` por la API, UERANSIM 25/25 (Informe de resultados de validación (Project), §5)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **C5** | UE: registro 5G, sesión PDU con IP de `ue_subnet` y ping por el túnel | I | `test_testbeds_api.py::test_create_generates_missing_keys`<br>`test_testbeds_api.py::test_deploy_receives_full_subscribers`<br>`test_testbeds_api.py::test_deploy_task_receives_full_subscribers_recorded`<br>`test_orchestration.py::test_deploy_receives_full_values`<br>`test_values_builder.py::test_values_builder_golden_hostport`<br>`test_values_builder.py::test_values_builder_slice_without_sd`<br>`test_values_builder.py::test_values_builder_validates_against_chart`<br>`test_schemas.py::test_schema_imsi_plmn_mismatch_422` *(hab.)*<br>`test_schemas.py::test_schema_k_opc_format_422` *(hab.)*<br>`test_schemas.py::test_schema_partial_keys_422` *(hab.)*<br>`test_schemas.py::test_schema_duplicate_imsi_422` *(hab.)*<br>`test_schemas.py::test_schema_bad_ue_subnet_422` *(hab.)*<br>`test_schemas.py::test_schema_ue_subnet_host_bits_422` *(hab.)*<br>`test_schemas.py::test_schema_ue_subnet_overlaps_cluster_422` *(hab.)*<br>`test_schemas.py::test_schema_sd_format_422` *(hab.)*<br>`test_schemas.py::test_schema_sst_range_422` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys`<br>`test_e2e_k3s.py::test_e2e_2_network_isolation` | [f1-mvp/M-C5](validacion-mvp.md#resultados-por-criterio)<br>[f4a-gate/G-5](spike-netpol.md#gate-f4a)<br>f4b-api: testbed `dedicated-ip` por la API, UERANSIM 25/25 (Informe de resultados de validación (Project), §5)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>[f6/E2E-2](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **C6** | `DELETE` → TERMINATED; desaparecen namespace, recursos, PVC y PV | I | `test_testbeds_api.py::test_delete_202_deleting_and_task_enqueued`<br>`test_testbeds_api.py::test_delete_invalid_state_409`<br>`test_testbeds_api.py::test_get_detail_ns_missing_empty_lists`<br>`test_orchestration.py::test_delete_task_order_and_terminated`<br>`test_orchestration.py::test_delete_failure_goes_error`<br>`test_fsm.py::test_fsm_all_valid_transitions`<br>`test_fsm.py::test_fsm_invalid_raises`<br>`test_helm_client.py::test_helmclient_uninstall_not_found_ok`<br>`test_helm_client.py::test_helmclient_uninstall_other_error_raises`<br>`test_k8s_client.py::test_k8s_delete_namespace_404_is_ok` | `test_e2e_k3s.py::test_e2e_5_liveness_and_delete` | [f1-mvp/M-C6](validacion-mvp.md#resultados-por-criterio)<br>[f6/E2E-5](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **C7** | Fallo inyectado → `ERROR` con `state_reason` y clúster limpio | I/M | `test_orchestration.py::test_deploy_helm_error_rollback`<br>`test_orchestration.py::test_deploy_ns_create_fails_error`<br>`test_orchestration.py::test_rollback_tolerates_missing_ns`<br>`test_orchestration.py::test_rollback_continues_when_uninstall_fails`<br>`test_orchestration.py::test_deploy_reason_truncated_to_1000`<br>`test_orchestration.py::test_delete_from_error_ok`<br>`test_testbeds_api.py::test_failed_deploy_ends_in_error_with_reason`<br>`test_testbeds_api.py::test_delete_from_error_ok`<br>`test_helm_client.py::test_helmclient_rc_nonzero_raises`<br>`test_helm_client.py::test_helmclient_utf8_stderr`<br>`test_helm_client.py::test_helmclient_values_tempfile_removed`<br>`test_seed.py::test_seed_rejects_template_when_lint_fails` *(hab.)*<br>`test_seed.py::test_seed_rejects_template_when_template_fails` *(hab.)* | `test_e2e_k3s.py::test_e2e_3_quota_enforcement` | [f1-mvp/M-C7](validacion-mvp.md#resultados-por-criterio)<br>[f6/E2E-3](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |

¹ El enunciado habla del NodePort (`hostport`, f1-mvp/M-C4). En `dedicated-ip` el mismo criterio se cumple por la IP dedicada y el puerto 38412 (G-4, f4b-api, E2E-1).

### Multiusuario y control de acceso (10.4)

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A2-1** | Registro y autenticación; email repetido → `409` | U | `test_users.py::test_register_ok`<br>`test_users.py::test_register_duplicate_409`<br>`test_users.py::test_register_email_case_insensitive_409`<br>`test_users.py::test_register_stores_email_lowercase_and_login_ignores_case`<br>`test_users.py::test_register_integrity_race_409`<br>`test_users.py::test_register_invalid_payload_422`<br>`test_users.py::test_users_me`<br>`test_users.py::test_users_me_requires_auth`<br>`test_auth.py::test_login_ok` *(hab.)* | — | — | cubierto (solo U) |
| **A2-2** | Sin acceso a testbeds ajenos (`403`); el admin accede a todos | U | `test_testbeds_api.py::test_get_foreign_testbed_403`<br>`test_testbeds_api.py::test_delete_foreign_testbed_403`<br>`test_testbeds_api.py::test_conninfo_foreign_testbed_403`<br>`test_testbeds_api.py::test_admin_can_access_any`<br>`test_testbeds_api.py::test_foreign_unknown_testbed_still_404`<br>`test_testbeds_api.py::test_get_unknown_testbed_404`<br>`test_testbeds_api.py::test_role_read_from_db_not_token`<br>`test_testbeds_api.py::test_namespace_includes_user_id` | — | — | cubierto (solo U) |
| **A2-3** | Límite de testbeds no terminales → `409 USER_QUOTA_EXCEEDED` | U | `test_testbeds_api.py::test_user_quota_exceeded_409`<br>`test_testbeds_api.py::test_quota_checked_before_ip_conflict`<br>`test_testbeds_api.py::test_terminated_not_counted_in_quota`<br>`test_testbeds_api.py::test_quota_is_per_user`<br>`test_admission.py::test_user_quota_inside_lock` | — | — | cubierto (solo U) |
| **A2-4** | Listado propio; el admin ve todos con `?all=true` | U | `test_testbeds_api.py::test_list_own_only`<br>`test_testbeds_api.py::test_list_all_admin`<br>`test_testbeds_api.py::test_list_testbeds` | — | — | cubierto (solo U) |
| **A2-5** | Administración de plantillas: `403` a un `student` | U | `test_templates.py::test_template_register_requires_admin_403`<br>`test_templates.py::test_templates_require_auth`<br>`test_users.py::test_require_admin_rejects_student_403`<br>`test_users.py::test_require_admin_accepts_admin`<br>`test_testbeds_api.py::test_role_read_from_db_not_token`<br>`test_seed.py::test_seed_creates_admin` *(hab.)*<br>`test_seed.py::test_seed_requires_admin_password` *(hab.)*<br>`test_seed.py::test_seed_requires_distinct_emails` *(hab.)*<br>`test_seed.py::test_upsert_user_applies_new_password_and_role` *(hab.)* | — | — | cubierto (solo U) |

### Plantillas y flavors (10.4)

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A3-1** | Registro de una plantilla conforme: `lint` + `template`, versión y disponibilidad | U | `test_templates.py::test_template_register_ok`<br>`test_templates.py::test_template_register_validates_both_modes`<br>`test_templates.py::test_template_contract_major_unsupported_400`<br>`test_templates.py::test_template_show_chart_fails_400`<br>`test_templates.py::test_template_invalid_version_400`<br>`test_templates.py::test_template_bad_name_422`<br>`test_templates.py::test_registered_template_is_deployable`<br>`test_templates.py::test_template_register_in_place_identical_ok`<br>`test_helm_client.py::test_helmclient_lint_template_argv`<br>`test_helm_client.py::test_helmclient_show_chart`<br>`test_helm_client.py::test_helmclient_show_chart_without_contract`<br>`test_seed.py::test_seed_creates_everything` *(hab.)*<br>`test_seed.py::test_seed_rejects_template_when_dedicated_fails` *(hab.)* | — | — | cubierto (solo U) |
| **A3-2** | Plantilla que no pasa la validación → rechazo sin fila ni archivo | U | `test_templates.py::test_template_lint_fails_400`<br>`test_templates.py::test_template_template_fails_400`<br>`test_templates.py::test_template_fails_in_dedicated_only_400`<br>`test_templates.py::test_template_upload_too_large_4xx`<br>`test_templates.py::test_template_example_values_missing_500`<br>`test_templates.py::test_template_integrity_race_removes_new_file`<br>`test_templates.py::test_template_register_in_place_different_409` | — | — | cubierto (solo U) |
| **A3-3** | Nombre y versión repetidos → `409` | U | `test_templates.py::test_template_duplicate_409`<br>`test_templates.py::test_template_integrity_race_keeps_in_place_file`<br>`test_seed.py::test_seed_rejects_different_tgz_without_row` *(hab.)* | — | — | cubierto (solo U) |
| **A3-4** | Plantilla desactivada: no se lista ni se despliega | U | `test_templates.py::test_template_deactivate_blocks_deploy`<br>`test_templates.py::test_template_deactivate_404`<br>`test_templates.py::test_templates_list_active_only`<br>`test_seed.py::test_seed_reactivates_deactivated_template` *(hab.)* | — | — | cubierto (solo U) |
| **A3-5** | Los flavors se listan y el elegido determina los recursos | U | `test_flavors.py::test_flavors_listed`<br>`test_flavors.py::test_flavors_require_auth`<br>`test_flavors.py::test_inactive_flavor_blocks_deploy`<br>`test_flavors.py::test_deploy_uses_selected_flavor`<br>`test_orchestration.py::test_deploy_quota_from_selected_flavor`<br>`test_seed.py::test_upsert_flavor_updates_and_reactivates` *(hab.)*<br>`test_seed.py::test_seed_test_flavor_only_with_flag` *(hab.)* | — | — | cubierto (solo U) |

### Aislamiento y multi-testbed (10.4)

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A4-1** | ResourceQuota, LimitRange y NP-1…NP-5 derivados del flavor y la configuración | U | `test_isolation.py::test_quota_object_from_flavor`<br>`test_isolation.py::test_quota_follows_flavor`<br>`test_isolation.py::test_limitrange_defaults`<br>`test_isolation.py::test_netpols_np1_to_np5`<br>`test_isolation.py::test_netpols_np4_uses_allowed_cidr`<br>`test_isolation.py::test_netpols_np5_excludes_node_ip`<br>`test_orchestration.py::test_netpol_default_cidr_when_absent`<br>`test_orchestration.py::test_netpol_uses_testbed_cidr`<br>`test_orchestration.py::test_deploy_netpols_match_builder`<br>`test_orchestration.py::test_deploy_hostport_quota_without_netpols`<br>`test_testbeds_api.py::test_dedicated_allowed_cidr_reaches_np4`<br>`test_schemas.py::test_schema_bad_allowed_cidr_422`<br>`test_schemas.py::test_schema_allowed_cidr_overlaps_cluster_422`<br>`test_schemas.py::test_schema_allowed_cidr_host_bits_422`<br>`test_schemas.py::test_schema_allowed_cidr_valid_is_echoed`<br>`test_values_builder.py::test_values_builder_ignores_allowed_ran_cidr`<br>`test_config.py::test_settings_hostport_still_rejects_overlapping_ran_default`<br>`test_k8s_client.py::test_k8s_apply_quota_and_limitrange_create` *(hab.)*<br>`test_k8s_client.py::test_k8s_apply_quota_already_exists_replaces` *(hab.)*<br>`test_k8s_client.py::test_k8s_apply_limitrange_other_error_propagates` *(hab.)*<br>`test_k8s_client.py::test_k8s_apply_network_policies_each_idempotent` *(hab.)* | `test_e2e_k3s.py::test_e2e_2_network_isolation` | [f4a-gate/G-1](spike-netpol.md#gate-f4a)<br>f4a-gate/G-12 (Informe de resultados de validación (Project), §4) | cubierto (U+evidencia) |
| **A4-2** | Orden namespace → quota → limitrange → netpols → Helm | U | `test_orchestration.py::test_deploy_order_isolation_before_helm`<br>`test_orchestration.py::test_deploy_isolation_failure_no_helm` | — | [f4a-gate/G-1](spike-netpol.md#gate-f4a) (secuencia reproducida a mano) | cubierto (U+evidencia) |
| **A4-3** | IP externa dedicada (la menor libre), no reutilizada hasta `TERMINATED` | U | `test_endpoints.py::test_ipallocator_first_ip_of_pool`<br>`test_endpoints.py::test_ipallocator_lowest_free`<br>`test_endpoints.py::test_ipallocator_ignores_terminated`<br>`test_endpoints.py::test_ipallocator_hostport_returns_node_ip`<br>`test_endpoints.py::test_parse_pool`<br>`test_endpoints.py::test_parse_pool_invalid`<br>`test_testbeds_api.py::test_post_dedicated_assigns_pool_ip_and_deploys`<br>`test_testbeds_api.py::test_terminated_ip_is_reused_via_api`<br>`test_testbeds_api.py::test_two_users_two_testbeds_concurrent_rows`<br>`test_testbeds_api.py::test_post_pool_race_409`<br>`test_admission.py::test_creation_lock_serializes_ip`<br>`test_health.py::test_detail_external_ip_dedicated`<br>`test_health.py::test_detail_external_ip_hostport`<br>`test_health.py::test_detail_external_ip_null`<br>`test_migrations.py::test_partial_index_permite_ip_repetida_solo_en_terminated`<br>`test_config.py::test_settings_dedicated_ip_requires_pool` *(hab.)*<br>`test_config.py::test_settings_dedicated_ip_valid` *(hab.)*<br>`test_config.py::test_settings_hostport_does_not_require_pool` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys`<br>`test_e2e_k3s.py::test_e2e_5_liveness_and_delete` | [f4a-gate/G-9](spike-netpol.md#g-9)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>[f6/E2E-5](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **A4-4** | Pool agotado → `409 IP_POOL_EXHAUSTED` sin crear nada | U | `test_endpoints.py::test_ipallocator_exhausted_409`<br>`test_testbeds_api.py::test_ipallocator_exhausted_409_via_api` | — | — | cubierto (solo U) |
| **A4-5** | `dedicated-ip`: values y connection-info con la IP dedicada y NGAP 38412 | U | `test_values_builder.py::test_values_builder_golden_dedicated_ip`<br>`test_testbeds_api.py::test_conninfo_dedicated_ip`<br>`test_orchestration.py::test_deploy_dedicated_values_use_assigned_ip`<br>`test_orchestration.py::test_state_reason_lb_without_ip`<br>`test_orchestration.py::test_state_reason_lb_diagnosis_is_best_effort`<br>`test_orchestration.py::test_state_reason_no_lb_diagnosis_in_hostport`<br>`test_k8s_client.py::test_k8s_services_without_external_ip` *(hab.)* | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys` | [f4a-spike/S-B](spike-netpol.md#s-b)<br>[f4a-gate/G-3](spike-netpol.md#gate-f4a)<br>f4b-api: testbed `dedicated-ip` por la API, UERANSIM 25/25 (Informe de resultados de validación (Project), §5)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **A4-6** | El CNI aplica SCTP e `ipBlock` de las NetworkPolicies | I | — | `test_e2e_k3s.py::test_e2e_2_network_isolation` | [f4a-spike/S-A 33/33](spike-netpol.md#s-a)<br>[f4a-spike/S-B 10/10](spike-netpol.md#s-b)<br>[f4a-gate 39/39](spike-netpol.md#gate-f4a)<br>f4a-gate repetido tras Q-7: 41/41, con G-12 (`upf → NODE_IP:6443` BLOCKED y control positivo UDP) (Informe de resultados de validación (Project), §4)<br>[f6/E2E-2](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (solo evidencia) |

### Robustez (10.4)

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A5-1** | Admisión: `409 INSUFFICIENT_CLUSTER_CAPACITY` auditado, sin testbed ni tarea | U | `test_admission.py::test_admission_accepts_when_fits`<br>`test_admission.py::test_admission_rejects_and_audits`<br>`test_admission.py::test_admission_counts_pending_creating`<br>`test_admission.py::test_admission_counts_error_state`<br>`test_admission.py::test_admission_subtracts_reserve`<br>`test_admission.py::test_admission_cluster_unavailable_503`<br>`test_admission.py::test_parse_k8s_quantity`<br>`test_admission.py::test_capacity_formatting`<br>`test_admission.py::test_post_rejection_order_quota_before_capacity`<br>`test_admission.py::test_post_rejection_order_capacity_name_first`<br>`test_admission.py::test_post_rejection_order_capacity_before_pool`<br>`test_testbeds_api.py::test_rejected_post_writes_no_event`<br>`test_k8s_client.py::test_k8s_cluster_allocatable_sums_nodes` *(hab.)*<br>`test_k8s_client.py::test_k8s_cluster_allocatable_unavailable` *(hab.)*<br>`test_config.py::test_settings_f5_invalid` *(hab.)* | `test_e2e_k3s.py::test_e2e_4_admission_rejection` | f5/V-1 (Informe de resultados de validación (Project), §6)<br>[f6/E2E-4](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **A5-2** | Creación serializada, conflictos como `409` y semáforo de despliegues | U | `test_admission.py::test_creation_lock_serializes`<br>`test_admission.py::test_creation_lock_serializes_ip`<br>`test_admission.py::test_integrity_error_mapped_409`<br>`test_admission.py::test_user_quota_inside_lock`<br>`test_testbeds_api.py::test_post_pool_race_409`<br>`test_orchestration.py::test_deploy_semaphore_limits`<br>`test_orchestration.py::test_deploy_semaphore_sized_from_settings`<br>`test_orchestration.py::test_deploy_stays_pending_while_waiting` | — | f5/V-2c (Informe de resultados de validación (Project), §6) | cubierto (U+evidencia) |
| **A5-3** | `health` en vivo: HEALTHY / DEGRADED / UNKNOWN, solo en `ACTIVE` | U | `test_health.py::test_compute_health_signature`<br>`test_health.py::test_health_healthy_degraded_unknown`<br>`test_health.py::test_health_ignores_succeeded_job_pods`<br>`test_health.py::test_health_from_pods_without_cnf_is_degraded`<br>`test_health.py::test_health_null_when_not_active`<br>`test_health.py::test_health_unknown_when_cluster_unreachable`<br>`test_k8s_client.py::test_k8s_reads_map_unavailable` *(hab.)*<br>`test_k8s_client.py::test_k8s_unreadable_kubeconfig_is_unavailable` *(hab.)*<br>`test_k8s_client.py::test_k8s_404_still_namespace_not_found` *(hab.)* | `test_e2e_k3s.py::test_e2e_5_liveness_and_delete` | f5/V-3 (Informe de resultados de validación (Project), §6)<br>[f6/E2E-5](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (U+evidencia) |
| **A5-4** | Reconciler: resuelve `PENDING`/`CREATING`/`DELETING`; no toca `ACTIVE` | U | `test_reconciler.py::test_reconciler_pending_to_error`<br>`test_reconciler.py::test_reconciler_creating_to_error`<br>`test_reconciler.py::test_reconciler_creating_deployed_to_active`<br>`test_reconciler.py::test_reconciler_deleting_to_terminated`<br>`test_reconciler.py::test_reconciler_deleting_failure_goes_to_error`<br>`test_reconciler.py::test_reconciler_leaves_active_untouched`<br>`test_reconciler.py::test_reconciler_leaves_error_untouched`<br>`test_reconciler.py::test_reconciler_cluster_unreachable`<br>`test_reconciler.py::test_reconciler_cluster_drops_midway`<br>`test_reconciler.py::test_reconciler_strict_rollback_when_cluster_drops`<br>`test_reconciler.py::test_lifespan_runs_reconciler_before_serving`<br>`test_reconciler.py::test_lifespan_aborts_when_cluster_unreachable`<br>`test_helm_client.py::test_helmclient_status_deployed` *(hab.)*<br>`test_helm_client.py::test_helmclient_status_not_found_is_none` *(hab.)*<br>`test_helm_client.py::test_helmclient_status_other_error_raises` *(hab.)*<br>`test_k8s_client.py::test_k8s_namespace_exists` *(hab.)* | `test_e2e_k3s.py::test_e2e_6_reconciler_after_restart`<br>(`skip`, ver §4) | f5/V-2a (repetido como V-2a-bis), V-2b, V-2c y V-6 (Informe de resultados de validación (Project), §6) | cubierto (U+evidencia) |
| **A5-5** | Toda transición queda en `testbed_events` | U | `test_fsm.py::test_fsm_writes_event`<br>`test_fsm.py::test_fsm_failed_guard_writes_no_event`<br>`test_testbeds_api.py::test_creation_writes_event`<br>`test_testbeds_api.py::test_rejected_post_writes_no_event`<br>`test_orchestration.py::test_deploy_writes_fsm_events`<br>`test_migrations.py::test_migration_0002_events_index_and_nullable_from` *(hab.)* | — | f5/V-2 (Informe de resultados de validación (Project), §6) | cubierto (U+evidencia) |
| **A5-6** | El motor no arranca con más de un worker | U | `test_config.py::test_startup_workers_guard`<br>`test_config.py::test_startup_single_process_ok` | — | f5/V-5 (Informe de resultados de validación (Project), §6) | cubierto (U+evidencia) |
| **A5-7** | Un `helm` colgado lleva el testbed a `ERROR` | U | `test_helm_client.py::test_helmclient_subprocess_timeout`<br>`test_helm_client.py::test_helmclient_subprocess_timeout_becomes_helmerror`<br>`test_orchestration.py::test_deploy_helm_error_rollback` | — | — | cubierto (solo U) |

### Validación de sistema (10.4)

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A6-1** | Dos usuarios con testbeds `ACTIVE` simultáneos; C4 y C5 en cada uno | I | — | `test_e2e_k3s.py::test_e2e_1_concurrent_deploys` | [f4a-gate/G-9](spike-netpol.md#g-9)<br>[f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>f6/D-1: 5 passed, E2E-6 skipped (Informe de resultados de validación (Project), §7) | cubierto (I+evidencia) |
| **A6-2** | Aislamiento de tráfico entre testbeds y rechazo fuera de `allowed_ran_cidr` | I | — | `test_e2e_k3s.py::test_e2e_2_network_isolation` | [f4a-gate/G-7](spike-netpol.md#gate-f4a)<br>[f4a-gate/G-9](spike-netpol.md#g-9)<br>[f6/E2E-2](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7 | cubierto (I+evidencia) |
| **A6-3** | La quota contiene un testbed excedido; sin capacidad → `409` sin recursos | I | — | `test_e2e_k3s.py::test_e2e_3_quota_enforcement`<br>`test_e2e_k3s.py::test_e2e_4_admission_rejection` | [f6/E2E-3](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>f6/D-2: E2E-3 passed (Informe de resultados de validación (Project), §7)<br>[f6/E2E-4](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>f5/V-1 (Informe de resultados de validación (Project), §6) | cubierto (I+evidencia) |
| **A6-4** | Recuperación: reinicio del motor en `CREATING` y caída de un contenedor CNF | I | — | `test_e2e_k3s.py::test_e2e_5_liveness_and_delete`<br>`test_e2e_k3s.py::test_e2e_6_reconciler_after_restart` | [f6/E2E-5](validacion-e2e.md#escenarios-y-trazabilidad) · Informe §7<br>f5/V-2b (reinicio en CREATING) (Informe de resultados de validación (Project), §6) | cubierto (I+evidencia) |

### Calidad y documentación (10.4)

La evidencia de A7 es autorreferente: el propio repositorio y su CI.

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A7-1** | Cobertura unitaria ≥ 80 % sobre `app/`, exigida en CI | U | suite completa con `--cov=app` ² | — | paso «Tests con cobertura» de `.github/workflows/ci.yml`; umbral `fail_under` en `pyproject.toml` | cubierto (solo U) |
| **A7-2** | Todo criterio con prueba o evidencia; sin omisiones sin justificar | M | — | — | este documento (§2 y §4) | cubierto (solo evidencia) |
| **A7-3** | Documentación replicable y especificación de la API | M | `test_openapi_export.py::test_openapi_json_matches_app`<br>`test_openapi_export.py::test_openapi_export_roundtrip`<br>`test_e2e_helpers.py::test_docs_ueransim_examples_match_generator` | — | [README](../README.md)<br>[instalación](instalacion.md)<br>[uso de la API](uso-api.md)<br>[administración](guia-admin.md)<br>[problemas frecuentes](troubleshooting.md)<br>[arquitectura](design/arquitectura_motor_orquestacion.md)<br>[plan de pruebas](design/plan_de_pruebas.md)<br>[contrato](template-contract.md)<br>[openapi.json](openapi.json)<br>f7/V7-3 (Informe de resultados de validación (Project), §10) | cubierto (U+evidencia) |

² Sin exclusiones de módulos; cobertura de líneas y ramas.

### Anexo: andamiaje (F0)

| Criterio | Enunciado (resumido) | Nivel | Tests unitarios | Tests de integración | Evidencia en clúster | Estado |
|---|---|---|---|---|---|---|
| **A0-1** | La app arranca y `/healthz` responde `200` | U | `test_healthz.py::test_healthz_ok` | — | — | cubierto (solo U) |
| **A0-2** | Fallo de DB o de K8s → `503` con `code` | U | `test_healthz.py::test_healthz_k8s_down_503`<br>`test_healthz.py::test_healthz_db_down_503` | — | — | cubierto (solo U) |
| **A0-3** | `alembic upgrade head` crea las tablas y sus restricciones | U | `test_migrations.py::test_migration_creates_schema`<br>`test_migrations.py::test_partial_index_permite_ip_repetida_solo_en_terminated`<br>`test_session.py::test_sqlite_session_enables_fk_and_wal` *(hab.)* | — | — | cubierto (solo U) |

### Anexo: decisión cerrada D#9 (K/OPc no se persisten ni se muestran)

- `test_testbeds_api.py::test_get_detail_echo_without_secrets`
- `test_testbeds_api.py::test_conninfo_only_imsis`
- `test_testbeds_api.py::test_create_does_not_echo_user_keys`
- `test_testbeds_api.py::test_generated_keys_not_persisted`
- `test_testbeds_api.py::test_create_generates_missing_keys`
- `test_schemas.py::test_schema_422_does_not_echo_keys`
- `test_orchestration.py::test_deploy_secrets_not_in_reason`
- `test_orchestration.py::test_deploy_validation_error_reason_has_no_keys`

## 3. De los escenarios a los criterios

| Campaña/ID | Qué comprueba | Criterios | Resultado |
|---|---|---|---|
| [f1-mvp/M-C1…M-C7](validacion-mvp.md#resultados-por-criterio) | MVP en VM local, `hostport` | C1–C7 | 7/7 ✔; gates 23/0 y 22/0 |
| [f4a-spike/S-A](spike-netpol.md#s-a) | NetworkPolicies de Calico por IP de pod | A4-6 | 33/33 |
| [f4a-spike/S-B](spike-netpol.md#s-b) | MetalLB, kube-proxy y origen preservado | A4-5, A4-6 | 10/10 |
| [f4a-gate/G-1…G-11](spike-netpol.md#gate-f4a) | Testbed real en `dedicated-ip` a mano | A4-1, A4-2, A4-3, A4-6, C4, C5 | 39/39 (G-11 no ejecutada, opcional) |
| f4a-gate/G-12 | NP-5 excluye la IP del nodo | A4-1, A4-6 | repetición 41/41 · Informe §4 |
| f4b-api | Testbed `dedicated-ip` creado por la API | C4, C5, A4-5 | UERANSIM 25/25 · Informe §5 |
| f5/V-1 | Admisión con el allocatable real | A5-1, A6-3 | verde · Informe §6 |
| f5/V-2 | Reconciler tras matar el motor (agrupa V-2a/b/c) | A5-4, A5-5 | verde · Informe §6 |
| f5/V-2a | Reinicio del motor en `DELETING` | A5-4 | verde (repetido como V-2a-bis) |
| f5/V-2b | Reinicio del motor en `CREATING` | A5-4, A6-4 | verde |
| f5/V-2c | Testbed retenido en `PENDING` por el semáforo | A5-2, A5-4 | verde |
| f5/V-3 | `health` al borrar un pod CNF | A5-3 | verde |
| f5/V-4 | Recreación del pod UPF (L10) | — (hallazgo, no criterio) | L10 confirmada: gate 11 PASS / 12 FAIL; tras `rollout restart` del SMF, 26/26 · Informe §9 |
| f5/V-5 | Proceso único | A5-6 | verde |
| f5/V-6 | Arranque con el clúster inalcanzable | A5-4 | verde |
| [f6/E2E-1](validacion-e2e.md#escenarios-y-trazabilidad) | Dos usuarios concurrentes | A6-1, C1–C5, A4-3, A4-5 | passed (D-1) |
| [f6/E2E-2](validacion-e2e.md#escenarios-y-trazabilidad) | Aislamiento de tráfico | A6-2, A4-6, C5 | passed (D-1) |
| [f6/E2E-3](validacion-e2e.md#escenarios-y-trazabilidad) | Quota con el flavor `tiny` | A6-3, C7 | passed (D-2) |
| [f6/E2E-4](validacion-e2e.md#escenarios-y-trazabilidad) | Rechazo por admisión | A6-3, A5-1 | passed (D-1) |
| [f6/E2E-5](validacion-e2e.md#escenarios-y-trazabilidad) | Caída de contenedor y borrado | A6-4, C6, A5-3, A4-3 | passed (D-1) |
| [f6/E2E-6](validacion-e2e.md#escenarios-y-trazabilidad) | Reconciler tras reinicio | A6-4, A5-4 | `skipped`: cubierto por f5 |
| f6/E2E-7 | RAN en una máquina externa | — | retirado (spec-fase-6 §0 #11) |
| f6/D-3 | Métricas de latencia y aprovisionamiento | C1, C3 | Informe §8 |
| f6/D-4 | Limpieza del clúster | C6 | verde |
| f7/V7-3 | Réplica de las guías en el slice (04/12/2026) | A7-3 | verde · Informe §10 |

## 4. Pruebas omitidas o deseleccionadas

`pytest` excluye por defecto el marker `integration` (7 pruebas): necesitan clúster o `helm`.

| Prueba | Mecanismo | Justificación |
|---|---|---|
| `test_e2e_k3s.py` (E2E-1…E2E-6) | marker `integration` | Requieren el clúster real; se ejecutan en la campaña f6 |
| `test_e2e_k3s.py::test_e2e_6_reconciler_after_restart` | `skip` incondicional | Exige matar y relanzar el motor; validado en f5/V-2a, V-2b, V-2c y V-6 (spec-fase-6 §0 #5) |
| `test_e2e_k3s.py::test_e2e_3_quota_enforcement` | marker `e2e_quota` | Sesión aparte: necesita el flavor `tiny` y `HELM_TIMEOUT=120` |
| `test_e2e_k3s.py::test_e2e_4_admission_rejection` | 2 `skip` condicionales | Si no cabe ni un `small`, o el pool tiene menos de N+1 IPs, el escenario no puede demostrar la admisión. Un `skip` no cuenta como verde |
| `tests/integration/conftest.py` | `skip` de precondición | Guardas de entorno (variables, túnel, restos de corridas previas, sesión de quota, latido): evitan correr sobre un entorno inválido |
| `test_values_builder.py::test_values_builder_validates_against_chart` | marker `integration` | Requiere el binario `helm`, no un clúster: `uv run pytest -m integration -k validates_against_chart`; D-1 también la selecciona |

## 5. Pruebas de soporte sin criterio propio

**Helpers de las pruebas E2E y de los scripts de humo y métricas (spec F6)**

- `test_e2e_helpers.py::test_admission_n`
- `test_e2e_helpers.py::test_amf_accepted_ips_con_ansi`
- `test_e2e_helpers.py::test_api_latency_contra_transporte_falso`
- `test_e2e_helpers.py::test_api_request_renueva_el_token`
- `test_e2e_helpers.py::test_classify_probe`
- `test_e2e_helpers.py::test_cleanup_no_tapa_el_error_original`
- `test_e2e_helpers.py::test_csv_con_cabecera_estable_y_sin_claves`
- `test_e2e_helpers.py::test_db_solo_lectura`
- `test_e2e_helpers.py::test_el_cuerpo_del_post_cumple_el_schema_del_motor`
- `test_e2e_helpers.py::test_entorno_sin_variables_no_intenta_conectar`
- `test_e2e_helpers.py::test_expected_available_con_el_formato_del_motor`
- `test_e2e_helpers.py::test_gnb_only_docs`
- `test_e2e_helpers.py::test_guard_elimina_los_testbeds_registrados`
- `test_e2e_helpers.py::test_judge_rows_solo_pfcp_puede_ser_no_concluyente`
- `test_e2e_helpers.py::test_las_claves_no_aparecen_en_repr`
- `test_e2e_helpers.py::test_latido`
- `test_e2e_helpers.py::test_liveness_cycle_complete`
- `test_e2e_helpers.py::test_measure_provisioning_reparte_usuarios_y_no_lanza`
- `test_e2e_helpers.py::test_mensajes_de_la_sonda`
- `test_e2e_helpers.py::test_motor_settings_salen_del_env_file_y_no_del_entorno`
- `test_e2e_helpers.py::test_motor_settings_sin_archivo_falla`
- `test_e2e_helpers.py::test_parse_usage`
- `test_e2e_helpers.py::test_ping_loss`
- `test_e2e_helpers.py::test_ran_values_exige_claves_de_todos`
- `test_e2e_helpers.py::test_redact_claves_registradas_en_cualquier_caja`
- `test_e2e_helpers.py::test_redact_no_toca_identificadores`
- `test_e2e_helpers.py::test_redact_por_contexto_sin_registro`
- `test_e2e_helpers.py::test_save_artifact_nunca_escribe_claves`
- `test_e2e_helpers.py::test_sonda_tcp_en_loopback`
- `test_e2e_helpers.py::test_sonda_udp_en_loopback`
- `test_e2e_helpers.py::test_sonda_upf_no_es_endpoint_de_ningun_service_del_chart`
- `test_e2e_helpers.py::test_summarize`
- `test_e2e_helpers.py::test_tun_ip`
- `test_e2e_helpers.py::test_ueransim_con_el_generador_real_del_gate`
- `test_e2e_helpers.py::test_users_needed`
- `test_e2e_helpers.py::test_wait_for_state_corta_en_error_y_redacta`
- `test_e2e_helpers.py::test_wait_for_state_timeout`
- `test_e2e_helpers.py::test_wait_for_state_transita`

**Seed (datos iniciales; V7-2: repetirlo deja el mismo estado)**

- `test_seed.py::test_seed_is_idempotent`
- `test_seed.py::test_seed_twice_leaves_identical_state`
- `test_seed.py::test_seed_main_parses_flag_and_reports`
- `test_seed.py::test_seed_requires_password`

**Adaptadores**

- `test_k8s_client.py::test_k8s_client_construction_does_not_need_kubeconfig`

## 6. Equivalencias con los nombres del plan de pruebas

| Nombre en el plan | Prueba real |
|---|---|
| `test_deploy_helm_timeout_error` | `test_orchestration.py::test_deploy_helm_error_rollback[timeout]` |
| `test_delete_while_creating_409` | `test_testbeds_api.py::test_delete_invalid_state_409[CREATING]` |
| `test_delete_terminated_409` | `test_testbeds_api.py::test_delete_invalid_state_409[TERMINATED]` |
| `test_delete_202_deleting` | `test_testbeds_api.py::test_delete_202_deleting_and_task_enqueued` |
| `test_health_healthy/degraded/unknown` | `test_health.py::test_health_healthy_degraded_unknown` |
| `verify_contract.py --mode dedicated-ip` | `tests/chart/verify_contract.py` (comprobación del chart, fuera de `pytest`) |
| `tests/gate-ueransim.sh`, `tests/verify_robustness.py` (en documentos de evidencia) | hoy bajo `tests/chart/` |
