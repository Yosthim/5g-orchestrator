"""Schemas Pydantic de testbeds (contrato OpenAPI de la spec de Fase 1, §2)."""

import ipaddress
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

_HEX32 = r"^[0-9A-Fa-f]{32}$"


class Slice(BaseModel):
    sst: int = Field(ge=1, le=255)
    sd: str | None = Field(default=None, pattern=r"^[0-9A-Fa-f]{6}$")


class Subscriber(BaseModel):
    imsi: str = Field(pattern=r"^[0-9]{15}$")
    k: str | None = Field(default=None, pattern=_HEX32)
    opc: str | None = Field(default=None, pattern=_HEX32)

    @model_validator(mode="after")
    def _k_opc_en_pareja(self) -> "Subscriber":
        if (self.k is None) != (self.opc is None):
            raise ValueError("k y opc deben enviarse juntos o ninguno")
        return self


class SubscriberCredentials(BaseModel):
    imsi: str
    k: str
    opc: str
    generated: Literal[True] = True


class NetworkConfig(BaseModel):
    mcc: str = Field(pattern=r"^[0-9]{3}$")
    mnc: str = Field(pattern=r"^[0-9]{2,3}$")
    tac: int = Field(ge=1, le=16777215)
    slices: list[Slice] = Field(min_length=1, max_length=8)
    dnn: str = Field(pattern=r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,61}[A-Za-z0-9])?$")
    ue_subnet: str
    subscribers: list[Subscriber] = Field(min_length=1, max_length=10)
    # CIDR origen permitido para NGAP/GTP-U (NP-4). Si falta: RAN_DEFAULT_CIDR del motor.
    # El solape con POD_CIDR/SERVICE_CIDR lo valida TestbedService (depende de Settings).
    allowed_ran_cidr: str | None = None

    @model_validator(mode="after")
    def _validar(self) -> "NetworkConfig":
        prefijo = self.mcc + self.mnc
        imsis = [s.imsi for s in self.subscribers]
        for imsi in imsis:
            if not imsi.startswith(prefijo):
                raise ValueError(f"el IMSI {imsi} no empieza por mcc+mnc ({prefijo})")
        if len(set(imsis)) != len(imsis):
            raise ValueError("hay IMSIs duplicados")
        if "/" not in self.ue_subnet:
            raise ValueError("ue_subnet debe ser un CIDR con prefijo (p. ej. 10.45.0.0/16)")
        try:
            net = ipaddress.ip_network(self.ue_subnet, strict=True)
        except ValueError as exc:
            raise ValueError(f"ue_subnet inválida: {exc}") from exc
        if net.version != 4:
            raise ValueError("ue_subnet debe ser IPv4")
        if self.allowed_ran_cidr is not None:
            _validar_cidr("allowed_ran_cidr", self.allowed_ran_cidr, "192.168.1.0/24")
        return self


def _validar_cidr(campo: str, valor: str, ejemplo: str) -> None:
    """CIDR IPv4 con prefijo explícito y como dirección de red (bits de host a 0)."""

    if "/" not in valor:
        raise ValueError(f"{campo} debe ser un CIDR con prefijo (p. ej. {ejemplo})")
    try:
        net = ipaddress.ip_network(valor, strict=True)
    except ValueError as exc:
        raise ValueError(f"{campo} inválido: {exc}") from exc
    if net.version != 4:
        raise ValueError(f"{campo} debe ser IPv4")


class TestbedCreate(BaseModel):
    __test__ = False  # evita que pytest lo tome por una clase de test

    name: str = Field(pattern=r"^[a-z0-9-]{3,30}$")
    template_id: int
    flavor_id: str
    network_config: NetworkConfig


class TestbedAccepted(BaseModel):
    __test__ = False

    id: str
    name: str
    state: Literal["PENDING"]
    namespace: str
    template_id: int
    flavor_id: str
    created_at: str
    subscribers: list[SubscriberCredentials]
    links: dict[str, str]


class TestbedSummary(BaseModel):
    __test__ = False

    id: str
    name: str
    state: str
    flavor_id: str
    created_at: str


class PodStatus(BaseModel):
    name: str
    cnf: str
    kind: Literal["cnf", "job"]
    phase: str
    ready: bool
    pod_ip: str | None = None
    restart_count: int = 0


class ServicePort(BaseModel):
    name: str | None = None
    port: int
    protocol: str
    node_port: int | None = None


class ServiceInfo(BaseModel):
    cnf: str
    cluster_ip: str
    ports: list[ServicePort]


class TestbedDetail(TestbedSummary):
    __test__ = False

    state_reason: str | None = None
    namespace: str
    template_id: int
    network_config: dict[str, Any]
    updated_at: str
    # IP asignada (dedicated-ip) o NODE_IP (hostport); null en filas sin IP.
    external_ip: str | None = None
    # Calculada en vivo, nunca persistida: solo con state == ACTIVE (null en otro caso).
    health: Literal["HEALTHY", "DEGRADED", "UNKNOWN"] | None = None
    unhealthy_pods: list[str] = []
    pods: list[PodStatus] = []
    services: list[ServiceInfo] = []


class ErrorBody(BaseModel):
    detail: str
    code: str


class CapacityAmount(BaseModel):
    cpu: str
    memory: str


class Capacity(BaseModel):
    requested: CapacityAmount
    available: CapacityAmount


class CapacityError(ErrorBody):
    """Cuerpo del ``409 INSUFFICIENT_CLUSTER_CAPACITY`` (spec F5 §2; solo documentación)."""

    capacity: Capacity | None = None


class Endpoint(BaseModel):
    host: str
    port: int
    protocol: str


class ConnectionInfo(BaseModel):
    amf_ngap: Endpoint
    upf_gtpu: Endpoint
    plmn: dict[str, str]
    tac: int
    slices: list[dict[str, Any]]
    dnn: str
    subscribers: list[dict[str, str]]


def strip_secrets(cfg: NetworkConfig) -> dict[str, Any]:
    """Serializa la config sin k/opc (solo IMSIs) y sin claves ``sd`` nulas."""

    data = cfg.model_dump(exclude_none=True)
    data["subscribers"] = [{"imsi": s.imsi} for s in cfg.subscribers]
    return data
