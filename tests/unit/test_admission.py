"""F5 — control de admisión (A5-1) y lock de creación (A5-2)."""

import json
import threading
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import AdmissionRejection, Testbed, User
from app.orchestration.endpoints import IPAllocator
from app.orchestration.k8s_client import parse_k8s_quantity
from app.schemas.testbed import TestbedCreate
from app.services.admission import (
    AdmissionService,
    InsufficientCapacity,
    format_cpu,
    format_memory,
)
from app.services.errors import ApiError
from app.services.testbeds import TestbedService
from tests.conftest import (
    OTHER_EMAIL,
    SEED_EMAIL,
    FakeK8sClient,
    RecordingOrchestration,
    Seeded,
    build_payload,
    insert_testbed,
    login_headers,
    make_user,
    seed_basic,
)

GI = 2**30


def _rechazos(factory: sessionmaker[Session]) -> list[AdmissionRejection]:
    # Sesión NUEVA: la fila de auditoría debe haber sobrevivido al rechazo.
    with factory() as s:
        return list(s.scalars(select(AdmissionRejection)))


def _n_testbeds(factory: sessionmaker[Session]) -> int:
    with factory() as s:
        return s.scalar(select(func.count()).select_from(Testbed)) or 0


def _admission(db: Session, k8s: FakeK8sClient, settings: Settings) -> AdmissionService:
    return AdmissionService(db, k8s, settings)  # type: ignore[arg-type]


# ---------------------------------------------------------------- utilidades puras


def test_parse_k8s_quantity() -> None:
    assert parse_k8s_quantity("500m") == Decimal("0.5")
    assert parse_k8s_quantity("4Gi") == 4 * GI
    assert parse_k8s_quantity("2") == 2 and isinstance(parse_k8s_quantity("2"), int)
    assert parse_k8s_quantity("1.5") == Decimal("1.5")
    assert parse_k8s_quantity("128Mi") == 128 * 2**20
    assert parse_k8s_quantity("1G") == 10**9
    assert parse_k8s_quantity("2000m") == 2
    assert parse_k8s_quantity("16318412Ki") == 16318412 * 1024
    for malo in ("", "abc", "4XB", "-1", "1..2"):
        with pytest.raises(ValueError):
            parse_k8s_quantity(malo)


def test_capacity_formatting() -> None:
    assert format_cpu(Decimal(1)) == "1"
    assert format_cpu(Decimal("0.5")) == "500m"
    assert format_cpu(Decimal(-1)) == "0"
    assert format_memory(2 * GI) == "2Gi"
    assert format_memory(512 * 2**20) == "512Mi"
    assert format_memory(GI + 1) == "1024Mi"  # redondeo hacia abajo
    assert format_memory(-5) == "0"


# ---------------------------------------------------------------- AdmissionService


def test_admission_accepts_when_fits(
    db_session: Session, seeded: Seeded, fake_k8s: FakeK8sClient, settings: Settings
) -> None:
    fake_k8s.allocatable = (Decimal(8), 16 * GI)

    _admission(db_session, fake_k8s, settings).check(seeded.flavor, seeded.user.id)

    assert db_session.scalar(select(func.count()).select_from(AdmissionRejection)) == 0


def test_admission_counts_pending_creating(
    db_session: Session, seeded: Seeded, fake_k8s: FakeK8sClient, settings: Settings,
    other_user: User,
) -> None:
    # libre = 7 − 2 (reserva) = 5 CPU: cabe un small (2) … salvo que los no terminales sumen.
    fake_k8s.allocatable = (Decimal(7), 64 * GI)
    adm = _admission(db_session, fake_k8s, settings)
    adm.check(seeded.flavor, seeded.user.id)  # sin testbeds: cabe

    for estado, nombre in (("PENDING", "p"), ("CREATING", "c")):
        insert_testbed(db_session, other_user.id, seeded.template.id, estado, name=nombre)

    with pytest.raises(InsufficientCapacity) as exc:  # 5 − 4 = 1 CPU libre < 2
        adm.check(seeded.flavor, seeded.user.id)
    assert exc.value.available == {"cpu": "1", "memory": "53Gi"}


