from busca_vagas.application.ports.skills import SkillsSync
from busca_vagas.application.use_cases.classify_skills import SkillClassifier
from busca_vagas.application.use_cases.skills import SkillsCatalog
from busca_vagas.domain.models import MatchResult, ScoredPosting
from busca_vagas.domain.skills import SkillLabels, SkillRequirement
from tests.application.fakes import FakeLLM, InMemoryStore
from tests.conftest import make_posting


class Board:
    def __init__(self, marks=(), labels=()):
        self._marks, self._labels = dict(marks), dict(labels)
        self.rows = []

    def marks(self):
        return self._marks

    def labels(self):
        return self._labels

    def push(self, rows, *, dry_run=False):
        self.rows = rows
        return SkillsSync()


def test_sync_pulls_marks_and_lists_frequent_skills():
    catalog = SkillsCatalog(InMemoryStore())
    for id_, names in (("1", ["Python", "Go"]), ("2", ["Python"])):
        match = MatchResult(score=1, skills=[SkillRequirement(n, True, False) for n in names])
        catalog.record(ScoredPosting(posting=make_posting(id=id_), score=1, match=match))
    catalog.rebuild()
    board = Board({"python": True, "Só no Notion": True})

    assert catalog.sync(board, dry_run=True).marks == {"Python": True}
    known = {r["name"]: (r["known"], r["known_source"]) for r in catalog.skills()}
    assert known["Python"] == (False, "ia")  # a simulação não grava

    assert catalog.sync(board).marks == {"Python": True}
    assert {r["name"]: r["listed"] for r in board.rows} == {"Python": True, "Go": False}
    catalog.rebuild()
    known = {r["name"]: (r["known"], r["known_source"]) for r in catalog.skills()}
    assert known["Python"] == (True, "voce")
    assert catalog.sync(board).marks == {}  # nada mudou


def _catalog(*postings):
    catalog = SkillsCatalog(InMemoryStore())
    for i, names in enumerate(postings):
        match = MatchResult(score=1, skills=[SkillRequirement(n, True, False) for n in names])
        catalog.record(ScoredPosting(posting=make_posting(id=str(i)), score=1, match=match))
    catalog.rebuild()
    return catalog


def test_sync_classifies_only_what_is_missing():
    catalog = _catalog(["RAG", "MCP"], ["RAG"], ["MCP"], ["Go"])
    llm = FakeLLM(
        """```json
        {"MCP": {"category": "Domain Knowledge", "area": "IA/LLM"}, "Intrusa": {"area": "Dados"}}```"""
    )
    board = Board(labels={"RAG": SkillLabels("Minha categoria", "IA/LLM")})
    classifier = SkillClassifier(llm, "{categorias} {areas}\n{habilidades}")

    assert catalog.sync(board, classifier=classifier, dry_run=True).classified == {}
    assert llm.calls == [] and "area" not in catalog.skills()[0]  # a simulação não gasta nem grava

    result = catalog.sync(board, classifier=classifier)
    assert result.classified == {"MCP": SkillLabels("Domain Knowledge", "IA/LLM")}
    assert llm.calls[0].endswith("\n- MCP")  # RAG já tem, e Go aparece em uma vaga só
    rows = {r["name"]: r for r in board.rows}
    assert rows["RAG"]["category"] == "Minha categoria"
    assert rows["MCP"]["area_priority"] == rows["RAG"]["area_priority"] == "alta"
    assert rows["Go"]["area_priority"] == ""
    catalog.rebuild()
    assert catalog.sync(board, classifier=classifier).classified == {} and len(llm.calls) == 1


def test_classification_failure_does_not_stop_the_sync():
    catalog = _catalog(["RAG"], ["RAG"])
    for llm, message in (
        (FakeLLM(fail=True), "timeout"),
        (FakeLLM("sem json"), "JSON"),
        (FakeLLM('{"RAG": {"category": "Inventada", "area": "IA/LLM"}}'), "1 habilidades"),
    ):
        board = Board()
        result = catalog.sync(board, classifier=SkillClassifier(llm, "{habilidades}"))
        assert message in result.classify_error and len(board.rows) == 1
    assert (board.rows[0]["category"], board.rows[0]["area"]) == ("", "IA/LLM")
