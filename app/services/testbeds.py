"""Lógica de negocio de testbeds (sin K8s/Helm: solo DB y composición)."""

import ipaddress
import json
import secrets
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Flavor, Template, Testbed, TestbedEvent, User
from app.orchestration.endpoints import IPAllocator, IPPoolExhausted
from app.orchestration.fsm import InvalidTransition, State, transition
from app.orchestration.isolation import NGAP_PORT
from app.orchestration.k8s_client import ClusterUnavailable, K8sClient, NamespaceNotFound
from app.schemas.testbed import (
    ConnectionInfo,
    Endpoint,
    NetworkConfig,
    PodStatus,
    ServiceInfo,
    Subscriber,
    SubscriberCredentials,
    TestbedCreate,
    TestbedDetail,
    TestbedSummary,
    strip_secrets,
)
from app.services.admission import AdmissionService, InsufficientCapacity
from app.services.errors import ApiError

# Serializa la sección crítica del POST (doc maestro 6.1): límite por usuario → nombre →
# admisión → IP → INSERT. Único en el proceso (que a su vez es único: verificación de
# arranque). Los índices UNIQUE quedan como segunda línea de defensa.
CREATION_LOCK = threading.Lock()


@dataclass(frozen=True)
class CreatedTestbed:
    testbed: Testbed
    subscribers: list[Subscriber]  # completos (con claves) → argumento de la tarea
    generated: list[SubscriberCredentials]  # solo los generados → respuesta 202


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def health_from_pods(pods: list[PodStatus]) -> tuple[str, list[str]]:
    """``HEALTHY`` si todos los pods CNF están Ready; si no ``DEGRADED`` con los no listos.

    Los pods de Jobs hook (``kind=job``, Succeeded y nunca Ready) no cuentan. Un
    namespace sin pods CNF es ``DEGRADED``.
    """

    cnfs = [p for p in pods if p.kind == "cnf"]
    malos = sorted(p.name for p in cnfs if not p.ready)
    if cnfs and not malos:
        return "HEALTHY", []
    return "DEGRADED", malos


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
        admission: AdmissionService | None = None,
    ) -> None:
        self._db = db
        self._k8s = k8s
        self._settings = settings
        self._admission = admission or AdmissionService(db, k8s, settings)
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

        # Orden de rechazos (spec F5 §0 #3): 404 → 422 → USER_QUOTA_EXCEEDED →
        # NAME_ALREADY_EXISTS → INSUFFICIENT_CLUSTER_CAPACITY → IP_POOL_EXHAUSTED
        # (IP_POOL_CONFLICT en hostport). Desde el límite por usuario, dentro del lock.
        with CREATION_LOCK:
            self._verificar_limite_usuario(user)
            if db.scalar(
                select(Testbed.id).where(Testbed.user_id == user.id, Testbed.name == payload.name)
            ):
                raise ApiError(409, "NAME_ALREADY_EXISTS", "Ya tienes un testbed con ese nombre")
            self._admitir(flavor, user)
            external_ip = self._asignar_ip()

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
                db.flush()  # la fila del testbed antes que su evento (FK)
                # Evento inicial (from nulo → PENDING) en la misma transacción que el INSERT.
                db.add(TestbedEvent(testbed_id=testbed_id, from_state=None, to_state=tb.state))
                db.commit()
            except IntegrityError as exc:
                # Segunda línea de defensa: con el lock no debería ocurrir (spec F4 S-10).
                db.rollback()
                if "external_ip" in str(exc.orig).lower():
                    raise ApiError(409, "IP_POOL_CONFLICT", self._msg_conflicto_ip()) from exc
                raise ApiError(
                    409, "NAME_ALREADY_EXISTS", "Ya tienes un testbed con ese nombre"
                ) from exc
        db.refresh(tb)
        return CreatedTestbed(testbed=tb, subscribers=completos, generated=generated)

    def _verificar_limite_usuario(self, user: User) -> None:
        # Cuenta todo estado != TERMINATED (ERROR incluido): regla única de conteo (F5 §0 #2).
        activos = self._db.scalar(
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

    def _admitir(self, flavor: Flavor, user: User) -> None:
        """Control de admisión (doc maestro 7.4): 409 auditado, o 503 si no hay clúster."""

        flavor_id = flavor.id
        try:
            self._admission.check(flavor, user.id)
        except InsufficientCapacity as exc:
            raise ApiError(
                409,
                "INSUFFICIENT_CLUSTER_CAPACITY",
                f"El clúster no tiene capacidad para un testbed '{flavor_id}' en este "
                "momento. Reintenta más tarde o elimina un testbed propio.",
                extra={"capacity": {"requested": exc.requested, "available": exc.available}},
            ) from exc
        except ClusterUnavailable as exc:
            raise ApiError(
                503,
                "CLUSTER_UNAVAILABLE",
                "No se pudo consultar la capacidad del clúster; reintenta en unos minutos",
            ) from exc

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
        # no consume pool). En dedicated-ip el allocator ya excluye las ocupadas; con
        # CREATION_LOCK no hay carrera (el índice UNIQUE queda como segunda defensa).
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

    def compute_health(self, tb: Testbed) -> tuple[str | None, list[str]]:
        """Salud calculada en vivo (doc maestro 7.5); nunca se persiste.

        ``(None, [])`` si el testbed no está ACTIVE; ``("UNKNOWN", [])`` si el namespace
        no existe o el clúster no responde.
        """

        health, unhealthy, _, _ = self._observar(tb)
        return health, unhealthy

    def _observar(
        self, tb: Testbed
    ) -> tuple[str | None, list[str], list[PodStatus], list[ServiceInfo]]:
        """Una sola lectura del clúster para la salud y el mapa interno del GET."""

        if tb.state != State.ACTIVE.value:
            return None, [], [], []
        try:
            pods = self._k8s.get_pods_status(tb.namespace)
            services = self._k8s.get_services(tb.namespace)
        except (NamespaceNotFound, ClusterUnavailable):
            return "UNKNOWN", [], [], []
        health, unhealthy = health_from_pods(pods)
        return health, unhealthy, pods, services

    def detail(self, tb: Testbed) -> TestbedDetail:
        health, unhealthy, pods, services = self._observar(tb)
        return TestbedDetail(
            **self.summary(tb).model_dump(),
            state_reason=tb.state_reason,
            namespace=tb.namespace,
            template_id=tb.template_id,
            network_config=json.loads(tb.network_config),
            updated_at=_iso(tb.updated_at),
            external_ip=tb.external_ip,
            health=health,
            unhealthy_pods=unhealthy,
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
