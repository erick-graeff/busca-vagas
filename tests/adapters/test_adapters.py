import json
from pathlib import Path

import pytest

from busca_vagas.adapters.outbound.llm.opencode_cli import OpencodeCLI
from busca_vagas.adapters.outbound.sources.cached import CachedSource
from busca_vagas.adapters.outbound.storage.json_store import JsonStore
from tests.application.fakes import FakeSource
from tests.conftest import make_posting


def test_lever_parse(ciandt_postings, lever_raw):
    p = ciandt_postings[0]
    assert p.source == "lever" and p.company == "ciandt"
    assert p.id == lever_raw[0]["id"]
    assert p.key == f"lever:ciandt:{lever_raw[0]['id']}"
    assert p.workplace_type == "remote" and p.country == "BR"
    assert p.description == lever_raw[0]["descriptionBodyPlain"]


def test_opencode_extract_text():
    stdout = "\n".join(
        [
            json.dumps({"type": "step_start"}),
            json.dumps({"type": "text", "part": {"text": '{"score":'}}),
            json.dumps({"type": "text", "part": {"text": " 1}"}}),
            "lixo não-json",
            json.dumps({"type": "step_finish"}),
        ]
    )
    assert OpencodeCLI._extract_text(stdout) == '{"score": 1}'


def test_json_store_roundtrip(tmp_path):
    JsonStore(tmp_path).set("seen", "k", {"first_seen": "x"})
    store = JsonStore(tmp_path)  # nova instância lê do disco
    assert store.has("seen", "k") and store.get("seen", "k") == {"first_seen": "x"}
    assert not store.has("seen", "outra")
    assert [p.name for p in tmp_path.iterdir()] == ["seen.json"]  # sem temporários sobrando


def test_cached_source(tmp_path):
    store = JsonStore(tmp_path)
    CachedSource(FakeSource([make_posting()]), store).fetch()  # popula o cache

    offline = FakeSource([], fail=True)  # se consultar a fonte, falha
    assert CachedSource(offline, store).fetch() == [make_posting()]

    fresh = FakeSource([make_posting(id="2")])
    assert [p.id for p in CachedSource(fresh, store, refresh=True).fetch()] == ["2"]


# --- Gupy -----------------------------------------------------------------------------------

GUPY_API = json.loads(
    (Path(__file__).parent.parent / "fixtures" / "gupy_api_python.json").read_text(encoding="utf-8")
)


def gupy_row(n: int, **overrides):
    """Vaga no formato da API da Gupy, com id e empresa distintos por `n`."""
    row = dict(GUPY_API["data"][0])
    row.update(id=n, jobUrl=f"https://empresa{n}.gupy.io/job/{n}", careerPageName=f"Empresa {n}")
    row.update(overrides)
    return row


def test_gupy_extract_and_parse():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    source = GupySource(["python"])
    postings = [source.parse(j) for j in GupySource.extract_jobs(GUPY_API)]
    assert len(postings) == 3
    p = next(p for p in postings if p.company == "deliverit")
    assert p.key.startswith("gupy:deliverit:") and p.id.isdigit()
    assert p.workplace_type == "remote" and p.published_at.tzinfo is not None
    assert "<" not in p.description and "&nbsp;" not in p.description
    assert p.url.startswith("https://deliverit.gupy.io/job/")


def test_gupy_drops_confidential_postings():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    source = GupySource(["python"])
    assert source.parse(gupy_row(1, careerPageName="Confidencial")) is None
    assert source.parse(gupy_row(2, jobUrl="https://vagasconfidenciais.gupy.io/job/2")) is None
    assert source.parse(gupy_row(3, isConfidentialCareerPage=True)) is None
    assert source.parse(gupy_row(4, jobUrl="https://evil.example.com/job/4")) is None
    assert source.parse(gupy_row(5)) is not None


def test_gupy_params_and_options():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    s = GupySource.from_options(
        {"terms": ["desenvolvedor python"], "workplace_types": ["remote", "hybrid"], "state": "SC"}
    )
    assert s.params("desenvolvedor python", 2) == {
        "jobName": "desenvolvedor python",
        "offset": "200",
        "limit": "100",
        "workplaceType": "remote,hybrid",
        "state": "SC",
    }
    with pytest.raises(ValueError, match="terms"):
        GupySource.from_options({})
    with pytest.raises(ValueError, match="workplace_types"):
        GupySource.from_options({"terms": ["x"], "workplace_types": ["home"]})
    with pytest.raises(ValueError, match="max_pages"):
        GupySource.from_options({"terms": ["x"], "max_pages": 0})
    with pytest.raises(ValueError, match="since_days"):
        GupySource.from_options({"terms": ["x"], "since_days": 0})


