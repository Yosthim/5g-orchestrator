# Validación E2E (Fase 6)

Procedimiento para correr los escenarios de `spec-fase-6.md` (rev. 2) contra el slice.

## 1. Precondiciones

| Qué | Cómo comprobarlo |
|---|---|
| Túnel SSH al slice activo y kubeconfig local | `E2E_KUBECONFIG` apunta a él |
| `.env` del motor con `EXPOSURE_MODE=dedicated-ip`, `EXTERNAL_IP_POOL`, `RAN_DEFAULT_CIDR`, `NODE_IP` | bloque «slice PUCP» de `.env.example` |
| Bloque F6 de `.env` (`E2E_*`) completo | `.env.example` |
| DB migrada y con seed (plantilla `open5gs-core-full` 1.1.0, flavor `small`) | `uv run alembic upgrade head`, `uv run python -m scripts.seed` |
| Motor en marcha | `uv run uvicorn app.main:app --workers 1` |
| IPPool de Calico `ran-emu` (contiene `10.99.0.10` y `.20`) e `IPAddressPool` de MetalLB | los comprueba la fixture |
| Imágenes `gradiant/ueransim:3.2.6` y `python:3.12-alpine` accesibles desde el nodo | precargadas |
| `metrics-server` (solo `collect_metrics`) | lo comprueba el script |
| Sin testbeds sin terminar ni namespaces `tb-`, `ran-`, `e2e-` | fixture `clean_slate` |

Los tests leen la configuración del motor **del archivo `.env`** (no de las variables de la
shell): si arrancas el motor con overrides en la shell, no los verán.

Si falta una precondición, el escenario queda `skipped` con el motivo. **Un `skipped` en
E2E-1…E2E-5 no cuenta como verde**: revisa con `-rs`.

## 2. Humo previo (opcional)

```
uv run python -m scripts.smoke_e2e
```

## 3. D-1: E2E-1, -2, -4, -5 (y -6 `skipped`)

```
uv run pytest -m "integration and not e2e_quota" -v -rsw
```

`-w` muestra los warnings: ahí aparece «8805/UDP NO CONCLUYENTE» si se da.

## 4. D-2: E2E-3 (sesión aparte)

1. Insertar el flavor de prueba en la DB del motor:
   ```sql
   INSERT INTO flavors (id, cpu, memory, max_pods, is_active) VALUES ('tiny', '1', '2Gi', 15, 1);
   ```
2. Poner `HELM_TIMEOUT=120` en `.env` y reiniciar el motor.
3. `uv run pytest -m e2e_quota -v -rsw`
4. Restaurar `HELM_TIMEOUT`, reiniciar el motor y desactivar `tiny`:
   `UPDATE flavors SET is_active = 0 WHERE id = 'tiny';`

## 5. D-3: métricas

```
uv run python -m scripts.collect_metrics
```

Escribe `results/metrics-<fecha>.csv` (columnas `metrica, escenario, sujeto, muestra, valor,
unidad, nota`). Código 2: precondiciones; código 1: medición incompleta (el CSV parcial se
conserva).

## 6. D-4: limpieza

```
kubectl get ns | grep -E '^(tb|ran|e2e)-'      # vacío
kubectl get svc -A | grep LoadBalancer          # ninguna IP del pool asignada
helm list -A                                    # sin releases «core»
kubectl get pv                                  # sin PV de testbeds
```

(Ejecutar en la VM.) Los namespaces `e2e-` son las sondas y el pod de latido.

<a id="escenarios-y-trazabilidad"></a>

## 7. Escenarios y trazabilidad

| Escenario | Criterios | Notas |
|---|---|---|
| E2E-1 | A6-1, C1–C5, A4-3, A4-5 | gNB `10.99.0.10`/`.20` en `ran-e2e1-a/b`; UEs configurados con connection-info y las K/OPc del `POST`/`202` |
| E2E-2 | A6-2, A4-6 | (b) gNB solos en secuencia + control positivo; (a) `sonda-upf` en el ns de A y `sonda-libre` en `e2e-sonda-*`; (c) UE de A con ping a `8.8.8.8` |
| E2E-3 | A6-3 | flavor `tiny`, `HELM_TIMEOUT=120` |
| E2E-4 | A6-3, A5-1 | N según allocatable real; puede registrar usuarios `…extraN@…` si N+1 supera 2 × límite |
| E2E-5 | A6-4, C6, A5-3, A4-3 | método usado para matar el AMF en `metodo-kill.txt` |
| E2E-6 | A6-4, A5-4 | `skip`: evidencia de F5 (V-2a, V-2b, V-2c, V-6) |

E2E-7 (RAN en máquina externa) quedó fuera del alcance (spec-fase-6 §0 #11); la sección F6 del
plan de pruebas aún lo menciona (pendiente para la matriz de F7).

### Método de las sondas (E2E-2a)

Sin captura en el nodo: TCP/SCTP por `connect`, GTP-U por Echo Request/Response y PFCP por
Heartbeat. Controles positivos dentro de A: si fallan GTP-U, SBI o SCTP, el test **falla**; si
solo falla el de PFCP, las filas 8805/UDP quedan **NO CONCLUYENTE** (warning y `sondas.txt`);
el bloqueo de 8805 se verificó con `tcpdump` en el gate F4a.

`sonda-upf` lleva solo `app.kubernetes.io/name: upf` (la selecciona NP-5). En el chart 1.1.0
`core-upf-pfcp` selecciona `name: upf` + `instance: core`, y `core-upf-gtpu` y `core-amf-ngap`
seleccionan `instance: core` + `o5gs-contract/exposed: "true"`: la sonda no puede ser endpoint
de ninguno. El test lo comprueba además contra los Endpoints reales.

### Matar el AMF (R-5)

`kill -TERM 1` y, si en 60 s no sube `restart_count`, `kill -9 $(pidof open5gs-amfd)`. Si
ninguno sirve, el test falla; alternativa manual: forzar el fallo de la liveness probe
(`tcpSocket` al SBI) y documentar el método.

## 8. Validez y evidencia

- Latido de 1 s: pod en `e2e-latido` (hueco del slice) e hilo local (pausas de la laptop).
  Un hueco > 3000 ms invalida la corrida («CORRIDA INVÁLIDA»): repetir. Un corte del túnel se
  ve como error de la API o del latido.
- Evidencia en `E2E_EVIDENCE_DIR` (o `results/e2e-<fecha>/`), con K/OPc redactadas. Copiarla,
  junto con la salida de pytest y el CSV, a `prueba-f6/evidencia/`.
- Durante la prueba los ConfigMaps de los namespaces `ran-*` contienen K/OPc; se borran al
  terminar cada escenario.
- Tag `v0.6-e2e` solo tras D-1…D-4.
