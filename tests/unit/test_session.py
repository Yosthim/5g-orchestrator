"""Pragmas de SQLite que el motor activa en cada conexión (doc maestro §5)."""

from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError

from app.db import session as db_session_module


def test_sqlite_session_enables_fk_and_wal(tmp_path: Path) -> None:
    """Con el listener del motor, SQLite usa WAL y hace cumplir las FK (testbed_events)."""

    engine = create_engine(f"sqlite:///{tmp_path / 'pragmas.db'}", future=True)
    event.listen(engine, "connect", db_session_module._set_sqlite_pragmas)
    try:
        with engine.begin() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
            conn.execute(text("CREATE TABLE padre (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE hijo (p INTEGER REFERENCES padre(id))"))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("INSERT INTO hijo (p) VALUES (99)"))
    finally:
        engine.dispose()
