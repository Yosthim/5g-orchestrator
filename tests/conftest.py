"""Fixtures base de la suite unitaria.

Frontera de mocking: ``K8sClient`` y ``HelmClient`` (fakes en memoria). Todo lo
que está por encima se ejerce real. DB: SQLite in-memory por test.
"""

import os
import threading
from decimal import Decimal

# ``Settings`` exige estas variables y ``app.db.session`` la instancia al importarse;
# deben existir ANTES de importar ``app`` (CI no tiene .env).
os.environ.setdefault("JWT_SECRET", "secreto-de-pruebas-no-usar-en-produccion")
os.environ.setdefault("NODE_IP", "10.0.2.15")

from collections.abc import Callable, Iterator  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from kubernetes.client.rest import ApiException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.api.deps import get_db, get_helm, get_k8s, get_orchestration  # noqa: E402
from app.core.config import Settings, get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.models import Base, Flavor, Template, Testbed, User  # noqa: E402
from app.main import create_app, startup_sequence  # noqa: E402
from app.orchestration.helm_client import HelmError  # noqa: E402
from app.orchestration.k8s_client import ClusterUnavailable, NamespaceNotFound  # noqa: E402
from app.orchestration.service import OrchestrationService  # noqa: E402
from app.schemas.testbed import PodStatus, ServiceInfo, Subscriber  # noqa: E402

SEED_EMAIL = "seed@example.com"
SEED_PASSWORD = "clave-de-prueba-123"


def default_pods() -> list[PodStatus]:
    """Core sano: CNFs Ready + pods de Jobs hook en Succeeded."""

    cnfs = [
        PodStatus(name=f"core-{n}-abc", cnf=n, kind="cnf", phase="Running", ready=True,
                  pod_ip=f"10.42.0.{i + 10}", restart_count=0)
        for i, n in enumerate(["amf", "smf", "upf", "nrf", "mongodb"])
    ]
    jobs = [
        PodStatus(name=f"core-{n}-xyz", cnf=n, kind="job", phase="Succeeded", ready=False,
                  pod_ip=None, restart_count=0)
        for n in ("subscribers", "core-ready")
    ]
    return cnfs + jobs


