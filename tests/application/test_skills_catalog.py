from datetime import datetime

from busca_vagas.application.ports.inbound import SearchRequest
from busca_vagas.application.use_cases.match_jobs import MatchJobs, parse_response, parse_skills
from busca_vagas.application.use_cases.search_jobs import SearchJobsService, SourceSpec
from busca_vagas.application.use_cases.skills import SkillsCatalog
from busca_vagas.domain.models import Level, MatchResult, ScoredPosting
from busca_vagas.domain.rules import SearchProfile
from busca_vagas.domain.skills import SkillRequirement
from tests.application.fakes import FakeLLM, FakeNotifier, FakeSource, InMemoryStore
from tests.conftest import make_posting

NOW = datetime(2026, 11, 25, 9, 0)
LLM_JSON = (
    '{"score": 70, "job_summary": "API", "summary": "ok", "skills": ['
    '{"name": "Python", "required": true, "candidate_has": true},'
    '{"name": "Kafka", "required": false, "candidate_has": false}]}'
)


def catalog(db=None):
    return SkillsCatalog(db if db is not None else InMemoryStore(), clock=lambda: NOW)


def scored(id_, skills, score=30):
    match = MatchResult(score=70, summary="ok", skills=skills)
    return ScoredPosting(
        posting=make_posting(id=id_, url=f"u{id_}"), score=score, matched=["Python x1"], match=match
    )


def test_parse_skills_is_tolerant():
    assert parse_skills(
        ["Go", {"name": " AWS ", "required": False, "candidate_has": "sim"}, {"x": 1}, 3]
    ) == [
        SkillRequirement("Go"),
        SkillRequirement("AWS", required=False, candidate_has=None),
    ]
    assert parse_response(LLM_JSON).skills[1] == SkillRequirement("Kafka", False, False)


def test_record_and_rebuild_tables():
    c = catalog()
    c.record(scored("1", [SkillRequirement("Python", True, True), SkillRequirement("Kafka", True, False)]))
    c.record(scored("2", [SkillRequirement("Python", True, True)]))
    rows = {r["slug"]: r for r in c.rebuild()}
    assert rows["python"]["priority"] == "alta" and rows["python"]["known"] is True
    assert rows["kafka"]["priority_score"] == 50 and rows["kafka"]["known"] is False
    assert rows["kafka"]["known_source"] == "ia"
    post = c.postings()["fake:acme:1"]
    assert post["ai"]["score"] == 70 and post["filter_score"] == 30 and len(post["skills"]) == 2
    assert post["first_seen"] == NOW.isoformat()


def test_user_mark_survives_rebuild_and_reset_returns_to_ai():
    db = InMemoryStore()
    c = catalog(db)
    c.record(scored("1", [SkillRequirement("Kafka", True, False)]))
    c.rebuild()
    c.set_known("kafka", True)
    db.data["skills"]["kafka"]["notes"] = "curso X"
    c.record(scored("2", [SkillRequirement("Kafka", True, False)]))
    [row] = c.rebuild()
    assert (row["known"], row["known_source"], row["notes"], len(row["postings"])) == (
        True,
        "voce",
        "curso X",
        2,
    )
    assert c.set_known("Kafka", None)["known"] is False


def test_failed_match_keeps_previous_evaluation():
    c = catalog()
    c.record(scored("1", [SkillRequirement("Go")]))
    failed = ScoredPosting(
        posting=make_posting(id="1", url="u1"), score=31, match=MatchResult(error="timeout")
    )
    c.record(failed)
    row = c.postings()["fake:acme:1"]
    assert row["filter_score"] == 31 and row["skills"] == [
        {"name": "Go", "required": True, "candidate_has": None}
    ]


def test_pipeline_records_notified_postings(rules):
    db, store = InMemoryStore(), InMemoryStore()
    svc = SearchJobsService(
        sources=[SourceSpec(FakeSource([make_posting()]), SearchProfile(levels=frozenset({Level.SENIOR})))],
        rules=rules,
        store=store,
        notifiers=[FakeNotifier()],
        matcher=MatchJobs(FakeLLM(LLM_JSON), store, "{title}", "cv"),
        catalog=catalog(db),
        clock=lambda: NOW,
    )
    svc.run(SearchRequest(match=True))  # sem --notify: nada gravado
    assert not db.data
    svc.run(SearchRequest(match=True, notify=True, new_only=True))
    assert list(db.data["postings"]) == ["fake:acme:1"]
    assert set(db.data["skills"]) == {"python", "kafka"}


def test_reprocess(rules):
    store = InMemoryStore()
    c = catalog()
    matcher = MatchJobs(FakeLLM(LLM_JSON), store, "{title}", "cv")
    done, failed = c.reprocess([make_posting(id="1"), make_posting(id="2", url="u2")], rules, matcher)
    assert len(done) == 2 and not failed
    assert {r["slug"]: len(r["postings"]) for r in c.skills()} == {"python": 2, "kafka": 2}


def test_rebuild_drops_orphans_but_keeps_user_marks_and_is_idempotent():
    db = InMemoryStore()
    c = SkillsCatalog(db, clock=lambda: NOW)
    c.record(scored("1", [SkillRequirement("REST APIs"), SkillRequirement("Prompt engineering")]))
    c.rebuild()
    c.set_known("Prompt engineering", False)

    from busca_vagas.domain.skills import SkillSettings

    later = SkillsCatalog(
        db,
        SkillSettings(aliases={"REST APIs": "APIs REST", "Prompt engineering": "Engenharia de prompts"}),
        clock=lambda: datetime(2026, 11, 26),
    )
    later.rebuild()
    skills = db.data["skills"]
    assert "rest apis" not in skills  # órfã da IA: removida
    assert skills["prompt engineering"]["postings"] == []  # marcada por você: mantida
    assert set(skills) == {"apis rest", "engenharia de prompts", "prompt engineering"}
    snapshot = {k: dict(v) for k, v in skills.items()}
    later.rebuild()
    assert db.data["skills"] == snapshot  # nada mudou: updated_at intacto
