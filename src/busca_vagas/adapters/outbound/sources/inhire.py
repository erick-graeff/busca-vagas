"""Fonte InHire (ATS brasileiro, <empresa>.inhire.app): API pública por empresa.

A listagem (`job-posts/public/pages`, com a empresa no cabeçalho X-Tenant) traz título,
local e modalidade; a descrição vem de uma segunda requisição por vaga. `max_details`
limita quantas descrições são buscadas por execução, e `wanted` escolhe de quais vagas.
"""

import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from busca_vagas.adapters.outbound.sources._common import (
    Throttle,
    clean_text,
    country_from_text,
    get_json,
    normalize_workplace,
    parse_date,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

API_URL = "https://api.inhire.app/job-posts/public/pages"
DEFAULT_MAX_DETAILS = 50
_TENANT = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class InhireSource:
    type = "inhire"

    def __init__(
        self,
        company: str,
        max_details: int = DEFAULT_MAX_DETAILS,
        timeout: float = 30,
        delay: float = 0.25,
        wanted: Callable[[Posting], bool] | None = None,  # as outras vagas ficam de fora
    ):
        self.company = company
        self.max_details = max_details
        self.timeout = timeout
        self.throttle = Throttle(delay)
        self.wanted = wanted

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "InhireSource":
        company = options.get("company") or ""
        if not _TENANT.match(company):
            raise ValueError("fonte 'inhire' exige o campo 'company' (subdomínio em <company>.inhire.app)")
        max_details = options.get("max_details", DEFAULT_MAX_DETAILS)
        if not isinstance(max_details, int) or max_details < 0:
            raise ValueError("fonte 'inhire': max_details deve ser um inteiro ≥ 0")
        return cls(company=company, max_details=max_details, timeout=options.get("timeout", 30))

    @property
    def name(self) -> str:
        return f"{self.type}:{self.company}"

    def _get(self, url: str) -> Any:
        self.throttle.wait()
        return get_json(url, headers={"X-Tenant": self.company}, timeout=self.timeout, what=f"{url} ({self})")

    def __str__(self) -> str:
        return self.name

    def fetch(self) -> list[Posting]:
        data = self._get(API_URL)
        rows = data.get("jobsPage") if isinstance(data, Mapping) else None
        if not isinstance(rows, list):
            raise SourceError(f"resposta inesperada da InHire ({self.name}): sem a lista 'jobsPage'")
        rows = [r for r in rows if r.get("status") == "published" and r.get("jobId")]
        if self.wanted:
            rows = [r for r in rows if self.wanted(self.parse(r))]
        postings = []
        for i, row in enumerate(rows):
            detail = None
            if i < self.max_details:
                try:
                    detail = self._get(f"{API_URL}/{quote(str(row['jobId']), safe='')}")
                except SourceError:
                    detail = None  # sem a descrição, a vaga ainda vale pelo título
            postings.append(self.parse(row, detail))
        return postings

    def parse(self, row: Mapping[str, Any], detail: Mapping[str, Any] | None = None) -> Posting:
        detail = detail or {}
        title = (row.get("displayName") or "").strip()
        job_id = str(row.get("jobId"))
        location = (row.get("location") or "").strip()
        url = f"https://{self.company}.inhire.app/vagas/{quote(job_id, safe='')}/{_slug(title)}"
        return Posting(
            source=self.type,
            company=self.company,
            id=job_id,
            title=title,
            url=url,
            apply_url=url,
            country=country_from_text(location),
            location=location,
            workplace_type=normalize_workplace(row.get("workplaceType")),
            description=clean_text(detail.get("description") or ""),
            published_at=parse_date(detail.get("publishedAt")),
        )


def _slug(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title).strip("-") or "vaga"
