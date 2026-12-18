from collections.abc import Mapping, Sequence
from typing import Protocol

from busca_vagas.domain.models import Posting


class SourceError(Exception):
    """Falha ao buscar vagas numa fonte (rede, formato inesperado...).

    `postings`: o que deu para aproveitar apesar da falha.
    `problems`: assunto -> mensagem, quando há falhas de tipos diferentes a avisar em separado. O
    assunto '' é a própria fonte. Sem ele, vale só a mensagem."""

    def __init__(
        self, message: str, postings: Sequence[Posting] = (), problems: Mapping[str, str] | None = None
    ):
        super().__init__(message)
        self.postings = list(postings)
        self.problems = dict(problems or {"": message})


class JobSource(Protocol):
    """Fonte de vagas (Lever, Greenhouse, busca na web...).

    Só busca e normaliza para `Posting`. Cache, filtro e persistência não são
    responsabilidade da fonte.
    """

    @property
    def name(self) -> str:
        """Identificador único e estável da fonte configurada, ex: 'lever:ciandt'."""
        ...

    def fetch(self) -> list[Posting]:
        """Retorna as vagas abertas. Levanta SourceError em caso de falha."""
        ...


class TriageSource(JobSource, Protocol):
    """Fonte em que a pessoa deixa vagas para o busca-vagas avaliar (ex.: linhas "Aguardando
    triagem" no Notion). As aprovadas voltam para ela pelo notificador; as reprovadas, por aqui."""

    def reject(self, reasons: Mapping[str, str]) -> None:
        """Posting.key -> por que o filtro reprovou. Levanta SourceError em caso de falha."""
        ...
