# 5g-orchestrator

Motor de orquestación multiusuario de testbeds Core 5G (Open5GS) sobre un clúster K3s
compartido. Cada usuario despliega, consulta y elimina sus propios testbeds, aislados y
concurrentes, exclusivamente por **API REST**, y conecta a ellos una RAN emulada (UERANSIM).
El motor abstrae Kubernetes y Helm: recibe parámetros de red 5G (PLMN, TAC, slices, DNN,
suscriptores) y entrega un core listo para registrar UEs.

Prototipo académico de tesis, versión **1.0.0**: demuestra viabilidad técnica; no busca
robustez de producción.

**Qué incluye:** registro y roles · plantillas (Helm charts) registrables y flavors ·
ciclo de vida con estados persistidos y rollback · un namespace por testbed con
ResourceQuota, LimitRange y NetworkPolicies · una IP externa por testbed (MetalLB) ·
control de admisión, salud en vivo y reconciliación al arrancar.

<a id="inicio-rapido"></a>

## Inicio rápido

De un clúster ya preparado a un UE registrado, en modo `dedicated-ip`. Los requisitos del
clúster (K3s, Calico, MetalLB, SCTP, imágenes precargadas e IPPool `ran-emu`) y el detalle de
cada paso están en la [guía de instalación](docs/instalacion.md). En el equipo del motor hacen
falta Python ≥ 3.11, [`uv`](https://docs.astral.sh/uv/) y `helm`. Los comandos son de bash; donde
Windows PowerShell 5.1 difiere se da su versión.

1. Instala las dependencias:
   ```bash
   uv sync
   ```
2. Si el motor corre fuera de la VM, copia el kubeconfig **fuera del repositorio** (es una
   credencial de administrador) y abre el túnel:
   ```bash
   ssh -N -L 6443:127.0.0.1:6443 <usuario>@<vm>
   ```
3. Configura el entorno: copia `.env.example` a `.env` y completa `KUBECONFIG_PATH`,
   `HELM_BIN`, `JWT_SECRET`, `NODE_IP`, `SEED_PASSWORD`, `SEED_ADMIN_PASSWORD`,
   `EXPOSURE_MODE=dedicated-ip`, `EXTERNAL_IP_POOL` y `RAN_DEFAULT_CIDR`.
4. Crea la base de datos y los datos iniciales:
   ```bash
   uv run alembic upgrade head
   uv run python -m scripts.seed
   ```
5. Arranca el motor (siempre un solo proceso):
   ```bash
   uv run uvicorn app.main:app --workers 1
   ```
6. Comprueba la salud (en otra terminal):
   ```bash
   curl http://127.0.0.1:8000/healthz
   ```
   ```powershell
   $API = "http://127.0.0.1:8000"
   Invoke-RestMethod -Uri "$API/healthz"
   ```
7. Inicia sesión con el estudiante del seed:
   ```bash
   API=http://127.0.0.1:8000
   TOKEN=$(curl -s -X POST $API/auth/login -d username=estudiante@example.com -d password=<SEED_PASSWORD> | uv run python -c "import sys,json; sys.stdout.write(json.load(sys.stdin)['access_token'])")
   ```
   ```powershell
   $login = Invoke-RestMethod -Method Post -Uri "$API/auth/login" -Body @{username="estudiante@example.com"; password="<SEED_PASSWORD>"}
   $TOKEN = $login.access_token
   $H = @{Authorization="Bearer $TOKEN"}
   ```
8. Crea un testbed y **guarda la respuesta** fuera del repositorio: las claves K/OPc generadas
   solo aparecen ahí.
   ```bash
   mkdir -p ../ran-lab
   cat > ../ran-lab/pedido.json <<'EOF'
   {"name": "lab-uno", "template_id": 1, "flavor_id": "small",
    "network_config": {"mcc": "999", "mnc": "70", "tac": 1,
      "slices": [{"sst": 1, "sd": "000001"}], "dnn": "internet",
      "ue_subnet": "10.45.0.0/16",
      "subscribers": [{"imsi": "999700000000001"}]}}
   EOF
   curl -X POST http://127.0.0.1:8000/testbeds -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d @../ran-lab/pedido.json -o ../ran-lab/testbed.json
   cat ../ran-lab/testbed.json          # anota el id
   ```
   ```powershell
   New-Item -ItemType Directory -Force ..\ran-lab | Out-Null
   @'
   {"name": "lab-uno", "template_id": 1, "flavor_id": "small",
    "network_config": {"mcc": "999", "mnc": "70", "tac": 1,
      "slices": [{"sst": 1, "sd": "000001"}], "dnn": "internet",
      "ue_subnet": "10.45.0.0/16",
      "subscribers": [{"imsi": "999700000000001"}]}}
   '@ | Out-File -Encoding ascii ..\ran-lab\pedido.json
   $tb = Invoke-RestMethod -Method Post -Uri "$API/testbeds" -Headers $H -ContentType "application/json" -InFile ..\ran-lab\pedido.json
   $tb | ConvertTo-Json -Depth 6 | Out-File -Encoding utf8 ..\ran-lab\testbed.json
   ```
   El `'@` de cierre debe ir al principio de la línea: al copiar el bloque de PowerShell, quita
   la sangría.
9. Espera a `ACTIVE` y pide los datos de conexión:
   ```bash
   curl http://127.0.0.1:8000/testbeds/<id> -H "Authorization: Bearer $TOKEN"
   curl http://127.0.0.1:8000/testbeds/<id>/connection-info -H "Authorization: Bearer $TOKEN"
   ```
   ```powershell
   Invoke-RestMethod -Uri "$API/testbeds/$($tb.id)" -Headers $H | ConvertTo-Json -Depth 6
   Invoke-RestMethod -Uri "$API/testbeds/$($tb.id)/connection-info" -Headers $H | ConvertTo-Json -Depth 6
   ```
10. Conecta la RAN emulada y registra un UE:
    - **Dentro de la VM** (topología validada): sigue la
      [guía de instalación, 6.1](docs/instalacion.md#ran-en-la-vm). Parte de
      `../ran-lab/testbed.json`, genera los manifiestos con `tests/chart/gate/gen_ueransim.py`,
      los aplica en la VM y comprueba NG Setup, registro, sesión PDU y ping por `uesimtun0`.
    - **En una máquina externa** (no validada): [guía de instalación, 6.2](docs/instalacion.md#ran-externa),
      con los archivos de [`docs/ueransim/`](docs/ueransim/).

Al terminar, elimina el testbed:

```bash
curl -X DELETE http://127.0.0.1:8000/testbeds/<id> -H "Authorization: Bearer $TOKEN"
```
```powershell
Invoke-RestMethod -Method Delete -Uri "$API/testbeds/$($tb.id)" -Headers $H
```

Borra también la respuesta guardada en el paso 8 y el pedido, si existe: `testbed.json` (el
`202`) contiene **claves K/OPc reales**, y `pedido.json` las contiene si enviaste las tuyas.
Son archivos temporales: no los lleves al repositorio ni a la evidencia sin redactar las claves.
Si seguiste la RAN dentro de la VM, completa además su
[limpieza](docs/instalacion.md#ran-limpieza).

```bash
rm -f ../ran-lab/testbed.json ../ran-lab/pedido.json
```
```powershell
Remove-Item ..\ran-lab\testbed.json, ..\ran-lab\pedido.json -ErrorAction SilentlyContinue
```

## Documentación

| Guías | |
|---|---|
| [Instalación](docs/instalacion.md) | Requisitos, imágenes, configuración y comprobación |
| [Uso de la API](docs/uso-api.md) | Flujo del estudiante, UERANSIM y catálogo de errores |
| [Administración](docs/guia-admin.md) | Plantillas, flavors, redes, arranque y auditoría |
| [Problemas frecuentes](docs/troubleshooting.md) | Síntoma, causa y solución |

| Referencia | |
|---|---|
| [Especificación de la API](docs/openapi.json) | OpenAPI (en vivo, en `/docs`) |
| [Contrato de plantilla v1.1](docs/template-contract.md) | Interfaz chart ↔ motor |
| [Arquitectura](docs/design/arquitectura_motor_orquestacion.md) | Documento de diseño |
| [Plan de pruebas](docs/design/plan_de_pruebas.md) | Casos por fase |
| [Matriz de trazabilidad](docs/matriz-trazabilidad-tests.md) | Criterios ↔ tests ↔ evidencia |
| [Ejemplos de UERANSIM](docs/ueransim/) | `gnb.example.yaml`, `ue.example.yaml` (claves de ejemplo) |

| Evidencia | |
|---|---|
| [Validación del MVP](docs/validacion-mvp.md) | Criterios 1–7 |
| [Spike de red y gate F4a](docs/spike-netpol.md) | NetworkPolicies y exposición |
| [Validación E2E](docs/validacion-e2e.md) | Procedimiento de los escenarios de sistema |
| [Historial de versiones](CHANGELOG.md) | Por fases |

## Estructura

| Carpeta | Contenido |
|---|---|
| `app/` | API (FastAPI), servicios, orquestación (único código que habla con K8s y Helm) y datos |
| `charts/` | Plantilla `open5gs-core-full` y values de ejemplo del contrato |
| `scripts/` | Seed, prueba de humo y métricas |
| `tests/` | `unit/`, `integration/` (clúster real) y `chart/` (gates y verificaciones del chart) |
| `alembic/` | Migraciones |

## Desarrollo

```bash
uv run pytest                  # suite unitaria; no necesita clúster ni helm
uv run pytest --cov=app        # con cobertura (falla por debajo del 80 %)
uv run ruff check app tests    # lint
uv run python -m tests.unit.test_openapi_export   # regenerar docs/openapi.json
uv run python -m tests.unit.test_e2e_helpers      # regenerar los ejemplos de UERANSIM
```

Las pruebas de integración (`-m integration`) requieren el clúster real; ver
[validacion-e2e.md](docs/validacion-e2e.md). Las unitarias usan siempre clientes falsos de
Kubernetes y Helm.
