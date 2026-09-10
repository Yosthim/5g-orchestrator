"""Configuración por entorno del motor de orquestación.

Toda constante operativa del sistema sale de :class:`Settings`; ningún módulo
debe leer variables de entorno por su cuenta.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Parámetros de arranque del motor (Fase 0)."""

    DATABASE_URL: str = "sqlite:///./orchestrator.db"
    KUBECONFIG_PATH: str = "/etc/rancher/k3s/k3s.yaml"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Devuelve la instancia única de :class:`Settings` (cacheada)."""

    return Settings()
