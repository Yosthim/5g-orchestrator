"""Control de admisión por capacidad del clúster (doc maestro 7.4).

Regla (contabilidad por flavors declarados, no por uso real)::

    Σ (cpu, mem de flavors de testbeds con state ≠ TERMINATED, ERROR incluido)
      + (cpu, mem del flavor solicitado)
      ≤ allocatable en vivo − reserva del sistema

Sin cola de espera: si no cabe, el rechazo se audita en ``admission_rejections`` y
se lanza :class:`InsufficientCapacity` (→ ``409 INSUFFICIENT_CLUSTER_CAPACITY``).
"""

import json
from decimal import ROUND_FLOOR, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import AdmissionRejection, Flavor, Testbed
from app.orchestration.k8s_client import K8sClient, parse_k8s_quantity

_TERMINATED = "TERMINATED"
_KI, _MI, _GI = 2**10, 2**20, 2**30


class InsufficientCapacity(Exception):
    """El flavor solicitado no cabe en la capacidad libre del clúster."""

    def __init__(self, requested: dict[str, str], available: dict[str, str]) -> None:
        super().__init__(f"capacidad insuficiente: pedido {requested}, libre {available}")
        self.requested = requested
        self.available = available


def format_cpu(cores: Decimal) -> str:
    """Núcleos en notación K8s: ``2`` → ``"2"``, ``0.5`` → ``"500m"`` (redondeo hacia abajo)."""

    cores = max(cores, Decimal(0))
    if cores == cores.to_integral_value():
        return str(int(cores))
    milis = (cores * 1000).to_integral_value(rounding=ROUND_FLOOR)
    return f"{int(milis)}m"


def format_memory(num_bytes: int) -> str:
    """Bytes en notación K8s: ``Gi`` o ``Mi`` exactos, si no ``Mi`` redondeado hacia abajo."""

    num_bytes = max(int(num_bytes), 0)
    if num_bytes == 0:
        return "0"
    if num_bytes % _GI == 0:
        return f"{num_bytes // _GI}Gi"
    if num_bytes % _MI == 0 or num_bytes >= _MI:
        return f"{num_bytes // _MI}Mi"
    return f"{num_bytes // _KI}Ki"


class AdmissionService:
    """Decide si un testbed nuevo cabe en el clúster.

    PRECONDICIÓN: se invoca dentro de ``CREATION_LOCK`` (``app.services.testbeds``);
    así dos admisiones simultáneas no pueden exceder juntas la capacidad.
    """

    def __init__(self, db: Session, k8s: K8sClient, settings: Settings) -> None:
        self._db = db
        self._k8s = k8s
        self._settings = settings

    def check(self, flavor: Flavor, user_id: int) -> None:
        """No lanza si cabe; si no, audita y lanza :class:`InsufficientCapacity`.

        ``ClusterUnavailable`` (no se pudo leer el allocatable) se propaga sin fila de
        auditoría: no es un rechazo por capacidad.
        """

        alloc_cpu, alloc_mem = self._k8s.get_cluster_allocatable()
        reserva_cpu = Decimal(parse_k8s_quantity(self._settings.SYSTEM_RESERVE_CPU))
        reserva_mem = int(parse_k8s_quantity(self._settings.SYSTEM_RESERVE_MEM))

        usado_cpu, usado_mem = Decimal(0), 0
        filas = self._db.execute(
            select(Flavor.cpu, Flavor.memory)
            .join(Testbed, Testbed.flavor_id == Flavor.id)
            .where(Testbed.state != _TERMINATED)
        )
        for cpu, mem in filas:
            usado_cpu += Decimal(parse_k8s_quantity(cpu))
            usado_mem += int(parse_k8s_quantity(mem))

        libre_cpu = max(Decimal(alloc_cpu) - reserva_cpu - usado_cpu, Decimal(0))
        libre_mem = max(int(alloc_mem) - reserva_mem - usado_mem, 0)
        pedido_cpu = Decimal(parse_k8s_quantity(flavor.cpu))
        pedido_mem = int(parse_k8s_quantity(flavor.memory))

        if pedido_cpu <= libre_cpu and pedido_mem <= libre_mem:
            return

        requested = {"cpu": flavor.cpu, "memory": flavor.memory}
        available = {"cpu": format_cpu(libre_cpu), "memory": format_memory(libre_mem)}
        # La fila debe sobrevivir al rechazo: se confirma ANTES de lanzar (la sesión del
        # request no tiene escrituras pendientes en este punto del camino de creación).
        self._db.add(
            AdmissionRejection(
                user_id=user_id,
                flavor_id=flavor.id,
                requested=json.dumps(requested),
                available=json.dumps(available),
            )
        )
        self._db.commit()
        raise InsufficientCapacity(requested, available)
