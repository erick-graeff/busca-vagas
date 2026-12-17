"""Currículo adaptado por vaga: a IA reescreve o currículo base e o resultado é conferido
contra o base (nada inventado). Se a conferência falhar, a IA recebe os problemas e tenta de
novo; o que sobrar volta em `problems` para a pessoa revisar."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from busca_vagas.application.ports.llm import LLMClient, LLMError
from busca_vagas.application.ports.resume import PublishError, ResumePublisher, ResumeRenderer
from busca_vagas.domain.hiring import guess_language
from busca_vagas.domain.models import Posting
from busca_vagas.domain.resume import (
    TailoredResume,
    check_tailored,
    mask,
    split_response,
    unmask,
)
from busca_vagas.domain.rules import Keyword

LANGUAGE_NAMES = {"pt": "português", "en": "inglês"}


@dataclass(kw_only=True)
class ResumeOutput:
    lang: str
    resume: TailoredResume
    files: list[Path] = field(default_factory=list)


class TailorResume:
    def __init__(
        self,
        llm: LLMClient,
        renderer: ResumeRenderer,
        prompt_template: str,
        bases: Mapping[str, str],  # idioma -> Markdown do currículo base
        output_dir: Path,
        vocabulary: Sequence[Keyword] = (),  # tecnologias conferidas (as palavras do filtro)
        masks: Mapping[str, str] | None = None,  # termo privado -> marcador enviado à IA
        max_attempts: int = 2,
        publisher: ResumePublisher | None = None,  # destino do PDF (ex.: Notion), com --notion
    ):
        if not bases:
            raise ValueError("nenhum currículo base configurado")
        self._llm = llm
        self._renderer = renderer
        self._template = prompt_template
        self._bases = dict(bases)
        self._output_dir = output_dir
        self._vocabulary = vocabulary
        self._masks = dict(masks or {})
        self._max_attempts = max_attempts
        self._publisher = publisher

    def choose_language(self, posting: Posting, lang: str | None = None) -> str:
        if lang:
            if lang not in self._bases:
                raise ValueError(f"sem currículo base em '{lang}' (disponíveis: {', '.join(self._bases)})")
            return lang
        guessed = guess_language(posting.searchable_text)
        return guessed if guessed in self._bases else next(iter(self._bases))

    def tailor(self, posting: Posting, lang: str | None = None) -> ResumeOutput:
        lang = self.choose_language(posting, lang)
        base = self._bases[lang]
        result = TailoredResume()
        prompt = self._prompt(posting, base, lang)
        feedback = ""
        for attempt in range(1, self._max_attempts + 1):
            result.attempts = attempt
            try:
                raw = self._llm.complete(prompt + feedback)
            except LLMError as e:
                result.error = str(e)
                break
            markdown, notes = split_response(raw)
            if not markdown:
                result.error = "a IA não devolveu o currículo num bloco ```markdown"
                feedback = "\n\nIMPORTANTE: devolva o currículo completo dentro de um bloco ```markdown."
                continue
            result.markdown, result.notes, result.error = unmask(markdown, self._masks), notes, ""
            result.problems = check_tailored(base, result.markdown, self._vocabulary)
            if not result.problems:
                break
            feedback = (
                "\n\nSua resposta anterior tinha estes problemas. Corrija-os e devolva o currículo "
                "completo de novo:\n" + "\n".join(f"- {p}" for p in result.problems)
            )
        output = ResumeOutput(lang=lang, resume=result)
        if result.markdown:
            output.files = self._renderer.render(result.markdown, lang, self._stem(posting, lang))
        return output

    def render_base(self, lang: str) -> list[Path]:
        """O currículo base sem adaptação (para conferir o template)."""
        return self._renderer.render(self._bases[lang], lang, self._output_dir / f"base-{lang}")

    def render_file(self, markdown_file: Path) -> list[Path]:
        """Renderiza de novo um .md (ex.: depois de corrigido à mão), ao lado dele. O idioma vem
        do sufixo do nome (`-pt`, `-en`); sem ele, do texto."""
        markdown = markdown_file.read_text(encoding="utf-8")
        suffix = markdown_file.stem.rsplit("-", 1)[-1]
        lang = suffix if suffix in self._bases else guess_language(markdown)
        return self._renderer.render(markdown, lang, markdown_file.with_suffix(""))

    def publish(self, posting: Posting, files: Sequence[Path]) -> str:
        """Publica o PDF entre `files` no destino configurado. Devolve o link (ou "")."""
        if self._publisher is None:
            raise PublishError("nenhum destino para o currículo configurado")
        pdfs = [f for f in files if f.suffix.lower() == ".pdf"]
        if not pdfs:
            raise PublishError("nenhum PDF para enviar (não use --no-pdf)")
        return self._publisher.publish(posting, pdfs[0])

    def _prompt(self, posting: Posting, base: str, lang: str) -> str:
        values = {
            "{curriculo}": mask(base, self._masks),
            "{idioma}": LANGUAGE_NAMES.get(lang, lang),
            "{title}": posting.title,
            "{company}": posting.company,
            "{location}": posting.location,
            "{description}": posting.description.strip(),
        }
        prompt = self._template
        for placeholder, value in values.items():  # str.replace: a vaga pode ter chaves
            prompt = prompt.replace(placeholder, value)
        return prompt

    def _stem(self, posting: Posting, lang: str) -> Path:
        name = "-".join(filter(None, (_slug(posting.company), _slug(posting.title)[:50], lang)))
        return self._output_dir / name


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
