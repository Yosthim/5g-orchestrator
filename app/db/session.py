"""Motor de base de datos y fábrica de sesiones.

SQLite con WAL habilitado (un solo proceso escritor, ver sección 5 del doc
maestro). La URL sale de :class:`Settings`, de modo que migrar a PostgreSQL no
requiere cambios de código.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_settings = get_settings()

_connect_args: dict[str, object] = {}
if _settings.DATABASE_URL.startswith("sqlite"):
    _connect_args["check_same_thread"] = False

engine: Engine = create_engine(
    _settings.DATABASE_URL,
    connect_args=_connect_args,
    future=True,
)

SessionLocal: sessionmaker[Session] = sessionmaker(
    bind=engine, autoflush=False, autocommit=False, future=True
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragmas(dbapi_connection: object, connection_record: object) -> None:
    """Habilita WAL y FKs en cada conexión SQLite (no-op en otros dialectos)."""

    if engine.dialect.name != "sqlite":
        return
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


@contextmanager
def get_session() -> Iterator[Session]:
    """Context manager de sesión para tareas fuera del ciclo request/response."""

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
