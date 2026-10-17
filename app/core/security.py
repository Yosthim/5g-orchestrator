"""Contraseñas (Argon2id vía pwdlib) y tokens JWT (HS256 vía PyJWT)."""

from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash
from pydantic import BaseModel

from app.core.config import Settings

_ISSUER = "5g-orchestrator"
_ALGORITHM = "HS256"
_password_hash = PasswordHash.recommended()


class InvalidTokenError(Exception):
    """Token ausente, malformado, con firma inválida o expirado."""


class TokenPayload(BaseModel):
    sub: int
    role: str
    exp: int
    iat: int
    iss: str


def hash_password(plain: str) -> str:
    return _password_hash.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _password_hash.verify(plain, hashed)
    except Exception:
        return False


def create_access_token(user_id: int, role: str, settings: Settings) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),  # PyJWT >= 2.10 exige str
        "role": role,
        "iat": now,
        "exp": now + timedelta(seconds=settings.JWT_EXPIRES_SECONDS),
        "iss": _ISSUER,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=_ALGORITHM)


def decode_token(token: str, settings: Settings) -> TokenPayload:
    try:
        data = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[_ALGORITHM],
            issuer=_ISSUER,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
        return TokenPayload(**{**data, "sub": int(data["sub"])})
    except (jwt.InvalidTokenError, ValueError, KeyError) as exc:
        raise InvalidTokenError(str(exc)) from exc