def test_admission_counts_error_state(
    db_session: Session, seeded: Seeded, fake_k8s: FakeK8sClient, settings: Settings,
    other_user: User,
) -> None:
    """Regla única de conteo (F5 §0 #2): ERROR suma en Σ, TERMINATED no."""

    fake_k8s.allocatable = (Decimal(5), 64 * GI)  # libre = 3 CPU
    adm = _admission(db_session, fake_k8s, settings)

    insert_testbed(db_session, other_user.id, seeded.template.id, "TERMINATED", name="t")
    adm.check(seeded.flavor, seeded.user.id)  # TERMINATED no cuenta: 3 ≥ 2

    insert_testbed(db_session, other_user.id, seeded.template.id, "ERROR", name="e")
    with pytest.raises(InsufficientCapacity):  # 3 − 2 = 1 < 2
        adm.check(seeded.flavor, seeded.user.id)


def test_admission_subtracts_reserve(
    db_session: Session, seeded: Seeded, fake_k8s: FakeK8sClient, settings: Settings
) -> None:
    fake_k8s.allocatable = (Decimal(4), 7 * GI)
    # Reserva por defecto 2 CPU / 3Gi → libre 2 CPU / 4Gi: cabe exacto.
    _admission(db_session, fake_k8s, settings).check(seeded.flavor, seeded.user.id)

    mas_cpu = settings.model_copy(update={"SYSTEM_RESERVE_CPU": "2500m"})
    with pytest.raises(InsufficientCapacity) as exc:
        _admission(db_session, fake_k8s, mas_cpu).check(seeded.flavor, seeded.user.id)
    assert exc.value.available["cpu"] == "1500m"

    mas_mem = settings.model_copy(update={"SYSTEM_RESERVE_MEM": "3584Mi"})
    with pytest.raises(InsufficientCapacity) as exc:
        _admission(db_session, fake_k8s, mas_mem).check(seeded.flavor, seeded.user.id)
    assert exc.value.available["memory"] == "3584Mi"


# ---------------------------------------------------------------- vía API


def test_admission_rejects_and_audits(
    recording_client: TestClient, rec_auth_headers: dict[str, str],
    recorder: RecordingOrchestration, fake_k8s: FakeK8sClient,
    session_factory: sessionmaker[Session], seeded: Seeded,
) -> None:
    fake_k8s.allocatable = (Decimal(3), 6 * GI)  # libre 1 CPU / 3Gi

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "INSUFFICIENT_CLUSTER_CAPACITY"
    assert "small" in body["detail"]
    assert body["capacity"] == {
        "requested": {"cpu": "2", "memory": "4Gi"},
        "available": {"cpu": "1", "memory": "3Gi"},
    }
    (fila,) = _rechazos(session_factory)
    assert (fila.user_id, fila.flavor_id) == (seeded.user.id, "small")
    assert json.loads(fila.requested) == {"cpu": "2", "memory": "4Gi"}
    assert json.loads(fila.available) == {"cpu": "1", "memory": "3Gi"}
    assert fila.created_at is not None
    assert _n_testbeds(session_factory) == 0
    assert recorder.deploys == []  # sin tarea


def test_admission_cluster_unavailable_503(
    recording_client: TestClient, rec_auth_headers: dict[str, str],
    recorder: RecordingOrchestration, fake_k8s: FakeK8sClient,
    session_factory: sessionmaker[Session],
) -> None:
    fake_k8s.unreachable = True

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 503
    assert resp.json()["code"] == "CLUSTER_UNAVAILABLE"
    assert _rechazos(session_factory) == []
    assert _n_testbeds(session_factory) == 0
    assert recorder.deploys == []


def test_post_rejection_order_capacity_name_first(
    recording_client: TestClient, rec_auth_headers: dict[str, str], fake_k8s: FakeK8sClient,
    db_session: Session, seeded: Seeded, session_factory: sessionmaker[Session],
) -> None:
    """Nombre repetido + sin capacidad → NAME_ALREADY_EXISTS y sin fila de auditoría."""

    insert_testbed(db_session, seeded.user.id, seeded.template.id, "ERROR", name="lab-uno")
    fake_k8s.allocatable = (Decimal(2), 4 * GI)  # libre 0

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "NAME_ALREADY_EXISTS"
    assert _rechazos(session_factory) == []


