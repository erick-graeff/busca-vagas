"""Decorator que descarta vagas antes do cache.

Usado nas empresas encontradas pelo `discover`: são muitas, e guardar as vagas de todas as áreas
com descrição deixaria o cache enorme.
"""

from collections.abc import Callable

from busca_vagas.application.ports.sources import JobSource
from busca_vagas.domain.models import Posting


class FilteredSource:
    def __init__(self, inner: JobSource, keep: Callable[[Posting], bool]):
        self._inner = inner
        self._keep = keep

    @property
    def name(self) -> str:
        return self._inner.name

    def fetch(self) -> list[Posting]:
        return [p for p in self._inner.fetch() if self._keep(p)]
