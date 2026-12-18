from dataclasses import replace
from datetime import datetime

import pytest

from busca_vagas.application.ports.inbound import SearchRequest
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.application.use_cases.match_jobs import MatchJobs
from busca_vagas.application.use_cases.search_jobs import SearchJobsService, SourceSpec, TriageSpec
from busca_vagas.domain.areas import JobArea
from busca_vagas.domain.models import Level
from busca_vagas.domain.rules import SearchProfile
from tests.application.fakes import FakeLLM, FakeNotifier, FakeSource, InMemoryStore
from tests.conftest import make_posting

PROFILE = SearchProfile(levels=frozenset({Level.SENIOR}))


def service(rules, postings=None, *, store=None, llm=None, sources=None, notifier=None, reporter=None):
    store = store if store is not None else InMemoryStore()
    sources = sources or [SourceSpec(FakeSource(postings or []), PROFILE)]
    matcher = MatchJobs(llm, store, "{title}\n{curriculo}", "cv") if llm else None
    return SearchJobsService(
        sources=sources,
        rules=rules,
        store=store,
        reporters=[reporter] if reporter else [],
        notifiers=[notifier] if notifier else [],
        matcher=matcher,
        clock=lambda: datetime(2026, 11, 19, 8, 0),
    )


def test_end_to_end_with_fixture(rules, profile, ciandt_postings):
    svc = service(rules, sources=[SourceSpec(FakeSource(ciandt_postings), profile)])
    report = svc.run(SearchRequest())
    assert report.total_fetched == 107
    assert [r.score for r in report.results] == [35, 34, 20, 16, 15]


def test_new_only_and_seen_tracking(rules):
    store = InMemoryStore()
    first = [make_posting(id="1")]
    assert len(service(rules, first, store=store).run(SearchRequest(new_only=True, notify=True)).results) == 1

    both = [make_posting(id="1"), make_posting(id="2", url="u2")]
    report = service(rules, both, store=store).run(SearchRequest(new_only=True, notify=True))
    assert [r.posting.id for r in report.results] == ["2"]
    assert report.new_keys == {"fake:acme:2"}
    assert store.get("seen", "fake:acme:1") == {"first_seen": "2026-11-19T08:00:00"}


def test_without_notify_nothing_is_marked_seen(rules):
    store = InMemoryStore()
    service(rules, [make_posting()], store=store).run(SearchRequest(new_only=True))
    assert not store.data.get("seen")  # execução manual não consome as vagas do cron


def test_without_new_only_reports_everything_but_flags_new(rules):
    store = InMemoryStore()
    service(rules, [make_posting(id="1")], store=store).run(SearchRequest(notify=True))
    report = service(rules, [make_posting(id="1"), make_posting(id="2")], store=store).run(SearchRequest())
    assert len(report.results) == 2
    assert [r.posting.id for r in report.new_results] == ["2"]


def test_failed_match_is_not_marked_seen(rules):
    store = InMemoryStore()
    report = service(rules, [make_posting()], store=store, llm=FakeLLM(fail=True)).run(
        SearchRequest(match=True, new_only=True, notify=True)
    )
    assert report.results == [] and report.pending == 1  # fica na fila, não é enviada sem nota
    assert report.errors
    assert not store.has("seen", "fake:acme:1")  # será retentada no próximo cron


def test_match_attaches_result(rules):
    report = service(rules, [make_posting()], llm=FakeLLM()).run(SearchRequest(match=True))
    assert report.results[0].match.score == 80


def test_match_without_matcher_is_an_error(rules):
    with pytest.raises(ValueError):
        service(rules, [make_posting()]).run(SearchRequest(match=True))


def test_source_failure_does_not_stop_other_sources(rules):
    sources = [
        SourceSpec(FakeSource([], name="fake:down", fail=True), PROFILE),
        SourceSpec(FakeSource([make_posting()]), PROFILE),
    ]
    report = service(rules, sources=sources).run(SearchRequest())
    assert len(report.results) == 1
    assert [str(e) for e in report.errors] == ["fake:down: fora do ar"]


def test_dedupe_across_sources(rules):
    p = make_posting()
    sources = [SourceSpec(FakeSource([p], name="a"), PROFILE), SourceSpec(FakeSource([p], name="b"), PROFILE)]
    assert len(service(rules, sources=sources).run(SearchRequest()).results) == 1


def test_notifiers_only_with_notify_reporters_always(rules):
    reporter, notifier = FakeNotifier(), FakeNotifier()
    svc = service(rules, [make_posting()], reporter=reporter, notifier=notifier)
    svc.run(SearchRequest())
    assert len(reporter.reports) == 1 and notifier.reports == []
    svc.run(SearchRequest(notify=True))
    assert len(reporter.reports) == 2 and len(notifier.reports) == 1


