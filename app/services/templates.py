"""Registro, listado y desactivación de plantillas (Helm charts pre-armados).

El registro valida el chart con ``helm lint`` Y ``helm template`` sobre los values de
ejemplo del contrato en los dos modos de exposición (``hostport`` y ``dedicated-ip``):
``helm lint`` degrada los ``fail()`` del chart a ``[INFO]`` y no detecta un values que
viola el contrato; ``helm template`` sí. Después comprueba la versión mayor del contrato
(``annotations.contract`` de ``Chart.yaml``). Cualquier fallo deja el sistema como estaba:
sin fila y sin archivo en ``CHARTS_DIR`` (el temporal se borra siempre).
"""

import re
import tempfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Template, User
from app.orchestration.helm_client import HelmClient, HelmError
from app.orchestration.values_builder import CONTRACT_MAJOR
from app.schemas.template import TemplateOut
from app.services.errors import ApiError

# Values de ejemplo (en CHARTS_DIR) con los que debe renderizar toda plantilla.
EXAMPLE_VALUES: tuple[str, ...] = ("valores-prueba.yaml", "valores-dedicated.yaml")

# La versión forma parte del nombre del archivo en CHARTS_DIR: solo caracteres de semver.
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,63}$")
_DETALLE_MAX = 500


def _recortar(texto: str) -> str:
    return texto[:_DETALLE_MAX]


class TemplateService:
    def __init__(self, db: Session, helm: HelmClient, settings: Settings) -> None:
        self._db = db
        self._helm = helm
        self._settings = settings

    # ------------------------------------------------------------------ registro

    def register(
        self,
        admin: User,
        name: str,
        description: str | None,
        cnf_list: str | None,
        chart_bytes: bytes,
    ) -> Template:
        limite = self._settings.MAX_CHART_BYTES
        if len(chart_bytes) > limite:
            raise ApiError(
                413,
                "CHART_TOO_LARGE",
                f"El chart supera el tamaño máximo permitido ({limite} bytes)",
            )

        charts_dir = Path(self._settings.CHARTS_DIR)
        values_files = [charts_dir / v for v in EXAMPLE_VALUES]
        faltan = [str(v) for v in values_files if not v.is_file()]
        if faltan:
            raise ApiError(
                500,
                "EXAMPLE_VALUES_MISSING",
                f"Faltan los values de ejemplo del contrato: {', '.join(faltan)}",
            )

        # Archivo temporal CERRADO antes de invocar a helm (portabilidad Windows).
        tmp = tempfile.NamedTemporaryFile(suffix=".tgz", delete=False)
        try:
            with tmp:
                tmp.write(chart_bytes)
            self._validar_render(tmp.name, values_files)
            version = self._validar_metadatos(tmp.name)
            return self._guardar(admin, name, version, description, cnf_list, chart_bytes)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def _validar_render(self, chart: str, values_files: list[Path]) -> None:
        for values in values_files:
            for paso, fn in (("lint", self._helm.lint), ("template", self._helm.template)):
                try:
                    fn(chart, str(values))
                except HelmError as exc:
                    raise ApiError(
                        400,
                        "CHART_LINT_FAILED",
                        _recortar(
                            f"El chart no supera helm {paso} con {values.name}: "
                            f"{exc.stderr or exc}"
                        ),
                    ) from exc

    def _validar_metadatos(self, chart: str) -> str:
        try:
            meta = self._helm.show_chart(chart)
        except HelmError as exc:
            raise ApiError(
                400,
                "CHART_LINT_FAILED",
                _recortar(f"No se pudieron leer los metadatos del chart: {exc.stderr or exc}"),
            ) from exc

        version = meta.get("version")
        if not version or not _VERSION_RE.match(version):
            raise ApiError(
                400, "CHART_LINT_FAILED", "El chart no declara una versión válida en Chart.yaml"
            )

        contract = meta.get("contract")
        if contract is None:
            raise ApiError(
                400,
                "CONTRACT_VERSION_UNSUPPORTED",
                "El chart no declara la versión del contrato (annotations.contract en Chart.yaml)",
            )
        mayor = contract.strip().split(".")[0]
        if not mayor.isdigit() or int(mayor) != CONTRACT_MAJOR:
            raise ApiError(
                400,
                "CONTRACT_VERSION_UNSUPPORTED",
                f"La versión de contrato {contract!r} no es compatible con el motor "
                f"(versión mayor soportada: {CONTRACT_MAJOR})",
            )
        return version

    def _guardar(
        self,
        admin: User,
        name: str,
        version: str,
        description: str | None,
        cnf_list: str | None,
        chart_bytes: bytes,
    ) -> Template:
        db = self._db
        if db.scalar(select(Template.id).where(Template.name == name, Template.version == version)):
            raise self._duplicada(name, version)

        dest = Path(self._settings.CHARTS_DIR) / f"{name}-{version}.tgz"
        escrito = False
        try:
            try:
                f = dest.open("xb")  # creación exclusiva: nunca sobrescribe
            except FileExistsError:
                # Sin fila pero con archivo: se reutiliza solo si es idéntico (p. ej. el seed
                # registra el chart que ya vive en CHARTS_DIR).
                if dest.read_bytes() != chart_bytes:
                    raise self._duplicada(name, version) from None
            else:
                escrito = True
                with f:
                    f.write(chart_bytes)

            tpl = Template(
                name=name,
                version=version,
                chart_path=str(dest),
                description=description,
                cnf_list=cnf_list,
                is_active=True,
                created_by=admin.id,
            )
            db.add(tpl)
            try:
                db.commit()
            except IntegrityError as exc:
                db.rollback()
                raise self._duplicada(name, version) from exc
        except BaseException:
            if escrito:
                dest.unlink(missing_ok=True)
            raise
        db.refresh(tpl)
        return tpl

    @staticmethod
    def _duplicada(name: str, version: str) -> ApiError:
        return ApiError(
            409,
            "TEMPLATE_VERSION_EXISTS",
            f"Ya existe una plantilla {name} con la versión {version}",
        )

    # ------------------------------------------------------- listado y desactivación

    def list_active(self) -> list[Template]:
        stmt = (
            select(Template)
            .where(Template.is_active.is_(True))
            .order_by(Template.name, Template.version)
        )
        return list(self._db.scalars(stmt))

    def deactivate(self, template_id: int) -> None:
        """Soft delete (``is_active=False``), idempotente. No borra el tgz."""

        tpl = self._db.get(Template, template_id)
        if tpl is None:
            raise ApiError(404, "TEMPLATE_NOT_FOUND", "La plantilla no existe")
        tpl.is_active = False
        self._db.commit()

    @staticmethod
    def out(tpl: Template) -> TemplateOut:
        return TemplateOut(
            id=tpl.id,
            name=tpl.name,
            version=tpl.version,
            description=tpl.description,
            cnf_list=tpl.cnf_list,
            is_active=tpl.is_active,
            created_at=tpl.created_at.isoformat(),
        )
