from busca_vagas.domain.hiring import guess_language
from busca_vagas.domain.resume import (
    check_tailored,
    entries,
    mask,
    split_response,
    unmask,
)
from busca_vagas.domain.rules import Keyword

BASE = """# Desenvolvedor Python

## Sobre
Desenvolvedor com 5 anos de experiência em Python e AWS.

## Experiência
### Desenvolvedor Python | ACME | 08/2024 – 11/2026
- APIs com FastAPI que reduziram em 10% o custo.

### Estagiário | ACME | 2021 – 2024
- Integrações REST.
"""

VOCAB = [Keyword("Python", ("python",), 1), Keyword("Kubernetes", ("kubernetes", "k8s"), 1)]


def test_faithful_rewrite_has_no_problems():
    tailored = BASE.replace("APIs com FastAPI", "APIs REST com FastAPI").replace(
        "## Sobre\nDesenvolvedor com", "## Sobre\nDesenvolvedor backend com"
    )
    assert check_tailored(BASE, tailored, VOCAB) == []


def test_detects_invented_facts():
    tailored = (
        BASE.replace("10%", "30%")
        .replace("Integrações REST.", "Integrações REST e deploy em Kubernetes.")
        .replace("### Estagiário | ACME | 2021 – 2024", "### Estagiário Sênior | ACME | 2021 – 2024")
        + "\n## Prêmios\n- Melhor dev.\n"
    )
    problems = check_tailored(BASE, tailored, VOCAB)
    assert any("número" in p and "30" in p for p in problems)
    assert any("Kubernetes" in p for p in problems)
    assert any("inventada" in p and "Estagiário Sênior" in p for p in problems)
    assert any("removida" in p and "Estagiário | ACME" in p for p in problems)
    assert any("seção nova" in p and "Prêmios" in p for p in problems)


def test_removed_entry_is_a_problem():
    tailored = BASE.split("### Estagiário")[0]
    assert any("removida" in p for p in check_tailored(BASE, tailored))


def test_entries_are_normalized():
    assert entries("### A  |  B |   C\n") == ["A | B | C"]


def test_split_response():
    raw = "Aqui está:\n```markdown\n# Dev\n- x\n```\nMudanças:\n- reordenei"
    markdown, notes = split_response(raw)
    assert markdown == "# Dev\n- x\n"
    assert "Mudanças" in notes and "```" not in notes
    assert split_response("sem bloco") == ("", "sem bloco")


def test_mask_roundtrip():
    terms = {"Banco Exemplo": "EMPRESA_A", "Banco": "INST_B"}
    masked = mask("Banco Exemplo e Banco", terms)
    assert masked == "EMPRESA_A e INST_B"
    assert unmask(masked, terms) == "Banco Exemplo e Banco"


def test_guess_language():
    assert guess_language("We are looking for a developer with experience in Python and AWS") == "en"
    assert guess_language("Buscamos uma pessoa desenvolvedora com experiência em Python para atuar") == "pt"
