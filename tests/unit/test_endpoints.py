"""IPAllocator: menor IP libre del pool, agotamiento y modo hostport."""

import json

import pytest
from sqlalchemy.orm import Session

from app.db.models import Testbed
from app.orchestration.endpoints import IPAllocator, IPPoolExhausted
from tests.conftest import Seeded

POOL = "192.168.1.60-192.168.1.62"
NODE_IP = "10.0.2.15"


def _fila(db: Session, seeded: Seeded, name: str, ip: str, state: str = "ACTIVE") -> None:
    db.add(Testbed(
        id=f"id-{name}", user_id=seeded.user.id, template_id=seeded.template.id,
        flavor_id="small", name=name, namespace=f"tb-1-{name}", state=state,
        network_config=json.dumps({}), external_ip=ip,
    ))
    db.commit()


def _dedicated() -> IPAllocator:
    return IPAllocator(POOL, NODE_IP, "dedicated-ip")


def test_parse_pool() -> None:
    assert IPAllocator.parse_pool(POOL) == ["192.168.1.60", "192.168.1.61", "192.168.1.62"]
    assert IPAllocator.parse_pool(" 10.0.0.255 - 10.0.1.0 ") == ["10.0.0.255", "10.0.1.0"]
    assert IPAllocator.parse_pool("10.0.0.5-10.0.0.5") == ["10.0.0.5"]


@pytest.mark.parametrize(
    "pool", ["", "192.168.1.60", "192.168.1.62-192.168.1.60", "a-b", "10.0.0.0/24", "1-2-3"]
)
def test_parse_pool_invalid(pool: str) -> None:
    with pytest.raises(ValueError):
        IPAllocator.parse_pool(pool)


def test_ipallocator_first_ip_of_pool(db_session: Session, seeded: Seeded) -> None:
    assert _dedicated().allocate(db_session) == "192.168.1.60"


def test_ipallocator_lowest_free(db_session: Session, seeded: Seeded) -> None:
    _fila(db_session, seeded, "a", "192.168.1.60")
    _fila(db_session, seeded, "c", "192.168.1.62")

    assert _dedicated().allocate(db_session) == "192.168.1.61"


def test_ipallocator_ignores_terminated(db_session: Session, seeded: Seeded) -> None:
    _fila(db_session, seeded, "a", "192.168.1.60", state="TERMINATED")
    _fila(db_session, seeded, "b", "192.168.1.61", state="ERROR")  # no terminal: retiene

    assert _dedicated().allocate(db_session) == "192.168.1.60"


def test_ipallocator_exhausted_409(db_session: Session, seeded: Seeded) -> None:
    for name, ip in [("a", ".60"), ("b", ".61"), ("c", ".62")]:
        _fila(db_session, seeded, name, f"192.168.1{ip}", state="PENDING")

    with pytest.raises(IPPoolExhausted):
        _dedicated().allocate(db_session)


def test_ipallocator_hostport_returns_node_ip(db_session: Session, seeded: Seeded) -> None:
    _fila(db_session, seeded, "a", "192.168.1.60")

    allocator = IPAllocator("", NODE_IP, "hostport")

    assert allocator.allocate(db_session) == NODE_IP
