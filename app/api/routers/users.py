"""Router de usuarios: perfil del usuario autenticado."""

from fastapi import APIRouter, Depends

from app.api.deps import get_current_user
from app.db.models import User
from app.schemas.user import UserOut

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me")
def read_me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)
