"""``docs/openapi.json`` no puede desalinearse de la API (spec-fase-7 §0 #5).

Regenerar tras un cambio de API:  ``uv run python -m tests.unit.test_openapi_export``
"""

import json
import os
from pathlib import Path
from typing import Any

# ``app`` instancia Settings al importarse. Fuera de pytest no corre tests/conftest.py;
# estos valores no influyen en el esquema OpenAPI.
os.environ.setdefault("JWT_SECRET", "secreto-de-pruebas-no-usar-en-produccion")
os.environ.setdefault("NODE_IP", "10.0.2.15")

from app.main import create_app  # noqa: E402

OPENAPI_PATH = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"
REGENERAR = "uv run python -m tests.unit.test_openapi_export"


def current_schema() -> dict[str, Any]:
    return create_app().openapi()


def export(path: Path = OPENAPI_PATH) -> None:
    texto = json.dumps(current_schema(), indent=2, ensure_ascii=False, sort_keys=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(texto + "\n", encoding="utf-8", newline="\n")


def test_openapi_json_matches_app() -> None:
    assert OPENAPI_PATH.is_file(), f"falta {OPENAPI_PATH}; genéralo con: {REGENERAR}"
    versionado = json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))

    # Se comparan objetos, no texto: indiferente a CRLF/LF del checkout.
    assert versionado == current_schema(), f"docs/openapi.json desactualizado; ejecuta: {REGENERAR}"


def test_openapi_export_roundtrip(tmp_path: Path) -> None:
    destino = tmp_path / "openapi.json"

    export(destino)

    assert json.loads(destino.read_text(encoding="utf-8")) == current_schema()


if __name__ == "__main__":
    export()
    print(f"escrito {OPENAPI_PATH}")
