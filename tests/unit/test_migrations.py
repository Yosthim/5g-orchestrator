"""Tests de la migración inicial (criterio A0-3).

Se ejecuta ``alembic upgrade head`` DE VERDAD sobre una SQLite temporal y se
inspecciona el esquema resultante con ``sqlalchemy.inspect()`` — nunca con
``Base.metadata.create_all()``.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

_EXPECTED_TABLES = {
    "users", "templates", "flavors", "testbeds", "testbed_events", "admission_rejections",
}
_EXPECTED_COLUMNS = {
    "users": {"id", "email", "password_hash", "role", "created_at"},
    "templates": {
        "id", "name", "version", "chart_path", "description",
        "cnf_list", "is_active", "created_by", "created_at",
    },
    "flavors": {"id", "cpu", "memory", "max_pods", "is_active"},
    "testbeds": {
        "id", "user_id", "template_id", "flavor_id", "name", "namespace",
        "helm_release", "state", "state_reason", "network_config",
        "external_ip", "created_at", "updated_at", "deleted_at",
    },
    # F5 (migración 0002)
    "testbed_events": {"id", "testbed_id", "from_state", "to_state", "detail", "created_at"},
    "admission_rejections": {
        "id", "user_id", "flavor_id", "requested", "available", "created_at",
    },
}


@pytest.fixture
def migrated_engine(tmp_path: Path) -> Iterator[Engine]:
    """Aplica ``alembic upgrade head`` a una SQLite temporal y cede el engine."""

    db_path = tmp_path / "test.db"
    url = f"sqlite:///{db_path}"

    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    engine = create_engine(url, future=True)
    try:
        yield engine
    finally:
        engine.dispose()


def test_migration_creates_schema(migrated_engine: Engine) -> None:
    """A0-3: las 4 tablas, sus columnas y todos los UNIQUE / índice parcial."""

    inspector = inspect(migrated_engine)

    assert _EXPECTED_TABLES.issubset(set(inspector.get_table_names()))
    for table, cols in _EXPECTED_COLUMNS.items():
        assert {c["name"] for c in inspector.get_columns(table)} == cols

    # UNIQUE(email) en users
    users_uniques = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("users")
    }
    assert ("email",) in users_uniques

    # UNIQUE(name, version) en templates
    tpl_uniques = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("templates")
    }
    assert ("name", "version") in tpl_uniques

    # UNIQUE(namespace) y UNIQUE(user_id, name) en testbeds
    tb_uniques = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("testbeds")
    }
    assert ("namespace",) in tb_uniques
    assert ("user_id", "name") in tb_uniques

    # Índice UNIQUE sobre external_ip
    idx = {i["name"]: i for i in inspector.get_indexes("testbeds")}
    assert "ux_testbeds_external_ip_activo" in idx
    ext_ip_idx = idx["ux_testbeds_external_ip_activo"]
    assert ext_ip_idx["unique"]  # SQLite lo reporta como 1, no como True
    assert list(ext_ip_idx["column_names"]) == ["external_ip"]

    # El predicado parcial no siempre lo expone el inspector → SQL crudo
    with migrated_engine.connect() as conn:
        ddl = conn.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'index' AND name = 'ux_testbeds_external_ip_activo'"
            )
        ).scalar_one()
    assert "state != 'TERMINATED'" in ddl


def _insert_testbed(conn: object, tb_id: str, state: str, external_ip: str) -> None:
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO testbeds "
            "(id, user_id, template_id, flavor_id, name, namespace, helm_release, "
            " state, network_config, external_ip, created_at, updated_at) "
            "VALUES (:id, 1, 1, 'small', :name, :ns, 'core', :state, '{}', :ip, "
            " '2026-01-01', '2026-01-01')"
        ),
        {"id": tb_id, "name": f"n-{tb_id}", "ns": f"ns-{tb_id}", "state": state,
         "ip": external_ip},
    )


def test_partial_index_permite_ip_repetida_solo_en_terminated(
    migrated_engine: Engine,
) -> None:
    """A0-3: el índice parcial ignora TERMINATED pero bloquea IP repetida activa."""

    with migrated_engine.begin() as conn:
        _insert_testbed(conn, "a", "ACTIVE", "10.0.0.5")
        _insert_testbed(conn, "b", "TERMINATED", "10.0.0.5")  # permitido

    with pytest.raises(IntegrityError):  # noqa: PT012
        with migrated_engine.begin() as conn:
            _insert_testbed(conn, "c", "CREATING", "10.0.0.5")  # colisiona con 'a'


def test_migration_0002_events_index_and_nullable_from(migrated_engine: Engine) -> None:
    """F5: ``from_state`` nulo (evento de creación) e índice por ``testbed_id``."""

    inspector = inspect(migrated_engine)
    cols = {c["name"]: c for c in inspector.get_columns("testbed_events")}
    assert cols["from_state"]["nullable"] is True
    assert cols["to_state"]["nullable"] is False
    idx = {i["name"] for i in inspector.get_indexes("testbed_events")}
    assert "ix_testbed_events_testbed_id" in idx
