"""Mapa de habilidades: o que as vagas de interesse pedem e com que prioridade estudar.

Puro: recebe as habilidades de cada vaga (extraídas pela IA) e calcula, por habilidade,
quantas vagas a pedem, a prioridade e se o candidato já a domina.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

# O que a habilidade é (nomes das opções de "Category" no Notion) e a que assunto pertence.
CATEGORIES = (
    "Programming Language",
    "Framework/Library",
    "Database",
    "Tool/Software",
    "Cloud/DevOps",
    "Soft Skill",
    "Domain Knowledge",
    "Certification",
)
OTHER_AREA = "Outros"  # sobras sem relação entre si: não tem prioridade de área
AREAS = ("IA/LLM", "Backend", "Frontend", "Dados", "Cloud/DevOps", "Segurança", OTHER_AREA)


class Priority(StrEnum):
    HIGH = "alta"
    MEDIUM = "média"
    LOW = "baixa"


class KnownSource(StrEnum):
    AI = "ia"  # deduzido pela IA a partir do currículo
    USER = "voce"  # marcado à mão: nunca é sobrescrito


@dataclass(frozen=True)
class SkillRequirement:
    """Uma habilidade pedida por uma vaga."""

    name: str
    required: bool = True  # False = diferencial/desejável
    candidate_has: bool | None = None  # o currículo mostra essa habilidade? None = a IA não disse


@dataclass(frozen=True)
class SkillLabels:
    category: str = ""  # '' = sem classificação
    area: str = ""

    @property
    def complete(self) -> bool:
        return bool(self.category and self.area)


@dataclass(frozen=True)
class SkillSettings:
    """Limiares da prioridade (sobre `priority_score`, 0-100) e apelidos de nomes."""

    high: int = 40
    medium: int = 20
    aliases: Mapping[str, str] = field(default_factory=dict)  # variação -> nome canônico


@dataclass(kw_only=True)
class SkillStats:
    slug: str
    name: str
    postings: list[str]  # keys das vagas que pedem a habilidade
    required_in: int
    optional_in: int
    has_votes: int  # vagas em que a IA viu a habilidade no currículo
    gap_votes: int  # vagas em que a IA não viu
    priority_score: int  # 0-100: peso 2 se obrigatória, 1 se desejável, sobre o total de vagas
    priority: Priority


def skill_slug(name: str) -> str:
    """Chave estável do nome: sem acento, minúscula, espaços normalizados ('Node.JS ' -> 'node.js')."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9+#.]+", " ", text.lower()).strip()


def priority_for(score: int, settings: SkillSettings) -> Priority:
    if score >= settings.high:
        return Priority.HIGH
    if score >= settings.medium:
        return Priority.MEDIUM
    return Priority.LOW


def aggregate(
    postings: Mapping[str, Sequence[SkillRequirement]], settings: SkillSettings = SkillSettings()
) -> list[SkillStats]:
    """Agrega as habilidades de cada vaga, da maior prioridade para a menor.

    `postings` mapeia a key da vaga para as habilidades que ela pede. Só entram no total as
    vagas com ao menos uma habilidade (avaliadas pela IA).
    """
    aliases = {skill_slug(k): v for k, v in settings.aliases.items()}
    total = sum(1 for skills in postings.values() if skills)
    names: dict[str, Counter] = {}
    per_skill: dict[str, dict[str, SkillRequirement]] = {}

    for key, skills in postings.items():
        for s in skills:
            if not (slug := skill_slug(s.name)):
                continue
            name = aliases.get(slug, s.name.strip())
            slug = skill_slug(name)
            names.setdefault(slug, Counter())[name] += 1
            seen = per_skill.setdefault(slug, {})
            if key in seen:  # a mesma habilidade duas vezes na vaga: obrigatória vence
                old = seen[key]
                s = SkillRequirement(
                    name, old.required or s.required, _either(old.candidate_has, s.candidate_has)
                )
            seen[key] = s

    stats = []
    for slug, by_posting in per_skill.items():
        reqs = list(by_posting.values())
        required = sum(r.required for r in reqs)
        optional = len(reqs) - required
        score = round(100 * (2 * required + optional) / (2 * total)) if total else 0
        stats.append(
            SkillStats(
                slug=slug,
                name=names[slug].most_common(1)[0][0],
                postings=sorted(by_posting),
                required_in=required,
                optional_in=optional,
                has_votes=sum(r.candidate_has is True for r in reqs),
                gap_votes=sum(r.candidate_has is False for r in reqs),
                priority_score=score,
                priority=priority_for(score, settings),
            )
        )
    return sorted(stats, key=lambda s: (-s.priority_score, -len(s.postings), s.name.lower()))


def area_priorities(
    postings: Mapping[str, Sequence[SkillRequirement]],
    areas: Mapping[str, str],
    settings: SkillSettings = SkillSettings(),
) -> dict[str, Priority]:
    """Prioridade de cada área, com a mesma conta das habilidades: uma vaga que pede várias da mesma
    área conta uma vez. `areas` mapeia o slug da habilidade para a área; as sem área não contam."""
    aliases = {skill_slug(k): skill_slug(v) for k, v in settings.aliases.items()}

    def area_of(skill: SkillRequirement) -> str:
        slug = skill_slug(skill.name)
        return areas.get(aliases.get(slug, slug), "")

    by_area = {k: [SkillRequirement(area_of(s), s.required) for s in v] for k, v in postings.items()}
    stats = aggregate(by_area, replace(settings, aliases={}))
    return {s.name: s.priority for s in stats if s.name != OTHER_AREA}


def known_by_ai(stats: SkillStats) -> bool | None:
    """O candidato domina a habilidade, pela maioria das avaliações? None = sem informação."""
    if not stats.has_votes and not stats.gap_votes:
        return None
    return stats.has_votes > stats.gap_votes


def _either(a: bool | None, b: bool | None) -> bool | None:
    return True if (a or b) else (False if False in (a, b) else None)
