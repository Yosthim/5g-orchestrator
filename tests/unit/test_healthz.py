"""Tests del endpoint ``/healthz`` (criterios A0-1 y A0-2)."""

from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_k8s
from app.main import create_app
from tests.conftest import FakeK8sClient


def test_healthz_ok(client: TestClient) -> None:
    """A0-1: app arriba → 200 con ``{status, db, k8s}`` en verde."""

    resp = client.get("/healthz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": True, "k8s": True}


def test_healthz_k8s_down_503(db_session: Session) -> None:
    """A0-2: ``ping()`` falla → 503 con ``code == K8S_UNAVAILABLE``."""

    fake = FakeK8sClient()
    fake.fail_on.add("ping")

    def _override_get_db() -> Iterator[Session]:
        yield db_session

    app = create_app()
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_k8s] = lambda: fake

    resp = TestClient(app).get("/healthz")

    assert resp.status_code == 503
    body = resp.json()
    assert body["code"] == "K8S_UNAVAILABLE"
    assert "detail" in body


def test_healthz_db_down_503(fake_k8s: FakeK8sClient) -> None:
    """A0-2: la sesión de DB revienta → 503 con ``code == DB_UNAVAILABLE``."""

    class _BrokenSession:
        def execute(self, *_args: object, **_kwargs: object) -> None:
            raise OperationalError("SELECT 1", {}, Exception("db caída"))

    def _override_get_db() -> Iterator[_BrokenSession]:
        yield _BrokenSession()

    app = create_app()
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_k8s] = lambda: fake_k8s

    resp = TestClient(app).get("/healthz")

    assert resp.status_code == 503
    body = resp.json()
    assert body["code"] == "DB_UNAVAILABLE"
    assert "detail" in body
