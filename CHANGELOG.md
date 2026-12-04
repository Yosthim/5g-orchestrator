# Historial de versiones

Una entrada por tag; cada fase del plan incremental cierra con uno.

## v1.0.0 — Cierre (F7)

- Cobertura unitaria exigida en CI (≥ 80 % sobre `app/`, líneas y ramas, sin exclusiones).
- Guías de instalación, uso de la API, administración y problemas frecuentes.
- Matriz de trazabilidad criterios ↔ tests ↔ evidencia.
- `docs/openapi.json` y ejemplos de configuración de UERANSIM, ambos con test de deriva.
- Seed idempotente por objeto, que informa lo que hace; opción `--with-test-flavors`.
- Sin cambios en la API ni en el comportamiento del motor.

## v0.6-e2e — Validación de sistema (F6), 02/12/2026

- Escenarios E2E-1…E2E-6 sobre el clúster real: concurrencia, aislamiento, quota, admisión y
  recuperación.
- Sondas de aislamiento, prueba de humo, recogida de métricas y helpers con pruebas unitarias.

## v0.5-robustness — Robustez (F5), 30/11/2026

- Control de admisión con auditoría (`admission_rejections`) y `503 CLUSTER_UNAVAILABLE`.
- Lock de creación y semáforo de despliegues.
- `health` calculado en vivo; `external_ip` en el detalle.
- Reconciler al arrancar y proceso único impuesto.
- Registro de transiciones en `testbed_events`.

## v0.4-isolation — Aislamiento y multi-testbed (F4), 29/11/2026

El tag apunta al commit «ignorar .db del slice», posterior al de F4b.

- Spike de NetworkPolicies (SCTP) y gate manual en `dedicated-ip` (F4a).
- ResourceQuota, LimitRange y NetworkPolicies NP-1…NP-5 por testbed.
- `IPAllocator` y exposición `dedicated-ip` con MetalLB: testbeds concurrentes.
- `allowed_ran_cidr` por testbed.

## v0.3-templates — Plantillas y flavors (F3), 28/11/2026

- Registro y desactivación de plantillas por API, con `helm lint` y `helm template` en los dos
  modos de exposición y control de la versión de contrato.
- Flavors listables y seleccionables.
- Chart `open5gs-core-full` 1.1.0 (contrato v1.1, `dedicated-ip`).

## v0.2-multiuser — Multiusuario (F2), 28/11/2026

- Registro de usuarios, roles `student` y `admin`, propiedad de testbeds.
- Límite de testbeds por usuario; administrador en el seed.

## v0.1-mvp — MVP (F1), 17/10/2026

- Chart Open5GS adaptado al contrato de plantilla (F1a) y motor de orquestación (F1b).
- Login, creación asíncrona, FSM con rollback, consulta con mapa interno, `connection-info` y
  eliminación, en modo `hostport`.
- Validado en clúster con UERANSIM: [validacion-mvp.md](docs/validacion-mvp.md).

## v0.0-andamiaje — Andamiaje (F0), 09/09/2026

- Esqueleto FastAPI con `/healthz`, configuración por entorno, SQLite + Alembic y CI mínima.