def test_failed_notification_keeps_postings_unseen(rules):
    from busca_vagas.application.ports.notifier import NotifierError

    class Failing:
        def notify(self, report):
            raise NotifierError("fora do ar")

    store, reporter = InMemoryStore(), FakeNotifier()
    svc = service(rules, [make_posting()], store=store, notifier=Failing(), reporter=reporter)
    report = svc.run(SearchRequest(notify=True))
    assert any("fora do ar" in str(e) for e in report.errors)
    assert reporter.reports[0].errors == report.errors  # o relatório local mostra a falha
    assert report.new_keys and not store.data.get("seen")  # volta no próximo cron
    assert svc.run(SearchRequest()).new_keys == report.new_keys


def test_issue_alerted_once_until_resolved(rules):
    down = FakeSource([], fail=True, name="fake:down")
    up = FakeSource([make_posting()], name="fake:up")
    store, notifier = InMemoryStore(), FakeNotifier()

    def run(sources):
        svc = service(
            rules, store=store, notifier=notifier, sources=[SourceSpec(s, PROFILE) for s in sources]
        )
        return svc.run(SearchRequest(notify=True))

    first = run([down, up])
    assert [i.subject for i in first.new_issues] == ["fake:down"]
    second = run([down, up])
    assert second.errors and second.new_issues == [] and second.resolved == []  # não repete
    third = run([up])
    assert third.new_issues == [] and third.resolved == ["fake:down"]  # avisa que voltou
    assert run([up]).resolved == []


def test_alert_failure_dedupes_and_needs_delivery():
    from busca_vagas.application.ports.inbound import Issue
    from busca_vagas.application.ports.notifier import NotifierError
    from busca_vagas.application.use_cases.alerts import AlertFailure, AlertState

    class Failing:
        def notify(self, report):
            raise NotifierError("x")

    store = InMemoryStore()
    issue = Issue("configuração", "JSON inválido")
    assert AlertFailure([Failing()], store).alert(issue) is False  # não entregou: tenta de novo depois
    notifier = FakeNotifier()
    alert = AlertFailure([notifier], store)
    assert alert.alert(issue) is True and alert.alert(issue) is False
    assert notifier.reports[0].issues_to_alert == [issue] and notifier.reports[0].results == []
    assert AlertState(store).diff([]) == ([], ["configuração"])  # a próxima busca boa avisa que resolveu


def test_each_notifier_gets_each_posting_once(rules):
    from busca_vagas.application.ports.notifier import NotifierError

    class Notion(FakeNotifier):
        type, critical, down = "notion", False, True

        def notify(self, report):
            if self.down:
                raise NotifierError("notion fora do ar")
            super().notify(report)

    store, notion, telegram = InMemoryStore(), Notion(), FakeNotifier()

    def run(postings):
        return SearchJobsService(
            sources=[SourceSpec(FakeSource(postings), PROFILE)],
            rules=rules,
            store=store,
            notifiers=[notion, telegram],
        ).run(SearchRequest(new_only=True, notify=True))

    assert any("notion fora do ar" in str(e) for e in run([make_posting()]).errors)
    assert len(telegram.reports[0].new_results) == 1 and not store.has("seen", "fake:acme:1")
    notion.down = False
    run([])  # a vaga já saiu da fonte, mas ainda chega ao Notion
    assert len(notion.reports[0].new_results) == 1
    assert telegram.reports[1].results == []  # o Telegram não recebe de novo
    assert store.has("seen", "fake:acme:1") and store.items("pipeline") == {}


class ScriptedLLM(FakeLLM):
    """Falha quando o título está em `broken`; `quota` = quantas respostas antes de a cota acabar."""

    def __init__(self, broken=(), quota=None):
        super().__init__()
        self.broken, self.quota = set(broken), quota

    def complete(self, prompt):
        self.fail = prompt.split("\n")[0] in self.broken or self.quota == 0
        if self.quota:
            self.quota -= 1
        return super().complete(prompt)


def _jobs(n):
    return [make_posting(id=str(i), title=f"Senior Python Developer {i}") for i in range(n)]


CRON = SearchRequest(match=True, new_only=True, notify=True)


