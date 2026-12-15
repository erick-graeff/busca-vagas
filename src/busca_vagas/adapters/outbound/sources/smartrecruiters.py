"""Fonte SmartRecruiters (api.smartrecruiters.com): API pública de vagas por empresa.

A listagem pagina de 100 em 100 e não traz a descrição: cada vaga exige uma segunda
requisição. Para empresas grandes (a Bosch tem milhares de vagas), use `country` e `query`,
que a própria API filtra, e `max_details` limita quantas descrições são buscadas por
execução; as vagas além do limite vêm sem descrição (o filtro ainda vê o título).
"""

from collections.abc import Mapping
from typing import Any

from busca_vagas.adapters.outbound.sources._common import (
    Throttle,
    clean_text,
    country_code,
    get_json,
    parse_date,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

API_URL = "https://api.smartrecruiters.com/v1/companies/{company}/postings"
PER_PAGE = 100
DEFAULT_MAX_PAGES = 5
DEFAULT_MAX_DETAILS = 50
_SECTIONS = ("jobDescription", "qualifications", "additionalInformation")


class SmartRecruitersSource:
    type = "smartrecruiters"

    def __init__(
        self,
        company: str,
        country: str = "",
        query: str = "",
        max_pages: int = DEFAULT_MAX_PAGES,
        max_details: int = DEFAULT_MAX_DETAILS,
        timeout: float = 30,
        delay: float = 0.25,
    ):
        self.company = company
        self.country = country.lower()
        self.query = query
        self.max_pages = max_pages
        self.max_details = max_details
        self.timeout = timeout
        self.throttle = Throttle(delay)

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "SmartRecruitersSource":
        if not options.get("company"):
            raise ValueError(
                "fonte 'smartrecruiters' exige o campo 'company' (em jobs.smartrecruiters.com/<company>)"
            )
        for key in ("max_pages", "max_details"):
            value = options.get(key, 1)
            if not isinstance(value, int) or value < (1 if key == "max_pages" else 0):
                raise ValueError(f"fonte 'smartrecruiters': {key} deve ser um inteiro positivo")
        return cls(
            company=options["company"],
            country=options.get("country", ""),
            query=options.get("query", ""),
            max_pages=options.get("max_pages", DEFAULT_MAX_PAGES),
            max_details=options.get("max_details", DEFAULT_MAX_DETAILS),
            timeout=options.get("timeout", 30),
        )

    @property
    def name(self) -> str:
        extra = "".join(f"[{k}={v}]" for k, v in (("country", self.country), ("q", self.query)) if v)
        return f"{self.type}:{self.company}{extra}"

    def fetch(self) -> list[Posting]:
        items = self._list()
        postings = []
        for i, item in enumerate(items):
            detail = self._detail(item) if i < self.max_details else None
            postings.append(self.parse(item, detail))
        return postings

    def params(self, page: int) -> dict[str, str]:
        params = {"limit": str(PER_PAGE), "offset": str(page * PER_PAGE)}
        if self.country:
            params["country"] = self.country
        if self.query:
            params["q"] = self.query
        return params

    def _list(self) -> list[Mapping[str, Any]]:
        url = API_URL.format(company=self.company)
        items: list[Mapping[str, Any]] = []
        for page in range(self.max_pages):
            self.throttle.wait()
            data = get_json(url, params=self.params(page), timeout=self.timeout)
            content = data.get("content") if isinstance(data, Mapping) else None
            if not isinstance(content, list):
                raise SourceError(f"resposta inesperada de {url}: sem a lista 'content'")
            items.extend(content)
            if len(content) < PER_PAGE:
                break
        return items

    def _detail(self, item: Mapping[str, Any]) -> Mapping[str, Any] | None:
        ref = item.get("ref") or f"{API_URL.format(company=self.company)}/{item.get('id')}"
        if not str(ref).startswith("https://api.smartrecruiters.com/"):
            return None
        self.throttle.wait()
        try:
            return get_json(ref, timeout=self.timeout)
        except SourceError:
            return None  # sem a descrição, a vaga ainda vale pelo título

    def parse(self, item: Mapping[str, Any], detail: Mapping[str, Any] | None = None) -> Posting:
        loc = item.get("location") or {}
        if loc.get("remote"):
            workplace = "remote"
        elif loc.get("hybrid"):
            workplace = "hybrid"
        else:
            workplace = "onsite" if loc.get("city") else ""
        job_id = str(item.get("id") or "")
        url = (detail or {}).get("postingUrl") or f"https://jobs.smartrecruiters.com/{self.company}/{job_id}"
        sections = ((detail or {}).get("jobAd") or {}).get("sections") or {}
        description = "\n".join(
            clean_text((sections.get(key) or {}).get("text") or "") for key in _SECTIONS
        ).strip()
        return Posting(
            source=self.type,
            company=self.company,
            id=job_id,
            title=(item.get("name") or "").strip(),
            url=url,
            apply_url=(detail or {}).get("applyUrl") or url,
            country=country_code(loc.get("country")),
            location=loc.get("fullLocation") or ", ".join(filter(None, (loc.get("city"), loc.get("region")))),
            team=((item.get("function") or {}).get("label")) or "",
            workplace_type=workplace,
            description=description,
            published_at=parse_date(item.get("releasedDate")),
        )
