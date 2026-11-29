"""Router de plantillas. Sin lógica de negocio: delega en ``TemplateService``."""

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile

from app.api.deps import get_current_user, get_template_service, require_admin
from app.core.config import Settings, get_settings
from app.db.models import User
from app.schemas.template import TemplateOut
from app.services.templates import TemplateService

router = APIRouter(prefix="/templates", tags=["templates"])


@router.post("", status_code=201)
def register_template(
    chart: UploadFile = File(..., description="Chart empaquetado con helm package (.tgz)"),
    name: str = Form(..., pattern=r"^[a-z0-9-]{3,40}$"),
    description: str | None = Form(None),
    cnf_list: str | None = Form(None, description="CSV informativo"),
    admin: User = Depends(require_admin),
    svc: TemplateService = Depends(get_template_service),
    settings: Settings = Depends(get_settings),
) -> TemplateOut:
    # Lectura acotada: un byte más que el máximo basta para que el servicio detecte el exceso.
    data = chart.file.read(settings.MAX_CHART_BYTES + 1)
    tpl = svc.register(admin, name, description, cnf_list, data)
    return svc.out(tpl)


@router.get("")
def list_templates(
    _: User = Depends(get_current_user),
    svc: TemplateService = Depends(get_template_service),
) -> list[TemplateOut]:
    return [svc.out(t) for t in svc.list_active()]


@router.delete("/{template_id}", status_code=204)
def deactivate_template(
    template_id: int,
    _: User = Depends(require_admin),
    svc: TemplateService = Depends(get_template_service),
) -> Response:
    svc.deactivate(template_id)
    return Response(status_code=204)
