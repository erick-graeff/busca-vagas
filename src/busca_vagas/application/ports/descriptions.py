from typing import Protocol

from busca_vagas.domain.models import Posting


class DescriptionFinder(Protocol):
    """Completa vagas que chegaram sem descrição (ex.: alertas por e-mail)."""

    def find(self, posting: Posting) -> Posting | None:
        """A mesma vaga numa fonte que traz a descrição, ou None se não achar. Levanta
        SourceError se não deu para procurar (vale tentar de novo depois)."""
        ...
