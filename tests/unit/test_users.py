"""F2: registro de usuarios, /users/me y require_admin (A2-1, A2-5)."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.models import User
from app.services.users import UserService
from tests.conftest import SEED_EMAIL, Seeded, login_headers, make_user

CLAVE = "clave-segura-123"


def test_register_ok(client: TestClient, db_session: Session) -> None:
    resp = client.post("/auth/register", json={"email": "nuevo@x.pe", "password": CLAVE})

    assert resp.status_code == 201
    body = resp.json()
    assert set(body) == {"id", "email", "role"}
    assert (body["email"], body["role"]) == ("nuevo@x.pe", "student")
    assert db_session.get(User, body["id"]).password_hash != CLAVE
    login_headers(client, "nuevo@x.pe", CLAVE)  # puede autenticarse


def test_register_duplicate_409(client: TestClient) -> None:
    client.post("/auth/register", json={"email": "a@x.pe", "password": CLAVE})

    resp = client.post("/auth/register", json={"email": "a@x.pe", "password": CLAVE})

    assert resp.status_code == 409 and resp.json()["code"] == "EMAIL_ALREADY_EXISTS"


def test_register_email_case_insensitive_409(client: TestClient, db_session: Session) -> None:
    client.post("/auth/register", json={"email": "a@x.pe", "password": CLAVE})

    resp = client.post("/auth/register", json={"email": "A@x.pe", "password": CLAVE})

    assert resp.status_code == 409 and resp.json()["code"] == "EMAIL_ALREADY_EXISTS"
    assert len(db_session.scalars(select(User)).all()) == 1


def test_register_stores_email_lowercase_and_login_ignores_case(
    client: TestClient, db_session: Session
) -> None:
    resp = client.post("/auth/register", json={"email": "Mixto@X.pe", "password": CLAVE})

    assert resp.json()["email"] == "mixto@x.pe"
    assert db_session.scalar(select(User.email)) == "mixto@x.pe"
    login_headers(client, "MIXTO@x.PE", CLAVE)


def test_register_integrity_race_409(client: TestClient, db_session: Session) -> None:
    make_user(db_session, "carrera@x.pe")

    # El chequeo previo no ve la fila (carrera): el INSERT choca con UNIQUE(email).
    with patch.object(UserService, "_por_email", return_value=None):
        resp = client.post("/auth/register", json={"email": "carrera@x.pe", "password": CLAVE})

    assert resp.status_code == 409 and resp.json()["code"] == "EMAIL_ALREADY_EXISTS"


@pytest.mark.parametrize(
    "body",
    [
        {"email": "no-es-email", "password": CLAVE},
        {"email": "b@x.pe", "password": "corta"},
        {"email": "b@x.pe"},
    ],
)
def test_register_invalid_payload_422(client: TestClient, body: dict[str, str]) -> None:
    assert client.post("/auth/register", json=body).status_code == 422


def test_users_me(client: TestClient, auth_headers: dict[str, str], seeded: Seeded) -> None:
    resp = client.get("/users/me", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json() == {"id": seeded.user.id, "email": SEED_EMAIL, "role": "student"}


def test_users_me_requires_auth(client: TestClient) -> None:
    assert client.get("/users/me").status_code == 401


def test_require_admin_rejects_student_403(seeded: Seeded) -> None:
    with pytest.raises(HTTPException) as exc:
        require_admin(seeded.user)

    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "NOT_ADMIN"


def test_require_admin_accepts_admin(db_session: Session, seeded: Seeded) -> None:
    admin = make_user(db_session, "jefe@x.pe", role="admin")

    assert require_admin(admin) is admin
