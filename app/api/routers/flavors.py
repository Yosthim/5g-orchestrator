"""Router de flavors: listado de los flavors activos (datos de seed en DB)."""

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.db.models import Flavor, User
from app.schemas.template import FlavorOut

router = APIRouter(prefix="/flavors", tags=["flavors"])


@router.get("")
def list_flavors(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[FlavorOut]:
    flavors = db.scalars(select(Flavor).where(Flavor.is_active.is_(True)).order_by(Flavor.id))
    return [FlavorOut(id=f.id, cpu=f.cpu, memory=f.memory, max_pods=f.max_pods) for f in flavors]
