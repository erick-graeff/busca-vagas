from busca_vagas.application.ports.skills import SkillsSync
from busca_vagas.application.use_cases.skills import SkillsCatalog
from busca_vagas.domain.models import MatchResult, ScoredPosting
from busca_vagas.domain.skills import SkillRequirement
from tests.application.fakes import InMemoryStore
from tests.conftest import make_posting


class Board:
    def __init__(self, marks):
        self._marks = marks
        self.rows = []

    def marks(self):
        return self._marks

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
