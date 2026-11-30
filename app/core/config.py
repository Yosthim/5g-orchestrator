"""Configuración por entorno del motor de orquestación.

Toda constante operativa del sistema sale de :class:`Settings`; ningún módulo
debe leer variables de entorno por su cuenta.
"""

import ipaddress
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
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

    # --- Fase 4 ---
    # Rango "inicio-fin" de IPs externas (⊆ IPAddressPool de MetalLB); vacío en hostport.
    EXTERNAL_IP_POOL: str = ""
    # CIDR origen permitido para NGAP/GTP-U (NP-4) cuando el testbed no indica uno.
    RAN_DEFAULT_CIDR: str = "192.168.1.0/24"
    # NODE_IP (F1) en dedicated-ip ya no es la IP de exposición: es la que NP-5 excluye (Q-7).

    # --- Fase 5 ---
    # Reserva del sistema restada al allocatable del clúster en la admisión (formato K8s).
    SYSTEM_RESERVE_CPU: str = "2"
    SYSTEM_RESERVE_MEM: str = "3Gi"
    MAX_CONCURRENT_DEPLOYS: int = 3  # helm installs simultáneos (semáforo global)
    # Proceso único: WORKERS es la declaración del operador; además se rechazan las
    # variables con las que uvicorn arranca varios workers. Cualquiera != 1 → RuntimeError.
    WORKERS: int = 1
    WEB_CONCURRENCY: int | None = None
    UVICORN_WORKERS: int | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @model_validator(mode="after")
    def _validar_arranque(self) -> "Settings":
        """Validación de arranque (spec F4 §4.3; F5): si falla, el motor no arranca."""

        from app.orchestration.k8s_client import parse_k8s_quantity

        for nombre in ("SYSTEM_RESERVE_CPU", "SYSTEM_RESERVE_MEM"):
            try:
                parse_k8s_quantity(getattr(self, nombre))
            except ValueError as exc:
                raise ValueError(f"{nombre} inválido: {exc}") from exc
        if self.MAX_CONCURRENT_DEPLOYS < 1:
            raise ValueError("MAX_CONCURRENT_DEPLOYS debe ser >= 1")

        reservadas = [
            ("POD_CIDR", ipaddress.ip_network(self.POD_CIDR)),
            ("SERVICE_CIDR", ipaddress.ip_network(self.SERVICE_CIDR)),
        ]
        try:
            ran = ipaddress.ip_network(self.RAN_DEFAULT_CIDR, strict=True)
        except ValueError as exc:
            raise ValueError(f"RAN_DEFAULT_CIDR inválido: {exc}") from exc
        for nombre, red in reservadas:
            if ran.overlaps(red):
                raise ValueError(f"RAN_DEFAULT_CIDR {ran} se solapa con {nombre} {red}")

        if self.EXPOSURE_MODE != "dedicated-ip":
            return self

        from app.orchestration.endpoints import IPAllocator

        if not self.EXTERNAL_IP_POOL.strip():
            raise ValueError("EXPOSURE_MODE=dedicated-ip exige EXTERNAL_IP_POOL")
        pool = [ipaddress.IPv4Address(ip) for ip in IPAllocator.parse_pool(self.EXTERNAL_IP_POOL)]
        for nombre, red in reservadas:
            if any(ip in red for ip in pool):
                raise ValueError(f"EXTERNAL_IP_POOL se solapa con {nombre} {red}")
        try:
            node_ip = ipaddress.IPv4Address(self.NODE_IP)
        except ValueError as exc:
            raise ValueError(f"NODE_IP no es una IPv4 válida: {self.NODE_IP!r}") from exc
        if node_ip in pool:
            raise ValueError(f"NODE_IP {node_ip} está dentro de EXTERNAL_IP_POOL")
        if node_ip in ran:
            raise ValueError(f"NODE_IP {node_ip} está dentro de RAN_DEFAULT_CIDR {ran}")
        return self


@lru_cache
def get_settings() -> Settings:
    """Devuelve la instancia única de :class:`Settings` (cacheada)."""

    return Settings()