def test_ai_quota_ends_and_the_next_run_continues(rules):
    store, llm = InMemoryStore(), ScriptedLLM(quota=2)
    first = service(rules, _jobs(10), store=store, llm=llm).run(CRON)
    assert len(first.results) == 2 and first.pending == 8
    assert len(llm.calls) == 5  # 2 avaliadas e 3 falhas seguidas: não insiste nas outras
    assert len(first.errors) == 1
    llm.quota = None
    second = service(rules, [], store=store, llm=llm).run(CRON)  # nem precisa estar na fonte
    assert len(second.results) == 8 and second.pending == 0
    assert len(store.items("seen")) == 10 and store.items("pipeline") == {}


def test_broken_postings_do_not_block_the_queue(rules):
    broken = [p.title for p in _jobs(3)]
    store, llm = InMemoryStore(), ScriptedLLM(broken)
    service(rules, _jobs(5), store=store, llm=llm).run(CRON)  # as 3 primeiras falham em sequência
    assert len(service(rules, [], store=store, llm=llm).run(CRON).results) == 2
    for i in range(10, 15):  # com a IA respondendo a outras, as que só falham saem sem nota
        service(
            rules, [make_posting(id=str(i), title=f"Senior Python Developer {i}")], store=store, llm=llm
        ).run(CRON)
    assert store.items("pipeline") == {} and store.has("seen", "fake:acme:0")


def test_stops_at_the_time_limit(rules):
    minutes = iter(range(0, 1000, 10))  # cada consulta ao relógio avança 10 minutos
    store = InMemoryStore()
    svc = SearchJobsService(
        sources=[SourceSpec(FakeSource(_jobs(10)), PROFILE)],
        rules=rules,
        store=store,
        matcher=MatchJobs(FakeLLM(), store, "{title}", "cv"),
        monotonic=lambda: next(minutes) * 60,
    )
    report = svc.run(CRON)
    assert len(report.results) == 2 and report.pending == 8


def test_description_comes_from_the_company_page(rules):
    from dataclasses import replace

    from busca_vagas.application.ports.sources import SourceError

    titles = {"1": "Senior Software Developer", "2": "Senior Backend Developer", "3": "Senior Developer"}
    alerts = [make_posting(source="linkedin", id=i, title=t, description="") for i, t in titles.items()]
    down = make_posting(source="linkedin", id="4", title="Senior Software Engineer Developer", description="")

    class Finder:
        def find(self, posting):
            if posting.id == "4":
                raise SourceError("fora do ar")
            text = {"1": "Python e AWS", "2": "Só Ruby"}.get(posting.id)
            return replace(posting, source="lever", description=text) if text else None

    store, llm = InMemoryStore(), FakeLLM()
    profile = replace(PROFILE, allow_missing_description=True)
    report = SearchJobsService(
        sources=[SourceSpec(FakeSource([*alerts, down]), profile)],
        rules=rules,
        store=store,
        matcher=MatchJobs(llm, store, "{title}", "cv"),
        finder=Finder(),
    ).run(CRON)
    assert {r.posting.key: r.title_only for r in report.results} == {
        "lever:acme:1": False,  # achada, avaliada com a descrição
        "linkedin:acme:3": True,  # não achada: segue só com o título
    }
    assert len(llm.calls) == 1 and report.pending == 1  # a 4 tenta de novo na próxima
    assert store.get("seen", "linkedin:acme:1")["same_as"] == "lever:acme:1"
    assert "discarded" in store.get("seen", "linkedin:acme:2")


def test_discovered_sources_only_alert_when_most_fail(rules):
    def run(*failures):
        specs = [
            SourceSpec(FakeSource([], f"lever:{i}", fail=f), PROFILE, discovered=True)
            for i, f in enumerate(failures)
        ]
        return service(rules, sources=specs).run(SearchRequest()).errors

    assert run(True, False, False) == []
    [issue] = run(True, True, False)
    assert issue.subject == "empresas do discover"


def test_sources_run_in_parallel_and_keep_config_order(rules):
    import threading

    both = threading.Barrier(2, timeout=5)  # só passa se as duas fontes rodarem ao mesmo tempo

    class Meeting(FakeSource):
        def fetch(self):
            both.wait()
            return super().fetch()

    first, second = make_posting(description="Python, AWS"), make_posting(description="Python")
    for names in (("lever:a", "lever:b"), ("lever:a", "ashby:b")):
        specs = [SourceSpec(Meeting([p], n), PROFILE) for p, n in zip((first, second), names, strict=True)]
        report = service(rules, sources=specs).run(SearchRequest())
        assert [r.posting.description for r in report.results] == ["Python, AWS"]


