"""Decorator que adiciona cache a qualquer JobSource."""

from datetime import datetime, timedelta

from busca_vagas.application.ports.sources import JobSource
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.domain.models import Posting, posting_from_dict, posting_to_dict

NAMESPACE = "sources"


class CachedSource:
    """Usa as vagas salvas no store; consulta a fonte real se não houver cache ou se refresh=True.
    Com `max_age`, o refresh só vale para um cache mais velho que isso."""

    def __init__(
        self,
        inner: JobSource,
        store: KeyValueStore,
        refresh: bool = False,
        max_age: timedelta | None = None,
    ):
        self._inner = inner
        self._store = store
        self._refresh = refresh
        self._max_age = max_age

    @property
    def name(self) -> str:
        return self._inner.name

    def fetch(self) -> list[Posting]:
        cached = self._store.get(NAMESPACE, self.name)
        if cached is not None and (not self._refresh or self._is_fresh(cached)):
            return [posting_from_dict(p) for p in cached["postings"]]
        postings = self._inner.fetch()
        self._store.set(
            NAMESPACE,
            self.name,
            {"fetched_at": datetime.now().isoformat(), "postings": [posting_to_dict(p) for p in postings]},
        )
        return postings

    def _is_fresh(self, cached: dict) -> bool:
        if self._max_age is None:
            return False
        return datetime.now() - datetime.fromisoformat(cached["fetched_at"]) < self._max_age


def cached_postings(store: KeyValueStore) -> dict[str, Posting]:
    """Todas as vagas guardadas no cache das fontes, por Posting.key."""
    found: dict[str, Posting] = {}
    for entry in store.items(NAMESPACE).values():
        for data in entry.get("postings", []):
            posting = posting_from_dict(data)
            found.setdefault(posting.key, posting)
    return found
