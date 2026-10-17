"""Máquina de estados del testbed (doc maestro 6.2) con guard optimista."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db.models import Testbed


class State(StrEnum):
    PENDING = "PENDING"
    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    ERROR = "ERROR"
    DELETING = "DELETING"
    TERMINATED = "TERMINATED"


VALID: dict[State, set[State]] = {
    State.PENDING: {State.CREATING},
    State.CREATING: {State.ACTIVE, State.ERROR},
    State.ACTIVE: {State.DELETING},
    State.ERROR: {State.DELETING},
    State.DELETING: {State.TERMINATED, State.ERROR},
    State.TERMINATED: set(),
}


class InvalidTransition(Exception):
    """La transición pedida no existe en la tabla ``VALID``."""

    def __init__(self, origen: State, destino: State) -> None:
        super().__init__(f"Transición inválida: {origen} → {destino}")
        self.origen = origen
        self.destino = destino


def transition(
    db: Session,
    testbed_id: str,
    expected: State,
    to: State,
    reason: str | None = None,
) -> bool:
    """Cambia el estado con ``UPDATE … WHERE state=:expected``.

    Lanza :class:`InvalidTransition` si el par no está en ``VALID``. Devuelve
    ``False`` (sin cambios) si el estado real ya no es ``expected``.
    """

    expected, to = State(expected), State(to)
    if to not in VALID[expected]:
        raise InvalidTransition(expected, to)
    values: dict[str, object] = {
        "state": to.value,
        "state_reason": reason,
        "updated_at": datetime.utcnow(),
    }
    if to is State.TERMINATED:
        values["deleted_at"] = datetime.utcnow()
    result = db.execute(
        update(Testbed)
        .where(Testbed.id == testbed_id, Testbed.state == expected.value)
        .values(**values)
    )
    db.commit()
    return result.rowcount == 1
