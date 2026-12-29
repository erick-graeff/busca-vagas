"""Match vaga x currículo: monta o prompt, chama a IA, interpreta a resposta e cacheia."""

import hashlib
import json
import re
from dataclasses import asdict

from busca_vagas.application.ports.llm import LLMClient, LLMError
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.domain.areas import parse_area
from busca_vagas.domain.models import MatchResult, Posting
from busca_vagas.domain.skills import SkillRequirement

CACHE_NAMESPACE = "match"


def build_prompt(posting: Posting, resume: str, template: str) -> str:
    # str.replace (e não .format) porque a descrição e o JSON do template têm chaves.
    values = {
        "{curriculo}": resume,
        "{title}": posting.title,
        "{company}": posting.company,
        "{location}": posting.location,
        "{description}": posting.description.strip(),
    }
    for placeholder, value in values.items():
        template = template.replace(placeholder, value)
    return template


def parse_response(raw: str) -> MatchResult:
    """Extrai o JSON da resposta, tolerando cercas ```json e texto em volta."""
    found = re.search(r"\{.*\}", raw, re.DOTALL)
    if not found:
        return MatchResult(raw=raw, error="resposta sem JSON")
    try:
        data = json.loads(found.group(0))
    except json.JSONDecodeError as e:
        return MatchResult(raw=raw, error=f"JSON inválido: {e}")
    if not isinstance(data, dict):
        return MatchResult(raw=raw, error="JSON não é um objeto")
    return MatchResult(
        score=data.get("score"),
        job_summary=data.get("job_summary", ""),
        summary=data.get("summary", ""),
        area=parse_area(data.get("area")),
        must_live_in=_text(data.get("must_live_in")),
        strengths=data.get("strengths", []),
        gaps=data.get("gaps", []),
        skills=parse_skills(data.get("skills")),
        raw=raw,
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_skills(items) -> list[SkillRequirement]:
    """Aceita [{"name", "required", "candidate_has"}] ou ["nome"]; ignora itens malformados."""
    skills = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not isinstance(name := item.get("name"), str) or not name.strip():
            continue
        has = item.get("candidate_has")
        skills.append(
            SkillRequirement(
                name=name.strip(),
                required=item.get("required") is not False,
                candidate_has=has if isinstance(has, bool) else None,
            )
        )
    return skills


def result_from_dict(data: dict) -> MatchResult:
    """Reconstrói um MatchResult salvo com asdict (cache)."""
    return MatchResult(**{**data, "skills": parse_skills(data.get("skills"))})


class MatchJobs:
    def __init__(self, llm: LLMClient, store: KeyValueStore, prompt_template: str, resume: str):
        self._llm = llm
        self._store = store
        self._template = prompt_template
        self._resume = resume

    def match(self, posting: Posting) -> MatchResult:
        prompt = build_prompt(posting, self._resume, self._template)
        # A chave inclui modelo + prompt completo: mudar prompt, currículo ou vaga reavalia.
        key = hashlib.sha256(f"{self._llm.model_id}\n{prompt}".encode()).hexdigest()
        if (cached := self._store.get(CACHE_NAMESPACE, key)) is not None:
            return result_from_dict(cached)
        try:
            result = parse_response(self._llm.complete(prompt))
        except LLMError as e:
            return MatchResult(error=str(e), retry_after=e.retry_after)
        if result.ok:  # falhas não são cacheadas, para serem retentadas
            self._store.set(CACHE_NAMESPACE, key, asdict(result))
        return result
