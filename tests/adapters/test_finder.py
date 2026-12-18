import pytest

from busca_vagas.adapters.outbound.sources import finder as module
from busca_vagas.adapters.outbound.sources.finder import CompanyPageFinder
from busca_vagas.application.ports.sources import SourceError
from tests.application.fakes import FakeSource, InMemoryStore
from tests.conftest import make_posting


class Directory:
    calls = 0

    def companies(self, platform):
        self.calls += 1
        return ["acme-tech", "outra"] if platform == "lever" else []


def test_finds_the_same_title_on_the_company_page(monkeypatch):
    gupy = [make_posting(company="cast", title="Dev Python"), make_posting(company="castor", title="Dev")]
    monkeypatch.setattr(module, "GupySource", lambda **kw: FakeSource(gupy))
    board = [make_posting(title="Sênior Dev - Backend"), make_posting(title="Dev", description="")]
    monkeypatch.setitem(module.BOARDS, "lever", lambda slug, timeout: FakeSource(board, f"lever:{slug}"))
    directory, store = Directory(), InMemoryStore()

    def find(company, title):
        posting = make_posting(company=company, title=title, description="")
        return CompanyPageFinder(directory, store).find(posting)

    assert find("Acme Tech Ltda.", "Senior Dev (Backend)") == board[0]
    assert find("CAST", "Dev Python") == gupy[0]
    assert find("CAST", "Dev") is None  # a Castor é outra empresa
    assert find("Acme Tech", "Dev") is None  # achou, mas também sem descrição
    assert directory.calls == 3  # as listas ficam guardadas

    monkeypatch.setitem(module.BOARDS, "lever", lambda slug, timeout: FakeSource([], fail=True))
    with pytest.raises(SourceError):
        find("Acme Tech", "Outro título")
