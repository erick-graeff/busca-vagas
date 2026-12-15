from pathlib import Path

from busca_vagas.application.ports.llm import LLMError
from busca_vagas.application.use_cases.tailor_resume import TailorResume
from busca_vagas.domain.rules import Keyword
from tests.conftest import make_posting

BASE_PT = "# Dev Python\n\n## Experiência\n### Dev | EMPREGADOR REAL | 2024 – 2026\n- APIs com FastAPI.\n"
BASE_EN = "# Python Dev\n\n## Experience\n### Dev | EMPREGADOR REAL | 2024 – 2026\n- APIs with FastAPI.\n"


class ScriptedLLM:
    model_id = "fake"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.prompts = []

    def complete(self, prompt):
        self.prompts.append(prompt)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeRenderer:
    def __init__(self):
        self.calls = []

    def render(self, markdown, lang, out_stem):
        self.calls.append((markdown, lang, out_stem))
        return [out_stem.with_suffix(".md")]


def _fenced(md):
    return f"```markdown\n{md}```\nMudanças:\n- destaquei FastAPI"


def _tailor(llm, renderer=None, **kw):
    return TailorResume(
        llm=llm,
        renderer=renderer or FakeRenderer(),
        prompt_template="{idioma}\n{curriculo}\n---\n{title} @ {company}\n{description}",
        bases={"pt": BASE_PT, "en": BASE_EN},
        output_dir=Path("/tmp/cv"),
        vocabulary=[Keyword("Kubernetes", ("kubernetes",), 1)],
        masks={"EMPREGADOR REAL": "EMPRESA_A"},
        **kw,
    )


def test_masks_private_terms_and_restores_them():
    tailored = BASE_PT.replace("EMPREGADOR REAL", "EMPRESA_A").replace("APIs com", "APIs REST com")
    llm = ScriptedLLM(_fenced(tailored))
    renderer = FakeRenderer()
    posting = make_posting(title="Dev Python", company="acme", description="Python")
    out = _tailor(llm, renderer).tailor(posting)
    assert "EMPREGADOR REAL" not in llm.prompts[0] and "EMPRESA_A" in llm.prompts[0]
    assert out.resume.ok and out.resume.attempts == 1
    assert "EMPREGADOR REAL" in out.resume.markdown and "destaquei" in out.resume.notes
    markdown, lang, stem = renderer.calls[0]
    assert lang == "pt" and stem == Path("/tmp/cv/acme-dev-python-pt")


def test_retries_with_feedback_when_facts_are_invented():
    invented = BASE_PT.replace("APIs com FastAPI.", "APIs com FastAPI e Kubernetes.")
    llm = ScriptedLLM(_fenced(invented), _fenced(BASE_PT))
    out = _tailor(llm).tailor(make_posting(description="Python"))
    assert out.resume.ok and out.resume.attempts == 2
    assert "Kubernetes" in llm.prompts[1] and "problemas" in llm.prompts[1]


def test_keeps_problems_after_last_attempt():
    invented = BASE_PT.replace("2024 – 2026", "2020 – 2026")
    out = _tailor(ScriptedLLM(_fenced(invented), _fenced(invented))).tailor(make_posting(description="x"))
    assert not out.resume.ok and out.resume.problems and out.files  # grava para revisão


def test_language_follows_the_posting_or_the_flag():
    english = make_posting(description="We are looking for a developer with experience and you will")
    llm = ScriptedLLM(_fenced(BASE_EN), _fenced(BASE_PT))
    tailor = _tailor(llm)
    assert tailor.tailor(english).lang == "en"
    assert "inglês" in llm.prompts[0]
    assert tailor.tailor(english, lang="pt").lang == "pt"


def test_llm_error_is_reported_without_rendering():
    renderer = FakeRenderer()
    out = _tailor(ScriptedLLM(LLMError("fora do ar")), renderer).tailor(make_posting(description="x"))
    assert out.resume.error == "fora do ar" and not renderer.calls and not out.files


def test_publish_sends_the_pdf(tmp_path):
    import pytest

    from busca_vagas.application.ports.resume import PublishError

    class Publisher:
        def __init__(self):
            self.sent = []

        def publish(self, posting, file):
            self.sent.append((posting.key, file))
            return "https://notion.so/linha"

    posting = make_posting()
    with pytest.raises(PublishError):
        _tailor(ScriptedLLM()).publish(posting, [tmp_path / "a.pdf"])
    publisher = Publisher()
    tailor = _tailor(ScriptedLLM(), publisher=publisher)
    with pytest.raises(PublishError, match="PDF"):
        tailor.publish(posting, [tmp_path / "a.md"])
    assert tailor.publish(posting, [tmp_path / "a.md", tmp_path / "a.pdf"]) == "https://notion.so/linha"
    assert publisher.sent == [(posting.key, tmp_path / "a.pdf")]


def test_render_file_uses_language_suffix(tmp_path):
    md = tmp_path / "acme-dev-en.md"
    md.write_text(BASE_PT, encoding="utf-8")
    renderer = FakeRenderer()
    _tailor(ScriptedLLM(), renderer).render_file(md)
    assert renderer.calls == [(BASE_PT, "en", tmp_path / "acme-dev-en")]
