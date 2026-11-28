"""Schemas de usuarios (registro y perfil)."""

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def normalizar_email(email: str) -> str:
    """Forma canónica del email: sin espacios exteriores y en minúsculas."""

    return email.strip().lower()


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)

    @field_validator("email", mode="after")
    @classmethod
    def _email_en_minusculas(cls, v: str) -> str:
        return normalizar_email(v)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    role: str
