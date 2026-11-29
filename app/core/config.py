"""Configuración por entorno del motor de orquestación.

Toda constante operativa del sistema sale de :class:`Settings`; ningún módulo
debe leer variables de entorno por su cuenta.
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Parámetros de arranque del motor."""

    DATABASE_URL: str = "sqlite:///./orchestrator.db"
    KUBECONFIG_PATH: str = "/etc/rancher/k3s/k3s.yaml"

    # --- Fase 1 ---
    JWT_SECRET: str
    JWT_EXPIRES_SECONDS: int = 3600
    NODE_IP: str  # IP del nodo K3s (exposición hostport)
    NGAP_NODEPORT: int = 30412
    CHARTS_DIR: str = "./charts"
    HELM_BIN: str = "helm"
    HELM_TIMEOUT: int = 600  # segundos; el subprocess usa HELM_TIMEOUT + 60
    EXPOSURE_MODE: Literal["hostport", "dedicated-ip"] = "hostport"
    HELM_RELEASE: str = "core"
    POD_CIDR: str = "10.42.0.0/16"
    SERVICE_CIDR: str = "10.43.0.0/16"
    SEED_EMAIL: str = "estudiante@example.com"
    SEED_PASSWORD: str | None = None

    # --- Fase 2 ---
    MAX_TESTBEDS_PER_USER: int = 2  # testbeds no terminales por usuario
    SEED_ADMIN_EMAIL: str = "admin@example.com"
    SEED_ADMIN_PASSWORD: str | None = None

    # --- Fase 3 ---
    MAX_CHART_BYTES: int = 5 * 1024 * 1024  # tope de subida de un .tgz de plantilla

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Devuelve la instancia única de :class:`Settings` (cacheada)."""

    return Settings()
