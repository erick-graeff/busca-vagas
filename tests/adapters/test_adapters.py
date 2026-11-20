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

GUPY_PAGE = (Path(__file__).parent.parent / "fixtures" / "gupy_portal_python.html").read_text(
    encoding="utf-8"
)


def test_gupy_extract_and_parse():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    source = GupySource(["python"])
    jobs = GupySource.extract_jobs(GUPY_PAGE)
    postings = [source.parse(j) for j in jobs]
    assert len(postings) == 12
    p = next(p for p in postings if p.company == "agriness")
    assert p.key.startswith("gupy:agriness:") and p.id.isdigit()
    assert p.workplace_type == "remote" and p.published_at.tzinfo is not None
    assert "&nbsp;" not in p.description and "Kafka" in p.description
    assert p.url.startswith("https://agriness.gupy.io/job/")


def test_gupy_search_url_and_options():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    s = GupySource.from_options({"terms": ["desenvolvedor python"], "workplace_types": ["remote"]})
    assert s.search_url("desenvolvedor python") == (
        "https://portal.gupy.io/job-search/term=desenvolvedor%20python&workplaceTypes[]=remote"
    )
    with pytest.raises(ValueError, match="terms"):
        GupySource.from_options({})
    with pytest.raises(ValueError, match="workplace_types"):
        GupySource.from_options({"terms": ["x"], "workplace_types": ["home"]})


def test_gupy_layout_change_is_a_source_error():
    from busca_vagas.adapters.outbound.sources.gupy import GupySource
    from busca_vagas.application.ports.sources import SourceError

    with pytest.raises(SourceError, match="mudou o site"):
        GupySource.extract_jobs("<html>sem dados</html>")


def test_gupy_dedupes_across_terms(monkeypatch):
    from busca_vagas.adapters.outbound.sources.gupy import GupySource

    source = GupySource(["python", "backend"])
    monkeypatch.setattr(source, "_search", lambda term: GupySource.extract_jobs(GUPY_PAGE))
    assert len(source.fetch()) == 12


def test_cached_source_roundtrips_published_at(tmp_path):
    from datetime import UTC, datetime

    when = datetime(2026, 11, 19, 14, 25, tzinfo=UTC)
    store = JsonStore(tmp_path)
    CachedSource(FakeSource([make_posting(published_at=when)]), store).fetch()
    [cached] = CachedSource(FakeSource([]), store).fetch()  # lê do cache (nova instância)
    assert cached.published_at == when