def test_gupy_api_change_is_a_source_error():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource
    from busca_vagas.application.ports.sources import SourceError

    with pytest.raises(SourceError, match="mudou a API"):
        GupySource.extract_jobs({"erro": "x"})


def test_gupy_paginates_until_short_page_and_dedupes(monkeypatch):
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    calls = []

    def search(term, page):
        calls.append((term, page))
        start = page * 100
        return [gupy_row(n) for n in range(start, start + (100 if page == 0 else 30))]

    source = GupySource(["python", "backend"], max_pages=5, delay=0)
    monkeypatch.setattr(source, "_search", search)
    assert len(source.fetch()) == 130  # os dois termos trazem as mesmas vagas
    assert calls == [("python", 0), ("python", 1), ("backend", 0), ("backend", 1)]


def test_gupy_respects_max_pages(monkeypatch):
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    source = GupySource(["python"], max_pages=2, delay=0)
    pages = []

    def search(term, page):
        pages.append(page)
        return [gupy_row(page * 100 + n) for n in range(100)]

    monkeypatch.setattr(source, "_search", search)
    assert len(source.fetch()) == 200 and pages == [0, 1]


def test_gupy_since_days_filters_and_stops_early(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    now = datetime.now(UTC)
    recent, old = (now - timedelta(days=1)).isoformat(), (now - timedelta(days=30)).isoformat()
    pages = {
        0: [gupy_row(n, publishedDate=recent if n < 50 else old) for n in range(100)],
        1: [gupy_row(100 + n, publishedDate=old) for n in range(100)],
    }
    seen = []
    source = GupySource(["python"], max_pages=5, since_days=7, delay=0)
    monkeypatch.setattr(source, "_search", lambda term, page: seen.append(page) or pages.get(page, []))
    assert len(source.fetch()) == 50
    assert seen == [0, 1]  # a página 1 é toda antiga: não pede a 2


def test_cached_source_roundtrips_published_at(tmp_path):
    from datetime import UTC, datetime

    when = datetime(2026, 11, 19, 14, 25, tzinfo=UTC)
    store = JsonStore(tmp_path)
    CachedSource(FakeSource([make_posting(published_at=when)]), store).fetch()
    [cached] = CachedSource(FakeSource([]), store).fetch()  # lê do cache (nova instância)
    assert cached.published_at == when


# --- Greenhouse, Ashby, SmartRecruiters, InHire --------------------------------------------


def _fixture(name: str):
    return json.loads((Path(__file__).parent.parent / "fixtures" / name).read_text(encoding="utf-8"))


def test_greenhouse_parse():
    from busca_vagas.adapters.outbound.sources.greenhouse import GreenhouseSource

    source = GreenhouseSource("ebanx")
    curitiba, sao_paulo, london = (source.parse(j) for j in _fixture("greenhouse_ebanx.json")["jobs"])
    assert curitiba.key == "greenhouse:ebanx:7696763003"
    assert curitiba.country == "BR" and curitiba.workplace_type == "onsite"
    assert curitiba.team == "Data & AI" and curitiba.published_at.tzinfo is not None
    assert "<p>" not in curitiba.description and "&lt;" not in curitiba.description
    assert "EBANX" in curitiba.description
    assert sao_paulo.country == "BR" and sao_paulo.workplace_type == ""
    assert london.country == "GB"


def test_greenhouse_fetch_uses_content_param(monkeypatch):
    from busca_vagas.adapters.outbound.sources import greenhouse

    calls = []

    def fake_get_json(url, **kwargs):
        calls.append((url, kwargs.get("params")))
        return _fixture("greenhouse_ebanx.json")

    monkeypatch.setattr(greenhouse, "get_json", fake_get_json)
    assert len(greenhouse.GreenhouseSource("ebanx").fetch()) == 3
    assert calls == [("https://boards-api.greenhouse.io/v1/boards/ebanx/jobs", {"content": "true"})]


def test_ashby_parse_and_skips_unlisted(monkeypatch):
    from busca_vagas.adapters.outbound.sources import ashby

    data = _fixture("ashby_nubank.json")
    data["jobs"][1]["isListed"] = False
    monkeypatch.setattr(ashby, "get_json", lambda url, **kw: data)
    postings = ashby.AshbySource("nubank").fetch()
    assert [p.country for p in postings] == ["BR", "MX"]
    first = postings[0]
    assert first.key.startswith("ashby:nubank:") and first.workplace_type == "hybrid"
    assert first.url.startswith("https://jobs.ashbyhq.com/nubank/") and first.apply_url.endswith(
        "/application"
    )
    assert first.description.startswith("ABOUT NU") and first.published_at is not None


def test_smartrecruiters_lists_with_filters_and_fetches_details(monkeypatch):
    from busca_vagas.adapters.outbound.sources import smartrecruiters

    data = _fixture("smartrecruiters_bosch.json")
    calls = []

    def fake_get_json(url, params=None, **kwargs):
        calls.append((url, params))
        return data["list"] if params else data["detail"]

    monkeypatch.setattr(smartrecruiters, "get_json", fake_get_json)
    source = smartrecruiters.SmartRecruitersSource.from_options(
        {"company": "BoschGroup", "country": "BR", "query": "software", "max_details": 1}
    )
    source.throttle.delay = 0
    first, second = source.fetch()
    list_url, params = calls[0]
    assert list_url.endswith("/companies/BoschGroup/postings")
    assert params == {"limit": "100", "offset": "0", "country": "br", "q": "software"}
    assert len(calls) == 2  # listagem + 1 detalhe (max_details=1)
    assert first.country == "BR" and first.workplace_type == "hybrid"
    assert first.url.startswith("https://jobs.smartrecruiters.com/BoschGroup/")
    assert first.description and "<" not in first.description
    assert second.description == "" and second.url.startswith("https://jobs.smartrecruiters.com/")


def test_inhire_fetches_list_and_details(monkeypatch):
    from busca_vagas.adapters.outbound.sources import inhire

    data = _fixture("inhire_dock.json")
    calls = []

    def fake_get_json(url, headers=None, **kwargs):
        calls.append((url, headers))
        return data["list"] if url == inhire.API_URL else data["detail"]

    monkeypatch.setattr(inhire, "get_json", fake_get_json)
    source = inhire.InhireSource("dock", max_details=2, delay=0)
    postings = source.fetch()
    assert len(postings) == 3 and len(calls) == 3  # listagem + 2 detalhes
    assert all(h == {"X-Tenant": "dock"} for _, h in calls)
    first = postings[0]
    assert first.title == "Líder / Coordenador de Monitoramento"
    assert first.country == "BR" and first.workplace_type == "onsite"
    assert first.url == f"https://dock.inhire.app/vagas/{first.id}/lider-coordenador-de-monitoramento"
    assert first.description and first.published_at is not None
    assert postings[2].description == ""
    with pytest.raises(ValueError, match="company"):
        inhire.InhireSource.from_options({"company": "../x"})


def test_common_helpers():
    from busca_vagas.adapters.outbound.sources._common import (
        country_code,
        country_from_text,
        normalize_workplace,
        workplace_from_text,
    )

    assert [normalize_workplace(v) for v in ("Remote", "OnSite", "on-site", "Híbrido", "x", None)] == [
        "remote",
        "onsite",
        "onsite",
        "hybrid",
        "",
        "",
    ]
    assert workplace_from_text("Remote - Brazil") == "remote"
    assert workplace_from_text("São Paulo") == ""
    assert country_code("Brazil") == country_code("br") == country_code("BRA") == "BR"
    assert country_from_text("Remote - Brazil") == "BR"
    assert country_from_text("Barueri, SP, BR") == "BR"
    assert country_from_text("Remote - LATAM") == ""
    assert country_from_text("Brazil or Mexico") == ""  # vários países: desconhecido


# --- Currículo: Markdown -> HTML -> PDF ---------------------------------------------------


def test_resume_markdown_to_html():
    from busca_vagas.adapters.outbound.resume.html_pdf import markdown_to_html

    headline, body = markdown_to_html(
        "# Dev **Python**\n\n## Sobre\nTexto com <script> e [link](https://x.dev).\ncontinua\n\n"
        "## Experiência\n### Dev | ACME | 2024 – 2026\n- item **forte**\n  continuação\n- outro\n"
    )
    assert headline == "Dev <strong>Python</strong>"
    assert "<h2>Sobre</h2>" in body and "&lt;script&gt;" in body
    assert '<a href="https://x.dev">link</a>' in body and "x.dev).\ncontinua" not in body
    assert '<span class="role">Dev</span>' in body and '<span class="period">2024 – 2026</span>' in body
    assert "<li>item <strong>forte</strong> continuação</li><li>outro</li>" in body


def test_resume_renderer_writes_files(tmp_path):
    from busca_vagas.adapters.outbound.resume.html_pdf import HtmlPdfRenderer

    contact = {
        "name": "Fulana de Tal",
        "email": "fulana@example.com",
        "links": [{"url": "https://github.com/fulana"}],
    }
    renderer = HtmlPdfRenderer(contact, pdf=False)
    files = renderer.render("# Dev\n\n## Sobre\nOi.\n", "pt", tmp_path / "cv" / "vaga-pt")
    assert [f.suffix for f in files] == [".md", ".html"]
    page = files[1].read_text(encoding="utf-8")
    assert '<html lang="pt-BR">' in page and "Fulana de Tal" in page
    assert 'href="mailto:fulana@example.com"' in page and ">github.com/fulana<" in page
    assert '<p class="headline">Dev</p>' in page and "{{" not in page


def test_cache_max_age_and_filtered_source():
    from datetime import timedelta

    from busca_vagas.adapters.outbound.sources.cached import CachedSource
    from busca_vagas.adapters.outbound.sources.filtered import FilteredSource
    from tests.application.fakes import FakeSource, InMemoryStore
    from tests.conftest import make_posting

    store = InMemoryStore()
    inner = FakeSource([make_posting(id="1"), make_posting(id="2")])
    source = FilteredSource(inner, lambda p: p.id == "1")
    assert [p.id for p in CachedSource(source, store).fetch()] == ["1"]
    inner._postings = []
    hour = timedelta(hours=1)
    assert len(CachedSource(source, store, refresh=True, max_age=hour).fetch()) == 1  # cache recente
    assert CachedSource(source, store, refresh=True, max_age=timedelta(0)).fetch() == []


def test_secondary_locations_are_kept():
    from busca_vagas.adapters.outbound.sources.ashby import AshbySource

    item = {"id": "1", "title": "Dev", "location": "New York", "secondaryLocations": [{"location": "Brazil"}]}
    assert AshbySource("x").parse(item).location == "New York / Brazil"


def test_json_store_batch_writes_once_at_the_end(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from busca_vagas.adapters.outbound.storage.json_store import JsonStore

    store = JsonStore(tmp_path)
    with pytest.raises(RuntimeError), store.batch():
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: store.set("sources", str(i), i), range(200)))
        assert not (tmp_path / "sources.json").exists()
        raise RuntimeError  # mesmo com erro, o que já foi guardado vai para o disco
    assert len(JsonStore(tmp_path).items("sources")) == 200
    store.set("sources", "x", 1)  # fora do batch, grava na hora
    assert JsonStore(tmp_path).has("sources", "x")


