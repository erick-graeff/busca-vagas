from busca_vagas.domain.skills import (
    Priority,
    SkillRequirement,
    SkillSettings,
    aggregate,
    area_priorities,
    known_by_ai,
    skill_slug,
)


def req(name, required=True, has=None):
    return SkillRequirement(name, required, has)


def test_slug_ignores_case_accents_and_spaces():
    assert skill_slug(" Node.JS ") == "node.js"
    assert skill_slug("Inglês") == skill_slug("ingles") == "ingles"
    assert skill_slug("C#") == "c#" and skill_slug("CI / CD") == "ci cd"


def test_aggregate_counts_priority_and_votes():
    stats = aggregate(
        {
            "a": [req("Python", has=True), req("Kafka", has=False)],
            "b": [req("python", has=True), req("Kafka", required=False, has=False)],
            "c": [req("Python", has=True), req("Azure", required=False)],
            "d": [],  # vaga sem avaliação: fora do total
        }
    )
    by = {s.slug: s for s in stats}
    assert [s.name for s in stats] == ["Python", "Kafka", "Azure"]
    assert (by["python"].priority_score, by["python"].priority) == (100, Priority.HIGH)
    assert (by["kafka"].required_in, by["kafka"].optional_in, by["kafka"].priority_score) == (1, 1, 50)
    assert (by["azure"].priority_score, by["azure"].priority) == (17, Priority.LOW)
    assert known_by_ai(by["python"]) is True and known_by_ai(by["kafka"]) is False
    assert known_by_ai(by["azure"]) is None
    assert by["kafka"].postings == ["a", "b"]


def test_aliases_and_duplicates_in_same_posting():
    settings = SkillSettings(aliases={"Amazon Web Services": "AWS"})
    [aws] = aggregate({"a": [req("Amazon Web Services", required=False), req("aws", has=True)]}, settings)
    assert (aws.name, aws.required_in, aws.optional_in, aws.has_votes) == ("AWS", 1, 0, 1)
    assert len(aws.postings) == 1


def test_priority_thresholds_are_configurable():
    [s] = aggregate({"a": [req("Go", required=False)]}, SkillSettings(high=60, medium=50))
    assert (s.priority_score, s.priority) == (50, Priority.MEDIUM)


def test_area_priority_counts_each_posting_once():
    postings = {
        "a": [req("RAG"), req("LangChain"), req("Inglês")],
        "b": [req("Retrieval", required=False), req("Inglês")],
        "c": [req("Rara"), req("Inglês")],
        "d": [req("Inglês")],
    }
    areas = {"rag": "IA/LLM", "langchain": "IA/LLM", "ingles": "Outros"}
    settings = SkillSettings(high=40, medium=20, aliases={"Retrieval": "RAG"})
    # (2 + 1) / 8 = 38: as vagas sem a área contam no total, e "Outros" não tem prioridade
    assert area_priorities(postings, areas, settings) == {"IA/LLM": Priority.MEDIUM}