def test_requests_per_platform_are_limited(rules):
    import threading
    import time

    lock, running, peak = threading.Lock(), 0, 0

    class Slow(FakeSource):
        def fetch(self):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.01)
            with lock:
                running -= 1
            return []

    service(rules, sources=[SourceSpec(Slow([], f"lever:{i}"), PROFILE) for i in range(20)]).run(
        SearchRequest()
    )
    assert 1 < peak <= 4


def test_postings_without_description(rules):
    from dataclasses import replace

    alerts = replace(PROFILE, allow_missing_description=True)
    postings = [
        make_posting(id="1", company="Cast", title="Senior Software Developer", description=""),
        make_posting(id="2", company="Cast", title="Senior Sales Developer", description=""),
        make_posting(id="3", company="ACME Inc.", title="Senior Python Developer", description=""),
    ]
    full = make_posting(id="9", company="acme-inc", source="lever")
    specs = [SourceSpec(FakeSource(postings), alerts), SourceSpec(FakeSource([full], "lever:x"), PROFILE)]
    store, llm = InMemoryStore(), FakeLLM()
    report = service(rules, sources=specs, store=store, llm=llm).run(SearchRequest(match=True, notify=True))
    # a 2 cai pelo título; a 3 já veio com descrição de outra fonte
    assert [(r.posting.id, r.title_only) for r in report.results] == [("9", False), ("1", True)]
    assert len(llm.calls) == 1 and report.results[1].match is None  # sem descrição, sem nota da IA
    assert store.has("seen", postings[0].key)  # avisada uma vez só
    strict = [SourceSpec(FakeSource(postings[:1]), PROFILE)]
    assert service(rules, sources=strict).run(SearchRequest()).results == []


def test_free_quota_pauses_the_ai_until_it_is_back(rules):
    from datetime import timedelta

    from busca_vagas.application.ports.llm import LLMError

    class Limited(FakeLLM):
        left = 1

        def complete(self, prompt):
            if self.left == 0:
                self.calls.append(prompt)
                raise LLMError("Free usage limit reached", retry_after=3600)
            self.left -= 1
            return super().complete(prompt)

    store, llm, start = InMemoryStore(), Limited(), datetime(2026, 12, 15, 17, 0)

    def run(minutes):
        return SearchJobsService(
            sources=[SourceSpec(FakeSource(_jobs(4)), PROFILE)],
            rules=rules,
            store=store,
            matcher=MatchJobs(llm, store, "{title}", "cv"),
            clock=lambda: start + timedelta(minutes=minutes),
        ).run(CRON)

    first = run(0)
    assert (len(first.results), first.pending, len(llm.calls)) == (1, 3, 2)  # uma recusa basta
    assert "15/12 18:00" in str(first.errors[0])
    paused = run(30)
    assert paused.errors and len(llm.calls) == 2  # nem tenta; o aviso continua ativo (não repete)
    assert all(i["attempts"] == 0 for i in store.items("pipeline").values())
    llm.left = 10
    assert len(run(61).results) == 3 and store.items("pipeline") == {}


def test_each_problem_of_a_source_is_its_own_issue(rules):
    from busca_vagas.application.ports.sources import SourceError

    class Expiring(FakeSource):
        def fetch(self):
            raise SourceError("a · b", [make_posting()], {"": "formato novo", "prazo": "vence amanhã"})

    report = service(rules, sources=[SourceSpec(Expiring([], "mail:x"), PROFILE)]).run(SearchRequest())
    assert [(i.subject, i.message) for i in report.errors] == [
        ("mail:x", "formato novo"),
        ("prazo", "vence amanhã"),
    ]
    assert len(report.results) == 1


class FakeTriage(FakeSource):
    def __init__(self, postings, fail_reject=False):
        super().__init__(postings, name="notion:triagem")
        self.rejected = {}
        self._fail_reject = fail_reject

    def reject(self, reasons):
        if self._fail_reject:
            raise SourceError("fora do ar")
        self.rejected |= reasons


def test_triage_rejections_go_back_with_the_reason(rules):
    triage = FakeTriage(
        [
            make_posting(id="ok"),
            make_posting(id="java", title="Senior Java Developer", description="Java"),
            make_posting(id="hibrida", workplace_type="hybrid"),
            make_posting(id="sem-python", title="Senior Developer", description="Ruby"),
        ]
    )
    svc = service(rules, sources=[TriageSpec(triage, replace(PROFILE, remote_only=True))])
    svc.run(SearchRequest())
    assert triage.rejected == {}  # sem --notify é só consulta
    report = svc.run(SearchRequest(notify=True))
    assert [r.posting.id for r in report.results] == ["ok"]
    assert triage.rejected == {
        "fake:acme:java": "o título cita 'Java'",
        "fake:acme:hibrida": "não é remota",
        "fake:acme:sem-python": "o texto não cita Python",
    }


