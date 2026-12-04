"""Autenticación: login y validación de JWT (C1, habilitadores)."""

from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_token,
    hash_password,
    verify_password,
)
from tests.conftest import SEED_EMAIL, SEED_PASSWORD, Seeded


def test_login_ok(client: TestClient, seeded: Seeded, settings: Settings) -> None:
    resp = client.post("/auth/login", data={"username": SEED_EMAIL, "password": SEED_PASSWORD})

    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == settings.JWT_EXPIRES_SECONDS
    payload = decode_token(body["access_token"], settings)
    assert payload.sub == seeded.user.id
    assert payload.role == "student"
    assert payload.iss == "5g-orchestrator"
    assert payload.exp > payload.iat


def test_login_wrong_password_401(client: TestClient, seeded: Seeded) -> None:
    resp = client.post("/auth/login", data={"username": SEED_EMAIL, "password": "incorrecta"})

    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_CREDENTIALS"


def test_login_unknown_user_401(client: TestClient, seeded: Seeded) -> None:
    resp = client.post("/auth/login", data={"username": "nadie@example.com", "password": "x"})

    assert resp.status_code == 401


def test_expired_token_401(client: TestClient, seeded: Seeded, settings: Settings) -> None:
    ahora = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(seeded.user.id),
            "role": "student",
            "iat": ahora - timedelta(hours=2),
            "exp": ahora - timedelta(hours=1),
            "iss": "5g-orchestrator",
        },
        settings.JWT_SECRET,
        algorithm="HS256",
    )

    resp = client.get("/testbeds", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_TOKEN"


def test_missing_or_garbage_token_401(client: TestClient, seeded: Seeded) -> None:
    assert client.get("/testbeds").status_code == 401
    resp = client.get("/testbeds", headers={"Authorization": "Bearer basura"})
    assert resp.status_code == 401


def test_token_wrong_signature_or_issuer_rejected(settings: Settings) -> None:
    ahora = datetime.now(UTC)
    base = {"sub": "1", "role": "student", "iat": ahora, "exp": ahora + timedelta(hours=1)}
    firmado_mal = jwt.encode({**base, "iss": "5g-orchestrator"}, "otro-secreto", algorithm="HS256")
    otro_emisor = jwt.encode({**base, "iss": "otro"}, settings.JWT_SECRET, algorithm="HS256")

    for token in (firmado_mal, otro_emisor):
        try:
            decode_token(token, settings)
        except InvalidTokenError:
            continue
        raise AssertionError("el token debía rechazarse")


def test_password_hash_roundtrip(settings: Settings) -> None:
    hashed = hash_password("secreta-123")

    assert hashed != "secreta-123"
    assert verify_password("secreta-123", hashed)
    assert not verify_password("otra", hashed)
    assert create_access_token(7, "admin", settings)


def test_verify_password_corrupt_hash_false() -> None:
    """Un hash ilegible en la DB es una clave que no verifica, nunca un 500."""

    assert not verify_password("secreta-123", "esto-no-es-un-hash-argon2")
