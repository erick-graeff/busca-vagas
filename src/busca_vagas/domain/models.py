"""Entidades do domínio. Sem I/O e sem dependências externas."""

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from busca_vagas.domain.skills import SkillRequirement


class Level(StrEnum):
    JUNIOR = "junior"
    MID = "pleno"
    SENIOR = "senior"
    MASTER = "master"  # acima de senior: master/lead/specialist/principal/staff


@dataclass(frozen=True, kw_only=True)
class Posting:
    """Vaga normalizada, independente da fonte de origem.

    Só `source`, `company`, `title` e `url` são obrigatórios: fontes mais pobres
    (ex.: resultados de busca) podem não ter id, descrição, país ou modalidade.
    """

    source: str  # tipo da fonte, ex: "lever"
    company: str
    title: str
    url: str
    id: str = ""  # id nativo da vaga na fonte; vazio = a fonte não informa
    apply_url: str = ""
    country: str = ""
    location: str = ""
    team: str = ""
    workplace_type: str = ""  # "remote" | "hybrid" | "onsite" | "" (desconhecido)
    description: str = ""
    published_at: datetime | None = None  # com fuso; None = a fonte não informa

    @property
    def key(self) -> str:
        """Identidade estável da vaga entre execuções (usada para detectar vagas novas).

        Usa o id da fonte quando existe. Sem ele, deriva um id da URL (ou, sem URL, do título
        e local), prefixado com "h-" para nunca colidir com um id nativo.
        """
        return f"{self.source}:{self.company}:{self.id or self.derived_id}"

    @property
    def derived_id(self) -> str:
        basis = self.url.strip() or f"{self.title.strip().lower()}|{self.location.strip().lower()}"
        return "h-" + hashlib.sha256(basis.encode()).hexdigest()[:16]

    @property
    def searchable_text(self) -> str:
        return f"{self.title}\n{self.description}"


def posting_to_dict(posting: Posting) -> dict[str, Any]:
    """Para guardar em JSON (cache das fontes e pipeline)."""
    data = asdict(posting)
    if posting.published_at:
        data["published_at"] = posting.published_at.isoformat()
    return data


def posting_from_dict(data: dict[str, Any]) -> Posting:
    if data.get("published_at"):
        data = {**data, "published_at": datetime.fromisoformat(data["published_at"])}
    return Posting(**data)


@dataclass(kw_only=True)
class MatchResult:
    """Avaliação de aderência vaga x currículo feita por uma IA."""

    score: int | None = None
    job_summary: str = ""  # descrição breve da vaga em si
    summary: str = ""  # avaliação da aderência
    area: str = ""  # JobArea; vazio = a IA não informou
    must_live_in: str = ""  # onde a vaga exige morar, como a IA escreveu; vazio = não exige
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    skills: list[SkillRequirement] = field(default_factory=list)  # habilidades que a vaga pede
    raw: str = ""  # resposta original (útil para depurar o prompt)
    error: str = ""
    retry_after: float | None = None  # a IA recusou por cota: segundos até tentar de novo

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass(kw_only=True)
class ScoredPosting:
    posting: Posting
    score: int
    matched: list[str] = field(default_factory=list)
    title_matched: list[str] = field(default_factory=list)
    match: MatchResult | None = None