class FakeK8sClient:
    """Doble en memoria del ``K8sClient``.

    ``call_log`` registra el orden de llamadas; ``fail_on`` marca métodos que lanzan
    ``ApiException(500)``. Al crear un namespace se copian ``default_pods`` a
    ``pods_by_ns`` (el nombre del namespace es aleatorio). Desde F4 guarda los objetos
    de aislamiento recibidos en ``quotas``, ``limit_ranges`` y ``netpols`` por namespace.

    F5: ``allocatable`` (cpu, bytes) del clúster — grande por defecto para no interferir;
    ``unreachable``
    simula el túnel caído (``ping`` False y lecturas → ``ClusterUnavailable``);
    ``lb_without_ip_by_ns`` alimenta el diagnóstico de Services LoadBalancer sin IP.
    """

    def __init__(self, call_log: list[str] | None = None) -> None:
        self.call_log: list[str] = call_log if call_log is not None else []
        self.fail_on: set[str] = set()
        self.namespaces: dict[str, dict[str, str]] = {}
        self.pods_by_ns: dict[str, list[PodStatus]] = {}
        self.services_by_ns: dict[str, list[ServiceInfo]] = {}
        self.default_pods: list[PodStatus] = default_pods()
        self.quotas: dict[str, Any] = {}
        self.limit_ranges: dict[str, Any] = {}
        self.netpols: dict[str, list[Any]] = {}
        self.allocatable: tuple[Decimal, int] = (Decimal(64), 256 * 2**30)
        self.unreachable = False
        self.lb_without_ip_by_ns: dict[str, list[str]] = {}

    def _call(self, name: str) -> None:
        self.call_log.append(name)
        if name in self.fail_on:
            raise ApiException(status=500, reason=f"fallo simulado en {name}")

    def _lectura(self, name: str) -> None:
        self._call(name)
        if self.unreachable:
            raise ClusterUnavailable(f"clúster inalcanzable (simulado) en {name}")

    def ping(self) -> bool:
        self.call_log.append("ping")
        return "ping" not in self.fail_on and not self.unreachable

    def get_cluster_allocatable(self) -> tuple[Decimal, int]:
        self._lectura("get_cluster_allocatable")
        return self.allocatable

    def get_services_without_external_ip(self, namespace: str) -> list[str]:
        self._lectura("get_services_without_external_ip")
        return list(self.lb_without_ip_by_ns.get(namespace, []))

    def create_namespace(self, name: str, labels: dict[str, str]) -> None:
        self._call("create_namespace")
        self.namespaces[name] = labels
        self.pods_by_ns[name] = [p.model_copy() for p in self.default_pods]

    def delete_namespace(self, name: str) -> None:
        self._call("delete_namespace")
        self.namespaces.pop(name, None)
        self.pods_by_ns.pop(name, None)

    def apply_resource_quota(self, ns: str, quota: Any) -> None:
        self._call("apply_resource_quota")
        self.quotas[ns] = quota

    def apply_limit_range(self, ns: str, lr: Any) -> None:
        self._call("apply_limit_range")
        self.limit_ranges[ns] = lr

    def apply_network_policies(self, ns: str, policies: list[Any]) -> None:
        self._call("apply_network_policies")
        self.netpols[ns] = list(policies)

    def namespace_exists(self, name: str) -> bool:
        self._lectura("namespace_exists")
        return name in self.namespaces

    def get_pods_status(self, namespace: str) -> list[PodStatus]:
        self._lectura("get_pods_status")
        if namespace not in self.namespaces and namespace not in self.pods_by_ns:
            raise NamespaceNotFound(namespace)
        return list(self.pods_by_ns.get(namespace, []))

    def get_services(self, namespace: str) -> list[ServiceInfo]:
        self._lectura("get_services")
        if namespace not in self.namespaces and namespace not in self.services_by_ns:
            raise NamespaceNotFound(namespace)
        return list(self.services_by_ns.get(namespace, []))


ResultadoHelm = str | dict[str, str]  # "ok" | "error" | {nombre_archivo_values: "ok"|"error"}


def _resultado(config: ResultadoHelm, values_file: str) -> str:
    if isinstance(config, dict):
        return config.get(Path(values_file).name, "ok")
    return config


