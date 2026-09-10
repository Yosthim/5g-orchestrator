"""Fixtures base de la suite unitaria.

Frontera de mocking: ``K8sClient`` (y en fases posteriores ``HelmClient``). Todo
lo que está por encima se ejerce real. DB: SQLite in-memory por test.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db, get_k8s
from app.db.models import Base
from app.main import create_app


class FakeK8sClient:
    """Doble en memoria del ``K8sClient``. En Fase 0 solo implementa ``ping``.

    Base extensible para fases posteriores: ``call_log`` registra el orden de
    llamadas y ``fail_on`` marca métodos que deben simular fallo.
    """

    def __init__(self) -> None:
        self.call_log: list[str] = []
        self.fail_on: set[str] = set()

    def ping(self) -> bool:
        self.call_log.append("ping")
        return "ping" not in self.fail_on


@pytest.fixture
def db_session() -> Iterator[Session]:
    """Sesión SQLite in-memory con el schema creado desde los modelos."""

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    testing_session = sessionmaker(bind=engine, autoflush=False, future=True)
    session = testing_session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def fake_k8s() -> FakeK8sClient:
    """Cliente K8s falso sano (``ping() -> True``)."""

    return FakeK8sClient()


@pytest.fixture
def client(db_session: Session, fake_k8s: FakeK8sClient) -> Iterator[TestClient]:
    """``TestClient`` con ``get_db`` y ``get_k8s`` sobrescritos."""

    def _override_get_db() -> Iterator[Session]:
        yield db_session

    app = create_app()
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_k8s] = lambda: fake_k8s
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
