"""Modelo de datos del motor (SQLAlchemy 2.0 declarativo).

Columnas y constraints EXACTAS de la sección 5 del documento maestro. En Fase 0
solo existen las cuatro tablas base: ``users``, ``templates``, ``flavors`` y
``testbeds``. Las tablas de auditoría (``testbed_events``,
``admission_rejections``) pertenecen a fases posteriores y no se declaran aquí.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Base declarativa común a todos los modelos ORM."""


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False, server_default="student")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow
    )


class Template(Base):
    __tablename__ = "templates"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_templates_name_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[str] = mapped_column(String, nullable=False)
    chart_path: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    cnf_list: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("1"))
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow
    )


class Flavor(Base):
    __tablename__ = "flavors"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    cpu: Mapped[str] = mapped_column(String, nullable=False)
    memory: Mapped[str] = mapped_column(String, nullable=False)
    max_pods: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("1"))


class Testbed(Base):
    __tablename__ = "testbeds"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_testbeds_user_name"),
        Index(
            "ux_testbeds_external_ip_activo",
            "external_ip",
            unique=True,
            sqlite_where=text("state != 'TERMINATED'"),
            postgresql_where=text("state != 'TERMINATED'"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    template_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("templates.id"), nullable=False
    )
    flavor_id: Mapped[str] = mapped_column(String, ForeignKey("flavors.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    namespace: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    helm_release: Mapped[str] = mapped_column(
        String, nullable=False, server_default="core"
    )
    state: Mapped[str] = mapped_column(String, nullable=False)
    state_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    network_config: Mapped[str] = mapped_column(Text, nullable=False)
    external_ip: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