def test_opencode_reports_the_free_limit_and_when_it_resets():
    import json

    from busca_vagas.adapters.outbound.llm.opencode_cli import OpencodeCLI

    def error(**data):
        return OpencodeCLI._extract_error("lixo\n" + json.dumps({"type": "error", "error": data}))

    limit = error(type="provider.free-limit", message="Free usage limit reached.", status=429)
    assert "Free usage limit" in str(limit) and limit.retry_after == 1800
    assert error(message="x", status=429, retryAfterMs=3933000).retry_after == 3933
    assert error(message="modelo não existe", status=404).retry_after is None
    assert OpencodeCLI._extract_error(json.dumps({"type": "text", "part": {"text": "oi"}})) is None


def test_inhire_only_fetches_details_of_wanted_postings(monkeypatch):
    from busca_vagas.adapters.outbound.sources import inhire

    data = _fixture("inhire_dock.json")
    calls = []

    def fake_get_json(url, **kwargs):
        calls.append(url)
        return data["list"] if url == inhire.API_URL else data["detail"]

    monkeypatch.setattr(inhire, "get_json", fake_get_json)
    chosen = data["list"]["jobsPage"][0]["jobId"]
    source = inhire.InhireSource("dock", delay=0, wanted=lambda p: p.id == chosen)
    assert [p.id for p in source.fetch()] == [chosen]
    assert len(calls) == 2  # a lista e uma descrição
