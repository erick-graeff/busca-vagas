"""Categoria e área de cada habilidade, atribuídas pela IA (só o nome da habilidade é enviado)."""

import json
import re
from collections.abc import Iterable, Sequence

from busca_vagas.application.ports.llm import LLMClient, LLMError
from busca_vagas.domain.skills import AREAS, CATEGORIES, SkillLabels, skill_slug

BATCH_SIZE = 40


class SkillClassifier:
    def __init__(self, llm: LLMClient, prompt_template: str):
        self._llm = llm
        self._template = prompt_template

    def classify(self, names: Sequence[str]) -> tuple[dict[str, SkillLabels], str]:
        """Slug -> rótulos, e a falha ('' = nenhuma). O que veio antes da falha é aproveitado; um
        valor fora das listas fica vazio, para ser pedido de novo depois."""
        found: dict[str, SkillLabels] = {}
        for i in range(0, len(names), BATCH_SIZE):
            batch = names[i : i + BATCH_SIZE]
            try:
                found |= _parse(self._llm.complete(self._prompt(batch)), batch)
            except LLMError as e:
                return found, str(e)
        missing = sum(1 for n in names if not found.get(skill_slug(n), SkillLabels()).complete)
        return found, f"a IA não classificou {missing} habilidades" if missing else ""

    def _prompt(self, names: Iterable[str]) -> str:
        return (
            self._template.replace("{categorias}", ", ".join(CATEGORIES))
            .replace("{areas}", ", ".join(AREAS))
            .replace("{habilidades}", "\n".join(f"- {n}" for n in names))
        )


def _parse(raw: str, names: Iterable[str]) -> dict[str, SkillLabels]:
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise LLMError("a IA não devolveu um JSON com as categorias")
    asked = {skill_slug(n) for n in names}
    return {
        slug: SkillLabels(
            category=_known(value.get("category"), CATEGORIES), area=_known(value.get("area"), AREAS)
        )
        for name, value in data.items()
        if (slug := skill_slug(name)) in asked and isinstance(value, dict)
    }


def _known(value: object, options: Iterable[str]) -> str:
    return value if isinstance(value, str) and value in options else ""