def test_post_rejection_order_quota_before_capacity(
    recording_client: TestClient, rec_auth_headers: dict[str, str], fake_k8s: FakeK8sClient,
    db_session: Session, seeded: Seeded, session_factory: sessionmaker[Session],
) -> None:
    for nombre in ("a1", "a2"):  # MAX_TESTBEDS_PER_USER = 2
        insert_testbed(db_session, seeded.user.id, seeded.template.id, "ERROR", name=nombre)
    fake_k8s.allocatable = (Decimal(2), 4 * GI)

    resp = recording_client.post("/testbeds", json=build_payload(), headers=rec_auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "USER_QUOTA_EXCEEDED"
    assert _rechazos(session_factory) == []
    assert "get_cluster_allocatable" not in fake_k8s.call_log


def test_post_rejection_order_capacity_before_pool(
    dedicated_client: TestClient, fake_k8s: FakeK8sClient, db_session: Session,
    seeded: Seeded, other_user: User, session_factory: sessionmaker[Session],
) -> None:
    """Sin capacidad + pool agotado → INSUFFICIENT_CLUSTER_CAPACITY (y queda auditado)."""

    for i, ip in enumerate(("192.168.10.60", "192.168.10.61", "192.168.10.62")):
        insert_testbed(db_session, other_user.id, seeded.template.id, "ACTIVE",
                       name=f"o{i}", ip=ip)
    fake_k8s.allocatable = (Decimal(8), 16 * GI)  # 3 small ocupan 6 de 6 libres
    headers = login_headers(dedicated_client, SEED_EMAIL)

    resp = dedicated_client.post("/testbeds", json=build_payload(), headers=headers)

    assert resp.status_code == 409
    assert resp.json()["code"] == "INSUFFICIENT_CLUSTER_CAPACITY"
    assert len(_rechazos(session_factory)) == 1

    # Con capacidad, el mismo pool agotado da IP_POOL_EXHAUSTED.
    fake_k8s.allocatable = (Decimal(64), 256 * GI)
    resp = dedicated_client.post("/testbeds", json=build_payload(), headers=headers)
    assert resp.status_code == 409 and resp.json()["code"] == "IP_POOL_EXHAUSTED"


def test_integrity_error_mapped_409(
    client: TestClient, auth_headers: dict[str, str], fake_k8s: FakeK8sClient,
    seeded: Seeded, session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un INSERT que choca con UNIQUE(user_id, name) tras las comprobaciones → 409, no 500.

    Con el lock no puede ocurrir dentro del proceso: se simula con una fila que aparece
    (otra sesión) entre la comprobación del nombre y el INSERT.
    """

    original = fake_k8s.get_cluster_allocatable

    def _allocatable_con_intruso() -> tuple[Decimal, int]:
        with session_factory() as otra:
            insert_testbed(otra, seeded.user.id, seeded.template.id, "ERROR", name="lab-uno")
        return original()

    monkeypatch.setattr(fake_k8s, "get_cluster_allocatable", _allocatable_con_intruso)

    resp = client.post("/testbeds", json=build_payload(), headers=auth_headers)

    assert resp.status_code == 409
    assert resp.json()["code"] == "NAME_ALREADY_EXISTS"


# ---------------------------------------------------------------- concurrencia (hilos)


def _carrera(
    factory: sessionmaker[Session],
    k8s: FakeK8sClient,
    settings: Settings,
    intentos: list[tuple[int, dict[str, object]]],
) -> list[str]:
    """Lanza un ``TestbedService.create`` por intento, a la vez (barrier), cada uno con
    su propia sesión como dos requests; devuelve "ok" o el código de error de cada uno."""

    barrera = threading.Barrier(len(intentos))
    resultados: list[str] = []
    guard = threading.Lock()

    def _uno(user_id: int, payload: dict[str, object]) -> None:
        with factory() as db:
            user = db.get(User, user_id)
            svc = TestbedService(db, k8s, settings)  # type: ignore[arg-type]
            barrera.wait(timeout=5)
            try:
                svc.create(user, TestbedCreate(**payload))  # type: ignore[arg-type]
                r = "ok"
            except ApiError as exc:
                r = exc.code
            except Exception as exc:  # se registra para la aserción (p. ej. IntegrityError)
                r = f"{type(exc).__name__}"
        with guard:
            resultados.append(r)

    hilos = [threading.Thread(target=_uno, args=a) for a in intentos]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=15)
    assert all(not h.is_alive() for h in hilos)
    return sorted(resultados)


@pytest.fixture
def ventana_de_carrera(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensancha la ventana TOCTOU: pausa DESPUÉS de leer Σ (admisión) y las IPs ocupadas
    y ANTES del INSERT. Sin ``CREATION_LOCK`` ambos hilos leerían el mismo estado."""

    original = IPAllocator.allocate

    def _lento(self: IPAllocator, db: Session) -> str:
        ip = original(self, db)
        time.sleep(0.2)
        return ip

    monkeypatch.setattr(IPAllocator, "allocate", _lento)


@pytest.fixture
def f5_ids(file_session_factory: sessionmaker[Session]) -> tuple[int, int, int, int]:
    """Seed en SQLite de archivo: ``(user seed, plantilla, estudiante 1, estudiante 2)``."""

    with file_session_factory() as s:
        seeded = seed_basic(s)
        u1 = make_user(s, OTHER_EMAIL).id
        u2 = make_user(s, "tercero@example.com").id
        return seeded.user.id, seeded.template.id, u1, u2


def test_creation_lock_serializes(
    file_session_factory: sessionmaker[Session], f5_ids: tuple[int, int, int, int],
    fake_k8s: FakeK8sClient, settings: Settings, ventana_de_carrera: None,
) -> None:
    """2 POST simultáneos con capacidad para 1: exactamente uno admitido, sin IntegrityError."""

    _, _, u1, u2 = f5_ids
    fake_k8s.allocatable = (Decimal(4), 64 * GI)  # libre 2 CPU: un small
    # dedicated-ip con pool amplio: en hostport la IP del nodo es única y el segundo
    # chocaría por la IP, ocultando la carrera de capacidad que se quiere probar.
    ded = settings.model_copy(update={
        "EXPOSURE_MODE": "dedicated-ip", "EXTERNAL_IP_POOL": "192.168.10.60-192.168.10.69",
    })

    res = _carrera(file_session_factory, fake_k8s, ded,
                   [(u1, build_payload(name="lab-a")), (u2, build_payload(name="lab-b"))])

    assert res == ["INSUFFICIENT_CLUSTER_CAPACITY", "ok"]
    assert _n_testbeds(file_session_factory) == 1
    assert len(_rechazos(file_session_factory)) == 1


def test_creation_lock_serializes_ip(
    file_session_factory: sessionmaker[Session], f5_ids: tuple[int, int, int, int],
    fake_k8s: FakeK8sClient, settings_dedicated: Settings, ventana_de_carrera: None,
) -> None:
    """2 POST simultáneos con una sola IP libre: uno la recibe y el otro IP_POOL_EXHAUSTED."""

    seed_uid, tpl, u1, u2 = f5_ids
    with file_session_factory() as s:
        insert_testbed(s, seed_uid, tpl, "ACTIVE", name="x0", ip="192.168.10.60")
        insert_testbed(s, seed_uid, tpl, "ACTIVE", name="x1", ip="192.168.10.61")

    res = _carrera(file_session_factory, fake_k8s, settings_dedicated,
                   [(u1, build_payload(name="lab-a")), (u2, build_payload(name="lab-b"))])

    assert res == ["IP_POOL_EXHAUSTED", "ok"]  # nunca IP_POOL_CONFLICT (IntegrityError)
    with file_session_factory() as s:
        nuevas = s.scalars(select(Testbed.external_ip).where(Testbed.user_id.in_([u1, u2])))
        assert list(nuevas) == ["192.168.10.62"]


def test_user_quota_inside_lock(
    file_session_factory: sessionmaker[Session], f5_ids: tuple[int, int, int, int],
    fake_k8s: FakeK8sClient, settings_dedicated: Settings, ventana_de_carrera: None,
) -> None:
    """2 POST simultáneos del mismo usuario con 1 cupo libre: exactamente 1 admitido."""

    _, tpl, u1, _ = f5_ids
    with file_session_factory() as s:
        insert_testbed(s, u1, tpl, "ERROR", name="previo")  # 1 de 2

    res = _carrera(file_session_factory, fake_k8s, settings_dedicated,
                   [(u1, build_payload(name="lab-a")), (u1, build_payload(name="lab-b"))])

    assert res == ["USER_QUOTA_EXCEEDED", "ok"]
    with file_session_factory() as s:
        n = s.scalar(select(func.count()).select_from(Testbed).where(Testbed.user_id == u1))
    assert n == 2
