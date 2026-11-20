"""Fonte Gupy (portal.gupy.io): busca por termo em todas as empresas que usam a Gupy.

Não há API pública documentada. Lemos a página pública de resultados do portal, que já
traz as vagas em JSON (`__NEXT_DATA__`, do Next.js) com a descrição completa. Cada página
tem as 12 vagas mais recentes do termo, o que basta para um cron frequente: as novas
sempre aparecem primeiro. Se a Gupy mudar o formato, a fonte falha com SourceError.
"""

import html
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

import requests

from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

SEARCH_URL = "https://portal.gupy.io/job-search/{query}"
USER_AGENT = "Mozilla/5.0 (compatible; busca-vagas)"
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t\r\f\v]+")
WORKPLACE_TYPES = {"remote", "hybrid", "on-site"}


class GupySource:
    type = "gupy"

    def __init__(self, terms: Sequence[str], workplace_types: Sequence[str] = (), timeout: float = 30):
        self.terms = list(terms)
        self.workplace_types = list(workplace_types)
        self.timeout = timeout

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
        return cls(terms=terms, workplace_types=workplace, timeout=options.get("timeout", 30))

    @property
    def name(self) -> str:
        return f"{self.type}:{','.join(self.terms)}"

    def fetch(self) -> list[Posting]:
        found: dict[str, Posting] = {}
        for term in self.terms:
            for item in self._search(term):
                posting = self.parse(item)
                found.setdefault(posting.key, posting)  # o mesmo termo pode trazer a vaga de novo
        return list(found.values())

    def search_url(self, term: str) -> str:
        query = f"term={quote(term)}"
        query += "".join(f"&workplaceTypes[]={quote(w)}" for w in self.workplace_types)
        return SEARCH_URL.format(query=query)

    def _search(self, term: str) -> list[Mapping[str, Any]]:
        url = self.search_url(term)
        try:
            response = requests.get(url, timeout=self.timeout, headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
        except requests.RequestException as e:
            raise SourceError(f"falha ao consultar {url}: {e}") from e
        return self.extract_jobs(response.text, url)

    @staticmethod
    def extract_jobs(page: str, url: str = "") -> list[Mapping[str, Any]]:
        found = _NEXT_DATA.search(page)
        try:
            data = json.loads(found.group(1)) if found else None
            jobs = data["props"]["pageProps"]["initialJobList"]["data"]
        except (ValueError, KeyError, TypeError) as e:
            raise SourceError(f"formato inesperado da página da Gupy ({url}): a Gupy mudou o site?") from e
        if not isinstance(jobs, list):
            raise SourceError(f"formato inesperado da página da Gupy ({url})")
        return jobs

    def parse(self, item: Mapping[str, Any]) -> Posting:
        url = item.get("jobUrl") or ""
        location = ", ".join(x for x in (item.get("city"), item.get("state")) if x)
        return Posting(
            source=self.type,
            # subdomínio da empresa (ex.: agriness.gupy.io): estável, ao contrário do nome exibido
            company=_subdomain(url) or (item.get("careerPageName") or "").strip(),
            id=str(item.get("id") or ""),
            title=(item.get("name") or "").strip(),
            url=url,
            apply_url=url,
            location=location,
            workplace_type=item.get("workplaceType") or "",
            description=clean_text(item.get("description") or ""),
            published_at=_parse_date(item.get("publishedDate")),
        )


def clean_text(text: str) -> str:
    """Remove tags e entidades HTML (&nbsp;...) e normaliza espaços."""
    text = html.unescape(_TAG.sub(" ", text)).replace("\xa0", " ")
    return "\n".join(line for line in (_SPACES.sub(" ", s).strip() for s in text.splitlines()) if line)


def _subdomain(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return host.removesuffix(".gupy.io") if host.endswith(".gupy.io") else ""


def _parse_date(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
