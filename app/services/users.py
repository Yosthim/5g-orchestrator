"""Registro y autenticación de usuarios."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.db.models import User
from app.schemas.user import UserCreate, normalizar_email
from app.services.errors import ApiError


def _email_duplicado() -> ApiError:
    return ApiError(409, "EMAIL_ALREADY_EXISTS", "Ya existe un usuario con ese email")


class UserService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def _por_email(self, email: str) -> User | None:
        return self._db.scalar(select(User).where(User.email == email))

    def register(self, payload: UserCreate) -> User:
        """Crea un usuario ``student``; ``409 EMAIL_ALREADY_EXISTS`` si el email ya existe."""

        email = normalizar_email(payload.email)
        if self._por_email(email) is not None:
            raise _email_duplicado()
        user = User(email=email, password_hash=hash_password(payload.password), role="student")
        self._db.add(user)
        try:
            self._db.commit()
        except IntegrityError as exc:  # carrera entre el chequeo y el INSERT
            self._db.rollback()
            raise _email_duplicado() from exc
        self._db.refresh(user)
        return user

    def authenticate(self, email: str, password: str) -> User | None:
        user = self._por_email(normalizar_email(email))
        if user is None or not verify_password(password, user.password_hash):
            return None
        return user
