"""FSM: tabla de transiciones y guard optimista (C1, C6)."""

import pytest
from sqlalchemy.orm import Session

from app.db.models import Testbed
from app.orchestration.fsm import VALID, InvalidTransition, State, transition
from tests.conftest import Seeded


def _testbed(db: Session, seeded: Seeded, state: State) -> Testbed:
    tb = Testbed(
        id="tb-1",
        user_id=seeded.user.id,
        template_id=seeded.template.id,
        flavor_id=seeded.flavor.id,
        name="uno",
        namespace="tb-1-aaaa",
        state=state.value,
        network_config="{}",
    )
    db.add(tb)
    db.commit()
    return tb


_PARES = [(o, d) for o, ds in VALID.items() for d in ds]


def test_fsm_table_matches_design() -> None:
    assert _PARES and set(_PARES) == {
        (State.PENDING, State.CREATING),
        (State.CREATING, State.ACTIVE),
        (State.CREATING, State.ERROR),
        (State.ACTIVE, State.DELETING),
        (State.ERROR, State.DELETING),
        (State.DELETING, State.TERMINATED),
        (State.DELETING, State.ERROR),
    }


@pytest.mark.parametrize(("origen", "destino"), _PARES)
def test_fsm_all_valid_transitions(
    db_session: Session, seeded: Seeded, origen: State, destino: State
) -> None:
    _testbed(db_session, seeded, origen)

    assert transition(db_session, "tb-1", origen, destino, "motivo") is True

    tb = db_session.get(Testbed, "tb-1")
    db_session.refresh(tb)
    assert tb.state == destino.value
    assert tb.state_reason == "motivo"
    assert (tb.deleted_at is not None) == (destino is State.TERMINATED)


@pytest.mark.parametrize(
    ("origen", "destino"),
    [(o, d) for o in State for d in State if d not in VALID[o]],
)
def test_fsm_invalid_raises(
    db_session: Session, seeded: Seeded, origen: State, destino: State
) -> None:
    _testbed(db_session, seeded, origen)

    with pytest.raises(InvalidTransition):
        transition(db_session, "tb-1", origen, destino)

    assert db_session.get(Testbed, "tb-1").state == origen.value


def test_fsm_optimistic_guard(db_session: Session, seeded: Seeded) -> None:
    _testbed(db_session, seeded, State.ACTIVE)

    # La fila está ACTIVE pero el llamador cree que está en CREATING.
    assert transition(db_session, "tb-1", State.CREATING, State.ERROR) is False

    db_session.expire_all()
    assert db_session.get(Testbed, "tb-1").state == State.ACTIVE.value


def test_fsm_missing_row_returns_false(db_session: Session, seeded: Seeded) -> None:
    assert transition(db_session, "no-existe", State.PENDING, State.CREATING) is False
