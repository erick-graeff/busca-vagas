from datetime import datetime

import pytest

from busca_vagas.application.ports.inbound import SearchRequest
from busca_vagas.application.use_cases.match_jobs import MatchJobs
from busca_vagas.application.use_cases.search_jobs import SearchJobsService, SourceSpec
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
    assert report.results[0].match.error == "timeout"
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


def test_non_critical_notifier_failure_still_marks_seen(rules):
    from busca_vagas.application.ports.notifier import NotifierError

    class Optional:
        critical = False

        def notify(self, report):
            raise NotifierError("notion fora do ar")

    store = InMemoryStore()
    svc = SearchJobsService(
        sources=[SourceSpec(FakeSource([make_posting()]), PROFILE)],
        rules=rules,
        store=store,
        notifiers=[Optional(), FakeNotifier()],
        clock=lambda: datetime(2026, 11, 19, 8, 0),
    )
    report = svc.run(SearchRequest(new_only=True, notify=True))
    assert store.get("seen", "fake:acme:1")  # o Telegram não reenvia no próximo cron
    assert any("notion fora do ar" in str(e) for e in report.errors)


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
