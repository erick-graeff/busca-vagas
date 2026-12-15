from pathlib import Path
from typing import Protocol

from busca_vagas.domain.models import Posting


class ResumeRenderer(Protocol):
    """Transforma o Markdown do currículo num documento final (HTML, PDF...)."""

    def render(self, markdown: str, lang: str, out_stem: Path) -> list[Path]:
        """Grava os arquivos em `out_stem` + extensão e devolve os caminhos gravados."""
        ...


class PublishError(Exception):
    """Falha ao publicar o currículo (rede, credencial, vaga ausente no destino...)."""


class ResumePublisher(Protocol):
    """Destino do currículo adaptado de uma vaga (ex.: anexo na linha da vaga no Notion)."""

    def publish(self, posting: Posting, file: Path) -> str:
        """Publica `file` para a vaga e devolve onde ficou (link) ou ""."""
        ...
