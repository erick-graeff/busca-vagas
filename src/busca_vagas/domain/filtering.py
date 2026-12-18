"""Filtro determinístico de vagas. Funções puras, parametrizadas por FilterRules/SearchProfile."""

import re
import unicodedata
from datetime import datetime, timedelta

from busca_vagas.domain.hiring import can_apply, guess_language
from busca_vagas.domain.levels import detect_levels
from busca_vagas.domain.models import Posting, ScoredPosting
from busca_vagas.domain.rules import FilterRules, SearchProfile

_NOT_REMOTE = {"hybrid", "onsite", "on-site"}


def passes_profile(
    posting: Posting, profile: SearchProfile, rules: FilterRules, now: datetime | None = None
) -> bool:
    return not profile_rejection(posting, profile, rules, now)


def profile_rejection(
    posting: Posting, profile: SearchProfile, rules: FilterRules, now: datetime | None = None
) -> str:
    """Por que o perfil reprova a vaga ('' = passa): idade, país, modalidade, região (vagas em
    inglês) e senioridade. Campos desconhecidos (vazios) não reprovam, menos na regra de região:
    uma vaga em inglês sem país precisa ser remota."""
    if profile.max_age_days is not None and posting.published_at and now:
        if _aware(now) - _aware(posting.published_at) > timedelta(days=profile.max_age_days):
            return f"publicada há mais de {profile.max_age_days} dias"
    if profile.countries and posting.country and posting.country.upper() not in profile.countries:
        return f"país fora do perfil ({posting.country})"
    if profile.remote_only and posting.workplace_type.lower() in _NOT_REMOTE:
        return "não é remota"
    if profile.english_needs_latam_or_remote and guess_language(posting.searchable_text) == "en":
        if not can_apply(posting):
            return "vaga em inglês sem sinal de que contrata no Brasil"
    levels = detect_levels(posting.title, rules.level_patterns)
    if not levels:
        return "" if profile.accept_unspecified_level else "o título não diz a senioridade"
    if levels & profile.levels:
        return ""
    return f"senioridade fora do perfil ({', '.join(sorted(levels))})"


def title_passes(title: str, rules: FilterRules) -> bool:
    return not title_rejection(title, rules)


def title_rejection(title: str, rules: FilterRules) -> str:
    """Por que o título reprova a vaga ('' = passa): inclusão, exclusão e stacks indesejadas."""
    if rules.title_include and not rules.title_include.search(title):
        return "o título não parece de desenvolvimento"
    if rules.title_exclude and (found := rules.title_exclude.search(title)):
        return f"o título cita '{found.group().strip()}'"
    required_in_title = any(kw.pattern.search(title) for kw in rules.required)
    if rules.stack_exclude and (found := rules.stack_exclude.search(title)) and not required_in_title:
        return f"o título cita '{found.group().strip()}'"
    return ""


def rejection(
    posting: Posting, profile: SearchProfile, rules: FilterRules, now: datetime | None = None
) -> str:
    """Por que a vaga não é selecionada, para mostrar à pessoa ('' = é selecionada)."""
    if reason := profile_rejection(posting, profile, rules, now) or title_rejection(posting.title, rules):
        return reason
    if score(posting, rules, profile.allow_missing_description) is None:
        return f"o texto não cita {' nem '.join(kw.name for kw in rules.required)}"
    return ""


def plain(text: str) -> str:
    """Só letras e números, sem acento nem maiúsculas, para comparar nomes e títulos."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", ascii_text.lower())


def same_job_key(posting: Posting) -> tuple[str, str]:
    """Para reconhecer a mesma vaga em fontes diferentes."""
    return plain(posting.company), plain(posting.title)


def score(
    posting: Posting, rules: FilterRules, allow_missing_description: bool = False
) -> ScoredPosting | None:
    """Pontua a vaga, ou None se ela não passar nas regras de título/stack/palavra obrigatória.

    Com `allow_missing_description`, uma vaga sem descrição não precisa citar a palavra
    obrigatória: o título costuma não dizer a linguagem."""
    title_only = allow_missing_description and not posting.description
    title = posting.title
    if not title_passes(title, rules):
        return None

    text = posting.searchable_text
    total = 0
    matched: list[str] = []
    title_matched: list[str] = []

    for kw in rules.required:
        mentions = len(kw.pattern.findall(text))
        if mentions == 0:
            continue
        in_title = bool(kw.pattern.search(title))
        extra = min(mentions - 1, rules.mention_bonus.cap) * rules.mention_bonus.points
        total += (kw.weight + extra) * (rules.title_bonus if in_title else 1)
        matched.append(f"{kw.name} x{mentions}")
        if in_title:
            title_matched.append(kw.name)

    if not matched and not title_only:  # nenhuma palavra obrigatória
        return None

    for kw in rules.keywords:
        in_title = bool(kw.pattern.search(title))
        if not (in_title or kw.pattern.search(text)):
            continue
        total += kw.weight * (rules.title_bonus if in_title else 1)
        matched.append(kw.name)
        if in_title:
            title_matched.append(kw.name)

    return ScoredPosting(
        posting=posting, score=total, matched=matched, title_matched=title_matched, title_only=title_only
    )


def rank(results: list[ScoredPosting]) -> list[ScoredPosting]:
    return sorted(results, key=lambda s: (-s.score, s.posting.title))


def _aware(dt: datetime) -> datetime:
    """Datas sem fuso são tratadas como hora local, para comparar com datas da fonte (UTC)."""
    return dt if dt.tzinfo else dt.astimezone()
