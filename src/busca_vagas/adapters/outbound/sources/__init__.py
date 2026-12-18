"""Registro das fontes de vagas disponíveis, por `type` da configuração.

Para adicionar uma fonte: crie um módulo com uma classe que implemente
`busca_vagas.application.ports.JobSource` e um `from_options(dict)`, e registre aqui.
"""

from collections.abc import Callable, Mapping
from typing import Any

from busca_vagas.adapters.outbound.sources.ashby import AshbySource
from busca_vagas.adapters.outbound.sources.greenhouse import GreenhouseSource
from busca_vagas.adapters.outbound.sources.gupy import GupySource
from busca_vagas.adapters.outbound.sources.inhire import InhireSource
from busca_vagas.adapters.outbound.sources.lever import LeverSource
from busca_vagas.adapters.outbound.sources.linkedin_email import LinkedInEmailSource
from busca_vagas.adapters.outbound.sources.notion import NotionTriageSource
from busca_vagas.adapters.outbound.sources.smartrecruiters import SmartRecruitersSource
from busca_vagas.application.ports.sources import JobSource

SOURCE_TYPES: dict[str, Callable[[Mapping[str, Any]], JobSource]] = {
    LeverSource.type: LeverSource.from_options,
    GupySource.type: GupySource.from_options,
    GreenhouseSource.type: GreenhouseSource.from_options,
    AshbySource.type: AshbySource.from_options,
    SmartRecruitersSource.type: SmartRecruitersSource.from_options,
    InhireSource.type: InhireSource.from_options,
    LinkedInEmailSource.type: LinkedInEmailSource.from_options,
    NotionTriageSource.type: NotionTriageSource.from_options,
}
