from datetime import datetime, timedelta

from busca_vagas.application.ports.discovery import DiscoveryError
from busca_vagas.application.use_cases.discover import DiscoverCompanies
from busca_vagas.domain.models import Level
from busca_vagas.domain.rules import SearchProfile
from tests.application.fakes import InMemoryStore
from tests.conftest import make_posting

PROFILE = SearchProfile(levels=frozenset({Level.SENIOR}), remote_only=True, max_age_days=7)
NOW = datetime(2026, 12, 19, 10, 0)
GOOD = make_posting(location="Remote - Brazil", description="")
US = make_posting(location="Remote - US", country="US", description="")


class Web:
    """Listas e empresas em memória. Valor de uma empresa: vagas, None (404) ou exceção."""

    def __init__(self, **platforms):
        self.platforms = platforms
        self.probed = []

    def companies(self, platform):
        if isinstance(self.platforms[platform], Exception):
            raise self.platforms[platform]
        return list(self.platforms[platform])

    def probe(self, platform, company):
        self.probed.append(f"{platform}:{company}")
        result = self.platforms[platform][company]
        if isinstance(result, Exception):
            raise result
        return result


def discover(rules, web, store, now=NOW, **kw):
    kw.setdefault("workers", 1)  # ordem previsível; o paralelismo tem teste próprio
    return DiscoverCompanies(
        directory=web,
        prober=web,
        store=store,
        rules=rules,
        profile=PROFILE,
        platforms=list(web.platforms),
        clock=lambda: now,
        **kw,
    )


def test_keeps_only_companies_with_relevant_jobs(rules):
    old = make_posting(location="Remote", country="", published_at=datetime(2020, 1, 1))
    web = Web(lever={"br": [GOOD, US], "us": [US], "fechou": None}, ashby={"antiga": [old], "vazia": []})
    store = InMemoryStore()
    report = discover(rules, web, store).run()
    assert report.complete and report.checked == 5
    assert set(store.items("companies")) == {"lever:br", "ashby:antiga"}  # a data não conta aqui
    assert store.get("companies", "lever:br")["jobs"] == 1
    assert sorted(report.new) == ["ashby:antiga", "lever:br"]


def test_skips_when_last_sweep_is_recent(rules):
    web, store = Web(lever={"br": [GOOD]}), InMemoryStore()
    discover(rules, web, store).run()
    assert discover(rules, web, store, NOW + timedelta(hours=10)).run().skipped
    assert len(web.probed) == 1
    assert discover(rules, web, store, NOW + timedelta(hours=10)).run(force=True).complete
    web.platforms["lever"]["br"] = [US]  # parou de contratar: sai da lista
    report = discover(rules, web, store, NOW + timedelta(days=7)).run()
    assert not report.skipped and report.total_companies == 0


def test_resumes_where_it_stopped(rules):
    web, store = Web(lever={"a": [], "b": [GOOD], "c": []}), InMemoryStore()
    first = discover(rules, web, store).run(limit=2)
    assert not first.complete and first.checked == 2
    second = discover(rules, web, store, NOW + timedelta(minutes=30)).run()
    assert second.complete and web.probed == ["lever:a", "lever:b", "lever:c"]


def test_progress_survives_an_abrupt_stop(rules):
    web, store = Web(lever={"a": [], "b": KeyError("bug")}), InMemoryStore()
    try:
        discover(rules, web, store, save_every=1).run()
    except KeyError:
        pass
    web.platforms["lever"]["b"] = []
    assert discover(rules, web, store).run().checked == 1


def test_isolated_failure_keeps_company_and_outage_stops_platform(rules):
    store = InMemoryStore()
    discover(rules, Web(lever={"a": [GOOD], "b": []}), store).run()
    down = DiscoveryError("timeout")
    later = NOW + timedelta(days=7)
    assert discover(rules, Web(lever={"a": down, "b": []}), store, later).run().complete
    assert store.get("companies", "lever:a")  # uma falha não tira a empresa da lista

    outage = Web(lever={c: down for c in "abcde"}, ashby={"x": []})
    report = discover(rules, outage, store, later + timedelta(days=7), max_failures=3).run()
    assert not report.complete and "3 falhas seguidas" in report.errors[0]
    assert "ashby:x" in outage.probed
    back = Web(lever={c: [] for c in "abcde"}, ashby={"x": []})
    assert discover(rules, back, store, later + timedelta(days=7, minutes=30)).run().complete
    assert len(back.probed) == 5  # as cinco de novo; a ashby já estava pronta


def test_directory_failure_does_not_finish_the_sweep(rules):
    store = InMemoryStore()
    report = discover(rules, Web(lever=DiscoveryError("fora do ar"), ashby={"x": []}), store).run()
    assert not report.complete and report.errors == ["lever: fora do ar"]


def test_parallel_workers_check_each_company_once(rules):
    names = [f"c{i}" for i in range(200)]
    web = Web(lever={n: [GOOD] if i % 10 == 0 else [] for i, n in enumerate(names)}, ashby={"x": []})
    store = InMemoryStore()
    report = discover(rules, web, store, workers=4).run()
    assert report.complete and report.checked == 201 and report.total_companies == 20
    assert sorted(web.probed) == sorted([f"lever:{n}" for n in names] + ["ashby:x"])


def test_parallel_outage_keeps_companies_pending(rules):
    web = Web(lever={f"c{i}": DiscoveryError("timeout") for i in range(100)})
    store = InMemoryStore()
    report = discover(rules, web, store, workers=4, max_failures=5).run()
    assert not report.complete and len(report.errors) == 1 and len(web.probed) < 12
    assert store.get("discover", "state")["done"]["lever"] == []
