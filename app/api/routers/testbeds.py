"""Router de testbeds. Sin lógica de negocio: delega en los servicios."""

from fastapi import APIRouter, BackgroundTasks, Depends, Query

from app.api.deps import get_current_user, get_orchestration, get_testbed_service
from app.core.config import Settings, get_settings
from app.db.models import User
from app.orchestration.service import OrchestrationService
from app.schemas.testbed import (
    CapacityError,
    ConnectionInfo,
    ErrorBody,
    TestbedAccepted,
    TestbedCreate,
    TestbedDetail,
    TestbedSummary,
)
from app.services.testbeds import TestbedService

router = APIRouter(prefix="/testbeds", tags=["testbeds"])


@router.post(
    "",
    status_code=202,
    responses={
        409: {
            "model": CapacityError,
            "description": "NAME_ALREADY_EXISTS | USER_QUOTA_EXCEEDED | "
            "INSUFFICIENT_CLUSTER_CAPACITY (con capacity) | IP_POOL_EXHAUSTED | "
            "IP_POOL_CONFLICT",
        },
        503: {"model": ErrorBody, "description": "CLUSTER_UNAVAILABLE"},
    },
)
def create_testbed(
    payload: TestbedCreate,
    background: BackgroundTasks,
    user: User = Depends(get_current_user),
    svc: TestbedService = Depends(get_testbed_service),
    orch: OrchestrationService = Depends(get_orchestration),
) -> TestbedAccepted:
    c = svc.create(user, payload)
    background.add_task(orch.deploy_testbed, c.testbed.id, c.subscribers)
    tb = c.testbed
    return TestbedAccepted(
        id=tb.id,
        name=tb.name,
        state="PENDING",
        namespace=tb.namespace,
        template_id=tb.template_id,
        flavor_id=tb.flavor_id,
        created_at=tb.created_at.isoformat(),
        subscribers=c.generated,
        links={
            "self": f"/testbeds/{tb.id}",
            "connection_info": f"/testbeds/{tb.id}/connection-info",
        },
    )


@router.get("")
def list_testbeds(
    all: bool = Query(False, description="Solo admin: lista los testbeds de todos los usuarios"),
    user: User = Depends(get_current_user),
    svc: TestbedService = Depends(get_testbed_service),
) -> list[TestbedSummary]:
    return [svc.summary(tb) for tb in svc.list_for(user, all=all)]


@router.get("/{testbed_id}")
def get_testbed(
    testbed_id: str,
    user: User = Depends(get_current_user),
    svc: TestbedService = Depends(get_testbed_service),
) -> TestbedDetail:
    return svc.detail(svc.get_owned(user, testbed_id))


@router.delete("/{testbed_id}", status_code=202)
def delete_testbed(
    testbed_id: str,
    background: BackgroundTasks,
    user: User = Depends(get_current_user),
    svc: TestbedService = Depends(get_testbed_service),
    orch: OrchestrationService = Depends(get_orchestration),
) -> dict[str, str]:
    tb = svc.get_owned(user, testbed_id)
    svc.request_delete(tb)
    background.add_task(orch.delete_testbed, tb.id)
    return {"id": tb.id, "state": "DELETING"}


@router.get("/{testbed_id}/connection-info")
def get_connection_info(
    testbed_id: str,
    user: User = Depends(get_current_user),
    svc: TestbedService = Depends(get_testbed_service),
    settings: Settings = Depends(get_settings),
) -> ConnectionInfo:
    return svc.connection_info(svc.get_owned(user, testbed_id), settings)
