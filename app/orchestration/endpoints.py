"""Asignación de la IP externa de cada testbed (doc maestro §4.4).

En ``dedicated-ip`` cada testbed recibe la menor IP libre de ``EXTERNAL_IP_POOL``
(la que la plantilla pide a MetalLB por anotación); en ``hostport`` la IP es la
del nodo y no se consume pool.
"""

import ipaddress

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Testbed

_TERMINATED = "TERMINATED"


class IPPoolExhausted(Exception):
    """No queda ninguna IP libre en ``EXTERNAL_IP_POOL``."""


class IPAllocator:
    """Elige la IP externa de un testbed nuevo.

    Hasta el lock de creación de F5 se invoca dentro de la transacción del INSERT;
    el índice UNIQUE parcial sobre ``external_ip`` es la única defensa ante
    carreras (``IntegrityError`` → ``409 IP_POOL_CONFLICT``).
    """

    def __init__(self, pool: str, node_ip: str, mode: str) -> None:
        self._node_ip = node_ip
        self._mode = mode
        self._pool = self.parse_pool(pool) if mode == "dedicated-ip" else []

    @staticmethod
    def parse_pool(pool: str) -> list[str]:
        """Expande ``"a.b.c.d-a.b.c.e"`` (inclusivo, IPv4) a la lista ordenada de IPs.

        Lanza ``ValueError`` si el formato no es válido o el rango está vacío.
        """

        partes = pool.strip().split("-")
        if len(partes) != 2:
            raise ValueError(f"EXTERNAL_IP_POOL debe tener la forma 'inicio-fin': {pool!r}")
        try:
            inicio = ipaddress.IPv4Address(partes[0].strip())
            fin = ipaddress.IPv4Address(partes[1].strip())
        except ValueError as exc:
            raise ValueError(f"EXTERNAL_IP_POOL con IPv4 inválida: {exc}") from exc
        if int(inicio) > int(fin):
            raise ValueError(f"EXTERNAL_IP_POOL con inicio mayor que fin: {pool!r}")
        return [str(ipaddress.IPv4Address(i)) for i in range(int(inicio), int(fin) + 1)]

    def allocate(self, db: Session) -> str:
        """Devuelve la IP para el testbed nuevo; ``IPPoolExhausted`` si no queda ninguna."""

        if self._mode != "dedicated-ip":
            return self._node_ip
        ocupadas = set(
            db.scalars(
                select(Testbed.external_ip).where(
                    Testbed.state != _TERMINATED, Testbed.external_ip.is_not(None)
                )
            )
        )
        for ip in self._pool:
            if ip not in ocupadas:
                return ip
        raise IPPoolExhausted("no quedan IPs libres en EXTERNAL_IP_POOL")