def test_triage_posting_already_seen_is_evaluated_again(rules):
    """Ex.: chegou antes só com o título, e a pessoa colou a descrição na linha."""
    store = InMemoryStore()
    store.set("seen", "fake:acme:1", {"first_seen": "2026-11-01T08:00:00"})
    sources = [
        SourceSpec(FakeSource([make_posting(description="")]), PROFILE),
        TriageSpec(FakeTriage([make_posting(description="Python colado")]), PROFILE),
    ]
    report = service(rules, sources=sources, store=store).run(SearchRequest(new_only=True, notify=True))
    assert [r.posting.description for r in report.results] == ["Python colado"]


def test_failed_rejection_is_a_warning(rules):
    triage = FakeTriage([make_posting(workplace_type="hybrid")], fail_reject=True)
    svc = service(rules, sources=[TriageSpec(triage, replace(PROFILE, remote_only=True))])
    report = svc.run(SearchRequest(notify=True))
    assert [str(e) for e in report.errors] == ["notion:triagem: vagas reprovadas: fora do ar"]


def test_triage_waiting_for_the_ai_is_not_rejected_or_duplicated(rules):
    store, triage = InMemoryStore(), FakeTriage([make_posting()])
    request = SearchRequest(match=True, new_only=True, notify=True)
    for _ in range(2):
        svc = service(rules, sources=[TriageSpec(triage, PROFILE)], store=store, llm=FakeLLM(fail=True))
        assert svc.run(request).pending == 1
    assert triage.rejected == {}


class AreaLLM(FakeLLM):
    """A área é a primeira palavra do título."""

    def complete(self, prompt):
        self.calls.append(prompt)
        return f'{{"score": 70, "area": "{prompt.split()[0]}"}}'


def _by_area(rules, sources, store, notifier=None):
    return SearchJobsService(
        sources=sources,
        rules=rules,
        store=store,
        notifiers=[notifier] if notifier else [],
        matcher=MatchJobs(AreaLLM(), store, "{title}", "cv"),
        areas=frozenset({JobArea.SOFTWARE, JobArea.AI}),
    )


AREA_POSTINGS = [
    make_posting(id=area, title=f"{area} Senior Python Developer")
    for area in ("software", "ia", "seguranca", "xyz")
]


def test_postings_of_other_areas_are_discarded_after_the_ai(rules):
    store, notifier = InMemoryStore(), FakeNotifier()
    request = SearchRequest(match=True, new_only=True, notify=True)
    sources = [SourceSpec(FakeSource(AREA_POSTINGS), PROFILE)]
    report = _by_area(rules, sources, store, notifier).run(request)
    # uma área que a IA inventou não descarta: na dúvida, a vaga aparece
    assert {r.posting.id for r in notifier.reports[0].results} == {"software", "ia", "xyz"}
    assert [(d.posting.id, d.reason) for d in report.discarded] == [
        ("seguranca", "a área, segundo a IA, é segurança")
    ]
    assert store.get("seen", "fake:acme:seguranca")["discarded"] == "a área, segundo a IA, é segurança"
    assert store.items("pipeline") == {}
    again = _by_area(rules, sources, store, notifier).run(request)
    assert (again.results, again.discarded) == ([], [])


def test_area_also_applies_without_notify(rules):
    store = InMemoryStore()
    sources = [SourceSpec(FakeSource(AREA_POSTINGS), PROFILE)]
    report = _by_area(rules, sources, store).run(SearchRequest(match=True))
    assert {r.posting.id for r in report.results} == {"software", "ia", "xyz"}
    assert [d.posting.id for d in report.discarded] == ["seguranca"]
    assert store.items("seen") == {}


def test_triage_of_another_area_goes_back_with_the_reason(rules):
    store, notifier = InMemoryStore(), FakeNotifier()
    request = SearchRequest(match=True, new_only=True, notify=True)
    posting = AREA_POSTINGS[2]
    broken = [TriageSpec(FakeTriage([posting], fail_reject=True), PROFILE)]
    report = _by_area(rules, broken, store, notifier).run(request)
    assert (report.results, report.discarded, report.pending) == ([], [], 1)  # espera para responder

    triage = FakeTriage([posting])
    report = _by_area(rules, [TriageSpec(triage, PROFILE)], store, notifier).run(request)
    assert triage.rejected == {posting.key: "a área, segundo a IA, é segurança"}
    assert (report.results, report.pending) == ([], 0)
    assert store.items("pipeline") == {}
