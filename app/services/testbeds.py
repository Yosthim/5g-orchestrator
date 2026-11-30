"""Lógica de negocio de testbeds (sin K8s/Helm: solo DB y composición)."""

import ipaddress
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Flavor, Template, Testbed, User
from app.orchestration.endpoints import IPAllocator, IPPoolExhausted
from app.orchestration.fsm import InvalidTransition, State, transition
from app.orchestration.isolation import NGAP_PORT
from app.orchestration.k8s_client import K8sClient, NamespaceNotFound
from app.schemas.testbed import (
    ConnectionInfo,
    Endpoint,
    NetworkConfig,
    Subscriber,
    SubscriberCredentials,
    TestbedCreate,
    TestbedDetail,
    TestbedSummary,
    strip_secrets,
)
from app.services.errors import ApiError


@dataclass(frozen=True)
class CreatedTestbed:
    testbed: Testbed
    subscribers: list[Subscriber]  # completos (con claves) → argumento de la tarea
    generated: list[SubscriberCredentials]  # solo los generados → respuesta 202


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _es_admin(user: User) -> bool:
    # Rol de la fila en DB (cargada por get_current_user), nunca el claim del token.
    return user.role == "admin"


class TestbedService:
    __test__ = False

    def __init__(
        self,
        db: Session,
        k8s: K8sClient,
        settings: Settings,
        ip_allocator: IPAllocator | None = None,
    ) -> None:
        self._db = db
        self._k8s = k8s
        self._settings = settings
        self._ips = ip_allocator or IPAllocator(
            settings.EXTERNAL_IP_POOL, settings.NODE_IP, settings.EXPOSURE_MODE
        )

    def create(self, user: User, payload: TestbedCreate) -> CreatedTestbed:
        db = self._db
        template = db.get(Template, payload.template_id)
        if template is None or not template.is_active:
            raise ApiError(404, "TEMPLATE_NOT_FOUND", "La plantilla no existe o está inactiva")
        flavor = db.get(Flavor, payload.flavor_id)
        if flavor is None or not flavor.is_active:
            raise ApiError(404, "FLAVOR_NOT_FOUND", "El flavor no existe o está inactivo")

        cfg = payload.network_config
        self._validar_ue_subnet(cfg)
        self._validar_allowed_ran_cidr(cfg)

        # Cuota por usuario ANTES del conflicto de IP (spec F2 §5 #1): en hostport el índice
        # de external_ip ya limita a uno en todo el sistema y el código debe ser determinista.
        # Cuenta todo estado != TERMINATED (ERROR incluido).
        activos = db.scalar(
            select(func.count())
            .select_from(Testbed)
            .where(Testbed.user_id == user.id, Testbed.state != State.TERMINATED.value)
        )
        limite = self._settings.MAX_TESTBEDS_PER_USER
        if (activos or 0) >= limite:
            raise ApiError(
                409,
                "USER_QUOTA_EXCEEDED",
                f"Alcanzaste el límite de {limite} testbeds no terminados; "
                "elimina alguno antes de crear otro",
            )

        if db.scalar(
            select(Testbed.id).where(Testbed.user_id == user.id, Testbed.name == payload.name)
        ):
            raise ApiError(409, "NAME_ALREADY_EXISTS", "Ya tienes un testbed con ese nombre")

        external_ip = self._asignar_ip()

        # Claves: las que faltan las genera el motor (módulo secrets, nunca random).
        completos: list[Subscriber] = []
        generated: list[SubscriberCredentials] = []
        for sub in cfg.subscribers:
            if sub.k is None:
                k, opc = secrets.token_hex(16).upper(), secrets.token_hex(16).upper()
                completos.append(Subscriber(imsi=sub.imsi, k=k, opc=opc))
                generated.append(SubscriberCredentials(imsi=sub.imsi, k=k, opc=opc))
            else:
                completos.append(sub)

        testbed_id = str(uuid.uuid4())
        tb = Testbed(
            id=testbed_id,
            user_id=user.id,
            template_id=template.id,
            flavor_id=flavor.id,
            name=payload.name,
            namespace=f"tb-{user.id}-{testbed_id[:8]}",
            helm_release=self._settings.HELM_RELEASE,
            state=State.PENDING.value,
            network_config=json.dumps(strip_secrets(cfg)),
            external_ip=external_ip,
        )
        db.add(tb)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if "external_ip" in str(exc.orig).lower():
                raise ApiError(409, "IP_POOL_CONFLICT", self._msg_conflicto_ip()) from exc
            raise ApiError(
                409, "NAME_ALREADY_EXISTS", "Ya tienes un testbed con ese nombre"
            ) from exc
        db.refresh(tb)
        return CreatedTestbed(testbed=tb, subscribers=completos, generated=generated)

    def _dedicated_ip(self) -> bool:
        return self._settings.EXPOSURE_MODE == "dedicated-ip"

    def _msg_conflicto_ip(self) -> str:
        if self._dedicated_ip():
            return "La IP externa asignada ya está en uso por otro testbed; reintenta"
        return "Ya existe un testbed activo en este nodo (el modo hostport admite uno)"

    def _asignar_ip(self) -> str:
        """IP externa del testbed nuevo (IPAllocator); conflicto previsible → 409."""

        try:
            external_ip = self._ips.allocate(self._db)
        except IPPoolExhausted as exc:
            raise ApiError(
                409,
                "IP_POOL_EXHAUSTED",
                "No quedan IPs externas libres para un testbed nuevo; "
                "reintenta cuando se elimine alguno",
            ) from exc
        # En hostport la IP del nodo es única: si está ocupada, conflicto (el allocator
        # no consume pool). En dedicated-ip el allocator ya excluye las ocupadas y una
        # carrera residual la resuelve el índice UNIQUE en el INSERT (hasta el lock de F5).
        if not self._dedicated_ip() and self._db.scalar(
            select(Testbed.id).where(
                Testbed.external_ip == external_ip, Testbed.state != State.TERMINATED.value
            )
        ):
            raise ApiError(409, "IP_POOL_CONFLICT", self._msg_conflicto_ip())
        return external_ip

    def _validar_allowed_ran_cidr(self, cfg: NetworkConfig) -> None:
        if cfg.allowed_ran_cidr is None:
            return
        net = ipaddress.ip_network(cfg.allowed_ran_cidr, strict=True)
        for reservada in (self._settings.POD_CIDR, self._settings.SERVICE_CIDR):
            if net.overlaps(ipaddress.ip_network(reservada)):
                raise ApiError(
                    422,
                    "INVALID_NETWORK_CONFIG",
                    f"allowed_ran_cidr {cfg.allowed_ran_cidr} se solapa con la red "
                    f"reservada del clúster {reservada}",
                )

    def _validar_ue_subnet(self, cfg: NetworkConfig) -> None:
        net = ipaddress.ip_network(cfg.ue_subnet, strict=True)
        for reservada in (self._settings.POD_CIDR, self._settings.SERVICE_CIDR):
            if net.overlaps(ipaddress.ip_network(reservada)):
                raise ApiError(
                    422,
                    "INVALID_NETWORK_CONFIG",
                    f"ue_subnet {cfg.ue_subnet} se solapa con la red reservada "
                    f"del clúster {reservada}",
                )

    def list_for(self, user: User, all: bool = False) -> list[Testbed]:
        """Testbeds propios; con ``all=True`` todos, pero solo si el usuario es admin."""

        stmt = select(Testbed).order_by(Testbed.created_at.desc())
        if not (all and _es_admin(user)):
            stmt = stmt.where(Testbed.user_id == user.id)
        return list(self._db.scalars(stmt))

    def get_owned(self, user: User, testbed_id: str) -> Testbed:
        """404 si no existe; 403 ``NOT_OWNER`` si es ajeno y el usuario no es admin."""

        tb = self._db.get(Testbed, testbed_id)
        if tb is None:
            raise ApiError(404, "TESTBED_NOT_FOUND", "El testbed no existe")
        if tb.user_id != user.id and not _es_admin(user):
            raise ApiError(403, "NOT_OWNER", "No tienes permiso sobre este testbed")
        return tb

    def summary(self, tb: Testbed) -> TestbedSummary:
        return TestbedSummary(
            id=tb.id,
            name=tb.name,
            state=tb.state,
            flavor_id=tb.flavor_id,
            created_at=_iso(tb.created_at),
        )

    def detail(self, tb: Testbed) -> TestbedDetail:
        pods, services = [], []
        if tb.state == State.ACTIVE.value:
            try:
                pods = self._k8s.get_pods_status(tb.namespace)
                services = self._k8s.get_services(tb.namespace)
            except NamespaceNotFound:
                pods, services = [], []
        return TestbedDetail(
            **self.summary(tb).model_dump(),
            state_reason=tb.state_reason,
            namespace=tb.namespace,
            template_id=tb.template_id,
            network_config=json.loads(tb.network_config),
            updated_at=_iso(tb.updated_at),
            pods=pods,
            services=services,
        )

    def request_delete(self, tb: Testbed) -> None:
        try:
            ok = transition(self._db, tb.id, State(tb.state), State.DELETING)
        except InvalidTransition as exc:
            raise ApiError(
                409,
                "INVALID_STATE_TRANSITION",
                f"No se puede eliminar un testbed en estado {tb.state}",
            ) from exc
        if not ok:
            raise ApiError(
                409, "INVALID_STATE_TRANSITION", "El estado del testbed cambió; reintenta"
            )
        self._db.refresh(tb)

    def connection_info(self, tb: Testbed, settings: Settings) -> ConnectionInfo:
        if tb.state != State.ACTIVE.value:
            raise ApiError(
                409,
                "TESTBED_NOT_ACTIVE",
                "La información de conexión solo está disponible en estado ACTIVE",
            )
        cfg = json.loads(tb.network_config)
        host = tb.external_ip or settings.NODE_IP
        # dedicated-ip: NGAP en el puerto estándar por la IP dedicada; hostport: NodePort.
        dedicated = settings.EXPOSURE_MODE == "dedicated-ip"
        ngap_port = NGAP_PORT if dedicated else settings.NGAP_NODEPORT
        return ConnectionInfo(
            amf_ngap=Endpoint(host=host, port=ngap_port, protocol="SCTP"),
            upf_gtpu=Endpoint(host=host, port=2152, protocol="UDP"),
            plmn={"mcc": cfg["mcc"], "mnc": cfg["mnc"]},
            tac=cfg["tac"],
            slices=cfg["slices"],
            dnn=cfg["dnn"],
            subscribers=[{"imsi": s["imsi"]} for s in cfg["subscribers"]],
        )
