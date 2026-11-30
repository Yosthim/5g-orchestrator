"""ValuesBuilder: función pura, dict exacto del contrato v1.1 (values = v1.0)."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from app.db.models import Flavor, Template
from app.orchestration.values_builder import build_values
from app.schemas.testbed import NetworkConfig, Slice, Subscriber

K1, OPC1 = "465B5CE8B199B49FAA5F0A2EE238A6BC", "E8ED289DEBA952E4283B54E88E6183CA"
K2, OPC2 = "00112233445566778899AABBCCDDEEFF", "FFEEDDCCBBAA99887766554433221100"
_TEMPLATE = Template(name="t", version="1", chart_path="x.tgz")
_FLAVOR = Flavor(id="small", cpu="2", memory="4Gi", max_pods=15)


def _cfg(slices: list[Slice] | None = None) -> NetworkConfig:
    return NetworkConfig(
        mcc="999",
        mnc="70",
        tac=1,
        slices=slices or [Slice(sst=1, sd="000001"), Slice(sst=1)],
        dnn="internet",
        ue_subnet="10.45.0.0/16",
        subscribers=[
            Subscriber(imsi="999700000000001", k=K1, opc=OPC1),
            Subscriber(imsi="999700000000002", k=K2, opc=OPC2),
        ],
    )


def test_values_builder_golden_hostport() -> None:
    values = build_values(_TEMPLATE, _FLAVOR, _cfg(), "10.0.2.15", 30412, "hostport")

    assert values == {
        "global": {
            "plmn": {"mcc": "999", "mnc": "70"},
            "tac": 1,
            "slices": [{"sst": 1, "sd": "000001"}, {"sst": 1}],
            "dnn": "internet",
            "ueSubnet": "10.45.0.0/16",
            "exposure": {"mode": "hostport", "address": "10.0.2.15", "ngapNodePort": 30412},
        },
        "subscribers": [
            {"imsi": "999700000000001", "k": K1, "opc": OPC1},
            {"imsi": "999700000000002", "k": K2, "opc": OPC2},
        ],
    }
    assert "exposure" not in values  # solo bajo global


def test_values_builder_slice_without_sd() -> None:
    values = build_values(_TEMPLATE, _FLAVOR, _cfg([Slice(sst=1)]), "10.0.2.15", 30412, "hostport")

    assert values["global"]["slices"] == [{"sst": 1}]


def test_values_builder_golden_dedicated_ip() -> None:
    values = build_values(_TEMPLATE, _FLAVOR, _cfg(), "192.168.1.60", 30412, "dedicated-ip")

    assert values == {
        "global": {
            "plmn": {"mcc": "999", "mnc": "70"},
            "tac": 1,
            "slices": [{"sst": 1, "sd": "000001"}, {"sst": 1}],
            "dnn": "internet",
            "ueSubnet": "10.45.0.0/16",
            "exposure": {"mode": "dedicated-ip", "address": "192.168.1.60"},
        },
        "subscribers": [
            {"imsi": "999700000000001", "k": K1, "opc": OPC1},
            {"imsi": "999700000000002", "k": K2, "opc": OPC2},
        ],
    }
    assert "ngapNodePort" not in values["global"]["exposure"]


def test_values_builder_ignores_allowed_ran_cidr() -> None:
    """``allowed_ran_cidr`` es del motor (NP-4), no del contrato de la plantilla."""

    cfg = _cfg().model_copy(update={"allowed_ran_cidr": "10.99.0.0/24"})

    values = build_values(_TEMPLATE, _FLAVOR, cfg, "192.168.1.60", 30412, "dedicated-ip")

    assert "10.99.0.0/24" not in str(values)


@pytest.mark.integration
def test_values_builder_validates_against_chart(tmp_path: Path) -> None:
    """Cierra el lazo motor↔contrato: ``helm template`` del tgz real con el dict generado."""

    helm = shutil.which("helm")
    chart = Path(__file__).resolve().parents[2] / "charts" / "open5gs-core-full-1.1.0.tgz"
    if helm is None or not chart.is_file():
        pytest.skip("requiere el binario helm y el tgz de F1a")
    values_file = tmp_path / "values.yaml"
    values_file.write_text(
        yaml.safe_dump(build_values(_TEMPLATE, _FLAVOR, _cfg(), "10.0.2.15", 30412, "hostport")),
        encoding="utf-8",
    )

    proc = subprocess.run(
        [helm, "template", "t", str(chart), "-f", str(values_file)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )

    assert proc.returncode == 0, proc.stderr
