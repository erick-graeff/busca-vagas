from typing import Protocol

from busca_vagas.domain.models import Posting


class DiscoveryError(Exception):
    """Falha ao baixar uma lista de empresas ou ao consultar uma empresa (pode ser passageira)."""


class CompanyDirectory(Protocol):
    """Lista pública de empresas (slugs) que usam uma plataforma de vagas."""

    def companies(self, platform: str) -> list[str]: ...


class CompanyProber(Protocol):
    """Consulta leve às vagas de uma empresa; a descrição pode vir vazia."""

    def probe(self, platform: str, company: str) -> list[Posting] | None:
        """As vagas abertas, ou None se a empresa não existe mais na plataforma."""
        ...