class FakeHelmClient:
    """Doble del ``HelmClient``: captura los values y simula ok/error/timeout.

    ``lint_result``/``template_result`` aceptan un resultado global o uno por archivo de
    values (clave = nombre del archivo). ``lint_calls``/``template_calls`` registran el
    nombre del archivo de values de cada llamada y ``charts_seen`` la ruta del chart.

    F5: ``status_by_ns`` fija lo que devuelve ``status`` (por defecto ``"deployed"`` si
    hubo install en ese namespace, ``None`` si no); ``install_gate`` (Event) bloquea
    ``install`` hasta que se libere y ``install_started`` avisa de que empezó.
    """

    def __init__(self, call_log: list[str] | None = None) -> None:
        self.call_log: list[str] = call_log if call_log is not None else []
        self.install_result = "ok"  # ok | error | timeout
        self.lint_result: ResultadoHelm = "ok"
        self.template_result: ResultadoHelm = "ok"
        self.show_chart_result: dict[str, str | None] = {
            "name": "open5gs-core-full", "version": "1.1.0", "contract": "1.1",
        }
        self.lint_calls: list[str] = []
        self.template_calls: list[str] = []
        self.charts_seen: list[str] = []
        self.last_values: dict[str, Any] | None = None
        self.last_release: str | None = None
        self.last_namespace: str | None = None
        self.last_chart: str | None = None
        self.installed: set[str] = set()
        self.status_by_ns: dict[str, str | None] = {}
        self.install_gate: threading.Event | None = None
        self.install_started = threading.Event()

    def install(
        self, release: str, chart_path: str, namespace: str, values: dict[str, Any]
    ) -> None:
        self.call_log.append("helm.install")
        self.last_release, self.last_chart = release, chart_path
        self.last_namespace, self.last_values = namespace, values
        self.install_started.set()
        if self.install_gate is not None:
            assert self.install_gate.wait(timeout=10), "install_gate nunca se liberó"
        self.installed.add(namespace)
        if self.install_result == "timeout":
            raise HelmError("timed out waiting for the condition")
        if self.install_result == "error":
            raise HelmError("helm upgrade --install falló: error simulado")

    def uninstall(self, release: str, namespace: str) -> None:
        self.call_log.append("helm.uninstall")
        self.installed.discard(namespace)

    def status(self, release: str, namespace: str) -> str | None:
        self.call_log.append("helm.status")
        if namespace in self.status_by_ns:
            return self.status_by_ns[namespace]
        return "deployed" if namespace in self.installed else None

    def lint(self, chart_path: str, values_file: str) -> None:
        self.call_log.append("helm.lint")
        self.lint_calls.append(Path(values_file).name)
        self.charts_seen.append(chart_path)
        if _resultado(self.lint_result, values_file) == "error":
            raise HelmError("lint falló", returncode=1, stderr="lint falló")

    def template(self, chart_path: str, values_file: str) -> None:
        self.call_log.append("helm.template")
        self.template_calls.append(Path(values_file).name)
        self.charts_seen.append(chart_path)
        if _resultado(self.template_result, values_file) == "error":
            raise HelmError("template falló", returncode=1, stderr="template falló")

    def show_chart(self, chart_path: str) -> dict[str, str | None]:
        self.call_log.append("helm.show_chart")
        self.charts_seen.append(chart_path)
        return dict(self.show_chart_result)


