"""Fonte Ashby (api.ashbyhq.com): API pública de vagas por empresa.

Uma requisição traz todas as vagas com a descrição em texto, a modalidade e o endereço.
Vagas não listadas no site da empresa (`isListed: false`) são ignoradas.
"""

from collections.abc import Mapping
from typing import Any

from busca_vagas.adapters.outbound.sources._common import (
    clean_text,
    country_code,
    get_json,
    join_locations,
    normalize_workplace,
    parse_date,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

API_URL = "https://api.ashbyhq.com/posting-api/job-board/{company}"


class AshbySource:
    type = "ashby"

    def __init__(self, company: str, timeout: float = 30):
        self.company = company
        self.timeout = timeout

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "AshbySource":
        if not options.get("company"):
            raise ValueError("fonte 'ashby' exige o campo 'company' (slug em jobs.ashbyhq.com/<company>)")
        return cls(company=options["company"], timeout=options.get("timeout", 30))

    @property
    def name(self) -> str:
        return f"{self.type}:{self.company}"

    def fetch(self) -> list[Posting]:
        url = API_URL.format(company=self.company)
        data = get_json(url, timeout=self.timeout)
        jobs = data.get("jobs") if isinstance(data, Mapping) else None
        if not isinstance(jobs, list):
            raise SourceError(f"resposta inesperada de {url}: sem a lista 'jobs'")
        return [self.parse(job) for job in jobs if job.get("isListed", True) is not False]

    def parse(self, item: Mapping[str, Any]) -> Posting:
        address = ((item.get("address") or {}).get("postalAddress")) or {}
        workplace = normalize_workplace(item.get("workplaceType"))
        if not workplace and item.get("isRemote") is True:
            workplace = "remote"
        return Posting(
            source=self.type,
            company=self.company,
            id=str(item.get("id") or ""),
            title=(item.get("title") or "").strip(),
            url=item.get("jobUrl") or "",
            apply_url=item.get("applyUrl") or "",
            country=country_code(address.get("addressCountry")),
            location=join_locations(
                item.get("location"), [s.get("location") for s in item.get("secondaryLocations") or []]
            ),
            team=item.get("team") or item.get("department") or "",
            workplace_type=workplace,
            description=(item.get("descriptionPlain") or clean_text(item.get("descriptionHtml") or "")),
            published_at=parse_date(item.get("publishedAt")),
        )
