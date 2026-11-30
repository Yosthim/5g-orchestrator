"""Error de dominio que el handler de la app traduce a ``{detail, code}``."""

from typing import Any


class ApiError(Exception):
    """``extra`` añade campos al cuerpo (p. ej. ``capacity`` en el 409 de admisión)."""

    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.extra = extra or {}
