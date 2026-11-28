"""Router de autenticación: registro de estudiantes y login."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import get_user_service
from app.core.config import Settings, get_settings
from app.core.security import create_access_token
from app.schemas.auth import Token
from app.schemas.user import UserCreate, UserOut
from app.services.users import UserService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", status_code=201)
def register(payload: UserCreate, svc: UserService = Depends(get_user_service)) -> UserOut:
    return UserOut.model_validate(svc.register(payload))


@router.post("/login", response_model=Token)
def login(
    form: OAuth2PasswordRequestForm = Depends(),
    svc: UserService = Depends(get_user_service),
    settings: Settings = Depends(get_settings),
) -> Token:
    user = svc.authenticate(form.username, form.password)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail={"detail": "Credenciales inválidas", "code": "INVALID_CREDENTIALS"},
        )
    return Token(
        access_token=create_access_token(user.id, user.role, settings),
        expires_in=settings.JWT_EXPIRES_SECONDS,
    )
