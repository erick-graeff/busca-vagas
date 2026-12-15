"""Fonte Gupy (portal.gupy.io): busca por termo em todas as empresas que usam a Gupy.

Usa o endpoint JSON que a própria busca do portal consulta
(`portal.gupy.io/api/job-search/jobs`). Não é documentado, mas é público, sem autenticação,
e o robots.txt do portal libera tudo. Traz a descrição completa e pagina por offset/limit
(no máximo 100 por página), em ordem de publicação, da mais nova para a mais antiga.

`jobName` busca no título, então cada termo é uma busca separada e o resultado é
deduplicado. Para não sobrecarregar a Gupy, cada termo lê no máximo `max_pages` páginas e há
uma pausa entre as requisições; com `since_days`, a busca para assim que as vagas ficam mais
antigas que a janela. Se a Gupy mudar o formato, a fonte falha com SourceError.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from busca_vagas.adapters.outbound.sources._common import (
    Throttle,
    clean_text,
    get_json,
    normalize_workplace,
    parse_date,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

API_URL = "https://portal.gupy.io/api/job-search/jobs"
PER_PAGE = 100  # máximo aceito pela API
DEFAULT_MAX_PAGES = 3
MAX_PAGES_CAP = 20
REQUEST_DELAY = 0.5  # segundos entre requisições
WORKPLACE_TYPES = {"remote", "hybrid", "on-site"}
_CONFIDENTIAL = re.compile(r"^(empresa\s+)?confidencial$", re.I)


class GupySource:
    type = "gupy"

    def __init__(
        self,
        terms: Sequence[str],
        workplace_types: Sequence[str] = (),
        state: str = "",
        max_pages: int = DEFAULT_MAX_PAGES,
        since_days: int | None = None,
        timeout: float = 30,
        delay: float = REQUEST_DELAY,
    ):
        self.terms = list(terms)
        self.workplace_types = list(workplace_types)
        self.state = state
        self.max_pages = max_pages
        self.since_days = since_days
        self.timeout = timeout
        self.delay = delay

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "GupySource":
        terms = options.get("terms")
        if not terms or not isinstance(terms, list):
            raise ValueError("fonte 'gupy' exige 'terms': lista de termos de busca, ex.: [\"python\"]")
        workplace = options.get("workplace_types", [])
        if unknown := set(workplace) - WORKPLACE_TYPES:
            raise ValueError(
                f"fonte 'gupy': workplace_types inválidos {sorted(unknown)} (use {sorted(WORKPLACE_TYPES)})"
            )
        max_pages = options.get("max_pages", DEFAULT_MAX_PAGES)
        if not isinstance(max_pages, int) or not 1 <= max_pages <= MAX_PAGES_CAP:
            raise ValueError(f"fonte 'gupy': max_pages deve ser um inteiro de 1 a {MAX_PAGES_CAP}")
        since_days = options.get("since_days")
        if since_days is not None and (not isinstance(since_days, int) or since_days < 1):
            raise ValueError("fonte 'gupy': since_days deve ser um inteiro ≥ 1")
        return cls(
            terms=terms,
            workplace_types=workplace,
            state=options.get("state", ""),
            max_pages=max_pages,
            since_days=since_days,
            timeout=options.get("timeout", 30),
        )

    @property
    def name(self) -> str:
        return f"{self.type}:{','.join(self.terms)}"

    def fetch(self) -> list[Posting]:
        cutoff = datetime.now(UTC) - timedelta(days=self.since_days) if self.since_days else None
        found: dict[str, Posting] = {}
        throttle = Throttle(self.delay)
        for term in self.terms:
            for page in range(self.max_pages):
                throttle.wait()
                rows = self._search(term, page)
                postings = [p for p in (self.parse(r) for r in rows) if p is not None]
                for posting in postings:
                    if cutoff and posting.published_at and posting.published_at < cutoff:
                        continue
                    found.setdefault(posting.key, posting)  # vários termos trazem a mesma vaga
                if len(rows) < PER_PAGE:
                    break  # página incompleta: acabou (a API não informa o total)
                if cutoff and _all_older(postings, cutoff):
                    break  # em ordem de publicação: as próximas páginas são mais antigas
        return list(found.values())

    def params(self, term: str, page: int) -> dict[str, str]:
        params = {"jobName": term, "offset": str(page * PER_PAGE), "limit": str(PER_PAGE)}
        if self.workplace_types:
            params["workplaceType"] = ",".join(self.workplace_types)
        if self.state:
            params["state"] = self.state
        return params

    def _search(self, term: str, page: int) -> list[Mapping[str, Any]]:
        data = get_json(
            API_URL,
            params=self.params(term, page),
            timeout=self.timeout,
            what=f"a Gupy (termo {term!r}, página {page})",
        )
        return self.extract_jobs(data, term)

    @staticmethod
    def extract_jobs(data: Any, term: str = "") -> list[Mapping[str, Any]]:
        rows = data.get("data") if isinstance(data, Mapping) else None
        if not isinstance(rows, list):
            raise SourceError(f"resposta inesperada da API da Gupy (termo {term!r}): a Gupy mudou a API?")
        return rows

    def parse(self, item: Mapping[str, Any]) -> Posting | None:
        """Converte uma vaga da API. Vagas confidenciais (sem empresa) são descartadas."""
        url = item.get("jobUrl") or ""
        company_name = (item.get("careerPageName") or "").strip()
        subdomain = _subdomain(url)
        if (
            not subdomain
            or item.get("isConfidentialCareerPage") is True
            or _CONFIDENTIAL.match(company_name)
            or "confidencia" in subdomain
            or str(item.get("careerPageLogo") or "").endswith("/confidencial_logo.png")
        ):
            return None
        location = ", ".join(x for x in (item.get("city"), item.get("state")) if x)
        return Posting(
            source=self.type,
            # subdomínio da empresa (ex.: agriness.gupy.io): estável, ao contrário do nome exibido
            company=subdomain,
            id=str(item.get("id") or ""),
            title=(item.get("name") or "").strip(),
            url=url,
            apply_url=url,
            location=location,
            workplace_type=normalize_workplace(item.get("workplaceType")),
            description=clean_text(item.get("description") or ""),
            published_at=parse_date(item.get("publishedDate")),
        )


def _all_older(postings: Sequence[Posting], cutoff: datetime) -> bool:
    dated = [p.published_at for p in postings if p.published_at]
    return bool(dated) and max(dated) < cutoff


def _subdomain(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host.endswith(".gupy.io"):
        return ""
    return host.removesuffix(".gupy.io")
