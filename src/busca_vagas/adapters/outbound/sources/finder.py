"""Procura a descrição de uma vaga na página da própria empresa: Gupy (busca pelo título) e as
listas públicas de empresas do Greenhouse, Lever e Ashby."""

import re
from datetime import datetime, timedelta

from busca_vagas.adapters.outbound.sources.ashby import AshbySource
from busca_vagas.adapters.outbound.sources.greenhouse import GreenhouseSource
from busca_vagas.adapters.outbound.sources.gupy import GupySource
from busca_vagas.adapters.outbound.sources.lever import LeverSource
from busca_vagas.application.ports.discovery import CompanyDirectory, DiscoveryError
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.domain.filtering import plain
from busca_vagas.domain.models import Posting

DIRECTORY_TABLE = "directory"
DIRECTORY_MAX_AGE = timedelta(days=7)
BOARDS = {"greenhouse": GreenhouseSource, "lever": LeverSource, "ashby": AshbySource}
_SUFFIX = re.compile(r"[\s,.]+(inc|llc|ltd|ltda|s\.?/?a|corp|brasil|brazil)\.?$", re.I)


class CompanyPageFinder:
    def __init__(self, directory: CompanyDirectory, store: KeyValueStore, timeout: float = 20):
        self._directory = directory
        self._store = store
        self._timeout = timeout
        self._boards: dict[str, list[Posting]] = {}  # um alerta costuma trazer várias da mesma empresa

    def find(self, posting: Posting) -> Posting | None:
        company = _company(posting.company)
        if not company or not plain(posting.title):
            return None
        error: Exception | None = None
        for platform in BOARDS:
            try:
                slug = self._slugs(platform).get(company)
                found = _same_title(self._board(platform, slug), posting.title) if slug else None
            except (SourceError, DiscoveryError) as e:
                error = e
                continue
            if found:
                return found
        try:
            rows = GupySource(terms=[posting.title], max_pages=1, timeout=self._timeout).fetch()
        except SourceError as e:
            error = e
        else:
            if found := _same_title([p for p in rows if _company(p.company) == company], posting.title):
                return found
        if error:
            raise SourceError(str(error)) from error
        return None

    def _board(self, platform: str, slug: str) -> list[Posting]:
        key = f"{platform}:{slug}"
        if key not in self._boards:
            self._boards[key] = BOARDS[platform](slug, self._timeout).fetch()
        return self._boards[key]

    def _slugs(self, platform: str) -> dict[str, str]:
        """Nome simplificado -> slug. A lista pública é guardada por uma semana."""
        entry = self._store.get(DIRECTORY_TABLE, platform)
        if entry and datetime.now() - datetime.fromisoformat(entry["fetched_at"]) < DIRECTORY_MAX_AGE:
            return entry["slugs"]
        slugs = {_company(s): s for s in self._directory.companies(platform)}
        self._store.set(DIRECTORY_TABLE, platform, {"fetched_at": datetime.now().isoformat(), "slugs": slugs})
        return slugs


def _company(name: str) -> str:
    return plain(_SUFFIX.sub("", name.strip()))


def _same_title(postings: list[Posting], title: str) -> Posting | None:
    """Só título igual (sem acento nem pontuação): pegar a vaga errada é pior que não achar."""
    return next((p for p in postings if p.description and plain(p.title) == plain(title)), None)
