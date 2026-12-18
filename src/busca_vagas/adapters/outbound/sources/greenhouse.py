"""Fonte Greenhouse (boards-api.greenhouse.io): API pública de vagas por empresa.

Uma requisição traz todas as vagas com a descrição (`content=true`). O Greenhouse não tem
campos estruturados de país nem de modalidade: os dois são inferidos do texto do local
(ex.: "Curitiba | On-site", "Remote - Brazil") e ficam vazios quando o texto não diz.
"""

from collections.abc import Mapping
from typing import Any

from busca_vagas.adapters.outbound.sources._common import (
    clean_text,
    country_from_text,
    get_json,
    parse_date,
    workplace_from_text,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

API_URL = "https://boards-api.greenhouse.io/v1/boards/{company}/jobs"


class GreenhouseSource:
    type = "greenhouse"

    def __init__(self, company: str, timeout: float = 30, content: bool = True):
        self.company = company
        self.content = content  # False = sem as descrições (resposta bem menor)
        self.timeout = timeout

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "GreenhouseSource":
        if not options.get("company"):
            raise ValueError(
                "fonte 'greenhouse' exige o campo 'company' (slug em job-boards.greenhouse.io/<company>)"
            )
        return cls(company=options["company"], timeout=options.get("timeout", 30))

    @property
    def name(self) -> str:
        return f"{self.type}:{self.company}"

    def fetch(self) -> list[Posting]:
        url = API_URL.format(company=self.company)
        data = get_json(url, params={"content": "true"} if self.content else None, timeout=self.timeout)
        jobs = data.get("jobs") if isinstance(data, Mapping) else None
        if not isinstance(jobs, list):
            raise SourceError(f"resposta inesperada de {url}: sem a lista 'jobs'")
        return [self.parse(job) for job in jobs]

    def parse(self, item: Mapping[str, Any]) -> Posting:
        location = ((item.get("location") or {}).get("name") or "").strip()
        departments = [d.get("name") for d in item.get("departments") or [] if d.get("name")]
        url = item.get("absolute_url") or ""
        return Posting(
            source=self.type,
            company=self.company,
            id=str(item.get("id") or ""),
            title=(item.get("title") or "").strip(),
            url=url,
            apply_url=url,
            country=country_from_text(location),
            location=location,
            team=", ".join(departments),
            workplace_type=workplace_from_text(location),
            description=clean_text(item.get("content") or ""),
            published_at=parse_date(item.get("first_published") or item.get("updated_at")),
        )
