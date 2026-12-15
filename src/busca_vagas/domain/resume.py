"""Currículo adaptado por vaga: regras puras (formato, idioma, máscaras e checagem de fatos).

O currículo base é um Markdown com uma convenção simples:

    # Título profissional
    ## Seção
    ### Cargo | Empresa | Período      (entradas de experiência e formação)
    - item
    parágrafo

A IA reescreve esse Markdown para uma vaga. Ela pode reordenar, resumir e trocar palavras,
mas não pode criar fatos: `check_tailored` compara o resultado com o base e aponta entradas
(###) alteradas, números e tecnologias que não existem no original.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from busca_vagas.domain.rules import Keyword

_FENCE = re.compile(r"```(?:markdown|md)?[ \t]*\n(.*?)\n```", re.S | re.I)
_NUMBER = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*")
_PT = re.compile(
    r"\b(de|para|com|em|uma|não|você|experiência|conhecimento|vaga|requisitos|desenvolvimento|"
    r"atuar|será|nosso|nossa|são|também)\b",
    re.I,
)
_EN = re.compile(
    r"\b(the|and|with|you|for|our|experience|knowledge|requirements|development|will|we|are|"
    r"this|your|role)\b",
    re.I,
)


@dataclass(kw_only=True)
class TailoredResume:
    markdown: str = ""  # vazio = a IA não devolveu um currículo
    notes: str = ""  # o que a IA diz ter mudado
    problems: list[str] = field(default_factory=list)  # fatos que não batem com o base
    attempts: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.markdown) and not self.error and not self.problems


def guess_language(text: str) -> str:
    """'pt' ou 'en', pela contagem de palavras comuns de cada idioma."""
    return "en" if len(_EN.findall(text)) > len(_PT.findall(text)) else "pt"


def mask(text: str, terms: Mapping[str, str]) -> str:
    """Troca termos privados (ex.: nome do empregador) por marcadores antes de ir para a IA."""
    for real, token in sorted(terms.items(), key=lambda kv: len(kv[0]), reverse=True):
        text = text.replace(real, token)
    return text


def unmask(text: str, terms: Mapping[str, str]) -> str:
    for real, token in terms.items():
        text = text.replace(token, real)
    return text


def split_response(raw: str) -> tuple[str, str]:
    """Separa o currículo (o primeiro bloco ```markdown) das observações em volta."""
    found = _FENCE.search(raw)
    if not found:
        return "", raw.strip()
    notes = (raw[: found.start()] + raw[found.end() :]).strip()
    return found.group(1).strip() + "\n", notes


def entries(markdown: str) -> list[str]:
    """Linhas de entrada (### Cargo | Empresa | Período), normalizadas."""
    return [_norm(line[4:]) for line in markdown.splitlines() if line.startswith("### ")]


def sections(markdown: str) -> list[str]:
    return [_norm(line[3:]) for line in markdown.splitlines() if line.startswith("## ")]


def check_tailored(base: str, tailored: str, vocabulary: Iterable[Keyword] = ()) -> list[str]:
    """Problemas do currículo adaptado em relação ao base. Lista vazia = nada inventado."""
    problems = []
    base_entries, new_entries = entries(base), entries(tailored)
    for entry in new_entries:
        if entry not in base_entries:
            problems.append(f"entrada alterada ou inventada: '### {entry}' (copie as linhas ### do base)")
    for entry in base_entries:
        if entry not in new_entries:
            problems.append(f"entrada removida: '### {entry}' (mantenha todas as experiências)")
    base_sections = sections(base)
    for section in sections(tailored):
        if section not in base_sections:
            problems.append(f"seção nova: '## {section}' (use só as seções do base)")
    base_numbers = set(_NUMBER.findall(base))
    for number in sorted(set(_NUMBER.findall(tailored)) - base_numbers):
        problems.append(f"número que não está no currículo base: {number}")
    for keyword in vocabulary:
        if keyword.pattern.search(tailored) and not keyword.pattern.search(base):
            problems.append(f"cita {keyword.name}, que não está no currículo base")
    return problems


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