class RecordingOrchestration:
    """Orquestación que NO ejecuta nada: registra lo que recibiría la tarea."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory
        self.deploys: list[tuple[str, list[Subscriber]]] = []
        self.deletes: list[str] = []
        self.state_at_deploy: list[str] = []

    def deploy_testbed(self, testbed_id: str, subscribers: list[Subscriber]) -> None:
        with self._session_factory() as s:
            tb = s.get(Testbed, testbed_id)
            self.state_at_deploy.append(tb.state if tb else "<sin fila>")
        self.deploys.append((testbed_id, subscribers))

    def delete_testbed(self, testbed_id: str) -> None:
        self.deletes.append(testbed_id)


@dataclass
class Seeded:
    user: User
    flavor: Flavor
    template: Template


@pytest.fixture
def settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,  # hermético: el .env local (p. ej. dedicated-ip) no debe filtrarse
        JWT_SECRET="secreto-de-pruebas-no-usar-en-produccion",
        NODE_IP="10.0.2.15",
        KUBECONFIG_PATH="/tmp/kubeconfig-prueba",
    )


DEDICATED_POOL = "192.168.10.60-192.168.10.62"
RAN_DEFAULT = "10.99.0.0/24"


@pytest.fixture
def settings_dedicated() -> Settings:
    """Settings en modo ``dedicated-ip`` con un pool de tres IPs (.60–.62)."""

    return Settings(  # type: ignore[call-arg]
        _env_file=None,  # hermético: el .env local (p. ej. dedicated-ip) no debe filtrarse
        JWT_SECRET="secreto-de-pruebas-no-usar-en-produccion",
        NODE_IP="10.0.2.15",
        KUBECONFIG_PATH="/tmp/kubeconfig-prueba",
        EXPOSURE_MODE="dedicated-ip",
        EXTERNAL_IP_POOL=DEDICATED_POOL,
        RAN_DEFAULT_CIDR=RAN_DEFAULT,
    )


@pytest.fixture
def session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, future=True)
    engine.dispose()


@pytest.fixture
def db_session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def seeded(db_session: Session) -> Seeded:
    user = User(email=SEED_EMAIL, password_hash=hash_password(SEED_PASSWORD), role="student")
    flavor = Flavor(id="small", cpu="2", memory="4Gi", max_pods=15)
    template = Template(
        name="open5gs-core-full", version="1.1.0", chart_path="charts/open5gs-core-full-1.1.0.tgz"
    )
    db_session.add_all([user, flavor, template])
    db_session.commit()
    return Seeded(user=user, flavor=flavor, template=template)


@pytest.fixture
def call_log() -> list[str]:
    return []


@pytest.fixture
def fake_k8s(call_log: list[str]) -> FakeK8sClient:
    return FakeK8sClient(call_log)


@pytest.fixture
def fake_helm(call_log: list[str]) -> FakeHelmClient:
    return FakeHelmClient(call_log)


@pytest.fixture
def orchestration(
    fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> OrchestrationService:
    return OrchestrationService(fake_k8s, fake_helm, session_factory, settings)  # type: ignore[arg-type]


def _build_client(
    session_factory: sessionmaker[Session],
    settings: Settings,
    fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient,
    orch: Any,
) -> TestClient:
    def _override_get_db() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    def _startup() -> None:
        # Arranque real (proceso único → Reconciler) contra los fakes; sus llamadas no
        # cuentan en las aserciones de orden de los tests.
        startup_sequence(
            settings,
            OrchestrationService(fake_k8s, fake_helm, session_factory, settings),  # type: ignore[arg-type]
            argv=[],
        )
        fake_k8s.call_log.clear()
        fake_helm.call_log.clear()

    app = create_app(startup=_startup)
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_k8s] = lambda: fake_k8s
    app.dependency_overrides[get_helm] = lambda: fake_helm
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_orchestration] = lambda: orch
    return TestClient(app)


@pytest.fixture
def client(
    session_factory: sessionmaker[Session],
    settings: Settings,
    fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient,
    orchestration: OrchestrationService,
) -> Iterator[TestClient]:
    """``TestClient`` con orquestación REAL sobre fakes (la tarea corre al cerrar la request)."""

    with _build_client(session_factory, settings, fake_k8s, fake_helm, orchestration) as c:
        yield c


@pytest.fixture
def orchestration_dedicated(
    fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient,
    session_factory: sessionmaker[Session],
    settings_dedicated: Settings,
) -> OrchestrationService:
    return OrchestrationService(  # type: ignore[arg-type]
        fake_k8s, fake_helm, session_factory, settings_dedicated
    )


@pytest.fixture
def dedicated_client(
    session_factory: sessionmaker[Session],
    settings_dedicated: Settings,
    fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient,
    orchestration_dedicated: OrchestrationService,
) -> Iterator[TestClient]:
    """``TestClient`` en modo ``dedicated-ip`` con orquestación real sobre fakes."""

    with _build_client(
        session_factory, settings_dedicated, fake_k8s, fake_helm, orchestration_dedicated
    ) as c:
        yield c


@pytest.fixture
def recorder(session_factory: sessionmaker[Session]) -> RecordingOrchestration:
    return RecordingOrchestration(session_factory)


@pytest.fixture
def recording_client(
    session_factory: sessionmaker[Session],
    settings: Settings,
    fake_k8s: FakeK8sClient,
    fake_helm: FakeHelmClient,
    recorder: RecordingOrchestration,
) -> Iterator[TestClient]:
    """``TestClient`` cuya tarea solo se registra (no despliega)."""

    with _build_client(session_factory, settings, fake_k8s, fake_helm, recorder) as c:
        yield c


@pytest.fixture
def auth_headers(client: TestClient, seeded: Seeded) -> dict[str, str]:
    resp = client.post("/auth/login", data={"username": SEED_EMAIL, "password": SEED_PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
def rec_auth_headers(recording_client: TestClient, seeded: Seeded) -> dict[str, str]:
    resp = recording_client.post(
        "/auth/login", data={"username": SEED_EMAIL, "password": SEED_PASSWORD}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


OTHER_EMAIL = "otro@example.com"
ADMIN_EMAIL = "admin@example.com"


def make_user(db: Session, email: str, role: str = "student") -> User:
    """Inserta un usuario con la clave de pruebas ``SEED_PASSWORD``."""

    user = User(email=email, password_hash=hash_password(SEED_PASSWORD), role=role)
    db.add(user)
    db.commit()
    return user


def login_headers(client: TestClient, email: str, password: str = SEED_PASSWORD) -> dict[str, str]:
    resp = client.post("/auth/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
def other_user(db_session: Session, seeded: Seeded) -> User:
    """Segundo estudiante (no propietario de los testbeds del usuario seed)."""

    return make_user(db_session, OTHER_EMAIL)


@pytest.fixture
def admin_user(db_session: Session, seeded: Seeded) -> User:
    return make_user(db_session, ADMIN_EMAIL, role="admin")


@pytest.fixture
def admin_headers(client: TestClient, admin_user: User) -> dict[str, str]:
    return login_headers(client, ADMIN_EMAIL)


def build_payload(**overrides: Any) -> dict[str, Any]:
    """Cuerpo válido de ``POST /testbeds`` (PLMN 999/70, un suscriptor sin claves)."""

    body: dict[str, Any] = {
        "name": "lab-uno",
        "template_id": 1,
        "flavor_id": "small",
        "network_config": {
            "mcc": "999",
            "mnc": "70",
            "tac": 1,
            "slices": [{"sst": 1, "sd": "000001"}, {"sst": 1}],
            "dnn": "internet",
            "ue_subnet": "10.45.0.0/16",
            "subscribers": [{"imsi": "999700000000001"}],
        },
    }
    body.update(overrides)
    return body


# ================================================================ F5


def insert_testbed(
    db: Session,
    user_id: int,
    template_id: int,
    state: str,
    name: str = "uno",
    ip: str | None = None,
    flavor_id: str = "small",
) -> Testbed:
    """Inserta una fila de testbed en el estado dado (sin pasar por la API)."""

    tb = Testbed(
        id=f"id-{user_id}-{name}", user_id=user_id, template_id=template_id,
        flavor_id=flavor_id, name=name, namespace=f"tb-{user_id}-{name}", state=state,
        helm_release="core",
        network_config=(
            '{"mcc": "999", "mnc": "70", "tac": 1, "slices": [{"sst": 1}], '
            '"dnn": "internet", "ue_subnet": "10.45.0.0/16", '
            '"subscribers": [{"imsi": "999700000000001"}]}'
        ),
        external_ip=ip,
    )
    db.add(tb)
    db.commit()
    return tb


@pytest.fixture
def file_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    """SQLite en archivo, una conexión por sesión: para pruebas con hilos reales.

    La ``StaticPool`` in-memory comparte una sola conexión entre hilos y no
    representaría una carrera entre dos requests.
    """

    engine = create_engine(
        f"sqlite:///{tmp_path / 'f5.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, future=True)
    engine.dispose()


def seed_basic(db: Session) -> Seeded:
    """Usuario seed + flavor ``small`` (2 CPU / 4Gi) + plantilla, en cualquier sesión."""

    user = User(email=SEED_EMAIL, password_hash="x", role="student")
    flavor = Flavor(id="small", cpu="2", memory="4Gi", max_pods=15)
    template = Template(
        name="open5gs-core-full", version="1.1.0", chart_path="charts/open5gs-core-full-1.1.0.tgz"
    )
    db.add_all([user, flavor, template])
    db.commit()
    return Seeded(user=user, flavor=flavor, template=template)
