"""Schemas Pydantic de plantillas y flavors (contrato OpenAPI de la spec de Fase 3, §2)."""

from pydantic import BaseModel


class TemplateOut(BaseModel):
    id: int
    name: str
    version: str
    description: str | None
    cnf_list: str | None
    is_active: bool
    created_at: str


class FlavorOut(BaseModel):
    id: str
    cpu: str
    memory: str
    max_pods: int
