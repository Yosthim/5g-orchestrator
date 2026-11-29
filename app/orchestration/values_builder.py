"""Construcción de los values del chart según el contrato de plantilla v1.1.

Los values de v1.1 son idénticos a los de v1.0 (docs/template-contract.md §8).
"""

from typing import Any

from app.db.models import Flavor, Template
from app.schemas.testbed import NetworkConfig

# Versión mayor del contrato que implementa este módulo. El registro de plantillas
# rechaza charts cuya ``annotations.contract`` declare otra versión mayor.
CONTRACT_MAJOR = 1


def build_values(
    template: Template,
    flavor: Flavor,
    cfg: NetworkConfig,
    external_ip: str,
    ngap_nodeport: int,
    exposure_mode: str,
) -> dict[str, Any]:
    """Función pura: produce el dict EXACTO del contrato (docs/template-contract.md).

    ``exposure`` va bajo ``global`` y ``subscribers`` en la raíz. El schema del
    chart tiene ``additionalProperties: false``: no se emiten claves fuera del
    contrato ni ``sd: None``. ``template`` y ``flavor`` no aportan values en v1.0
    (el flavor se aplica como quota en F4).
    """

    exposure: dict[str, Any] = {"mode": exposure_mode, "address": external_ip}
    if exposure_mode == "hostport":
        exposure["ngapNodePort"] = ngap_nodeport
    return {
        "global": {
            "plmn": {"mcc": cfg.mcc, "mnc": cfg.mnc},
            "tac": cfg.tac,
            "slices": [s.model_dump(exclude_none=True) for s in cfg.slices],
            "dnn": cfg.dnn,
            "ueSubnet": cfg.ue_subnet,
            "exposure": exposure,
        },
        "subscribers": [
            {"imsi": s.imsi, "k": s.k, "opc": s.opc} for s in cfg.subscribers
        ],
    }
