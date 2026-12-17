from datetime import UTC, datetime

import pytest
import requests

from busca_vagas.adapters.outbound.notion import (
    NotionClient,
    NotionNotifier,
    NotionResumePublisher,
    normalize_id,
    posting_values,
    to_properties,
)
from busca_vagas.application.ports.inbound import SearchReport
from busca_vagas.application.ports.notifier import NotifierError
from busca_vagas.application.ports.resume import PublishError
from busca_vagas.domain.models import MatchResult, ScoredPosting
from tests.conftest import make_posting

TOKEN = "ntn_SEGREDO"
DB = "43681a2a6fdc8184b255e773394a9cac"
DS = "43681a2a-6fdc-8130-b968-000b302cfa1e"
SCHEMA = {
    "Empresa": "title",
    "Vaga": "rich_text",
    "Link": "url",
    "Fonte": "select",
    "Modalidade": "select",
    "Local": "rich_text",
    "Nota IA": "number",
    "Motivo da nota": "rich_text",
    "Publicada em": "date",
    "Tipo de candidatura": "select",
    "ID da vaga": "rich_text",
    "Status": "status",
    "CV adaptado": "files",
}


class Response:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code = status
        self.ok = status < 400
        self._data = {} if data is None else data
        self.headers = headers or {}

    def json(self):
        return self._data


class FakeNotion:
    """Imita as rotas da API usadas pelo cliente, com páginas em memória."""

    def __init__(self, pages=(), schema=SCHEMA):
        self.calls = []
        self.schema = schema
        self.pages = [
            {"id": f"p{i}", "url": f"https://notion.so/p{i}", "properties": p} for i, p in enumerate(pages)
        ]
        self.fail = None

    def request(self, method, url, *, headers, json=None, files=None, timeout):
        path = url.removeprefix("https://api.notion.com/v1")
        self.calls.append((method, path, json, files))
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        if self.fail:
            return self.fail
        if method == "GET" and path == f"/databases/{normalize_id(DB)}":
            return Response(data={"data_sources": [{"id": DS, "name": "Candidaturas"}]})
        if method == "GET" and path == f"/data_sources/{DS}":
            return Response(data={"properties": {k: {"type": t} for k, t in self.schema.items()}})
        if method == "POST" and path == f"/data_sources/{DS}/query":
            results = self.pages
            if "filter" in json:
                value = json["filter"]["rich_text"]["equals"]
                results = [p for p in results if _id_of(p) == value]
            return Response(data={"results": results, "has_more": False})
        if method == "POST" and path == "/pages":
            page = {"id": f"p{len(self.pages)}", "url": "", "properties": json["properties"]}
            page["properties"]["ID da vaga"] |= {"type": "rich_text"}
            for part in page["properties"]["ID da vaga"]["rich_text"]:
                part["plain_text"] = part["text"]["content"]
            self.pages.append(page)
            return Response(data=page)
        if method == "POST" and path == "/file_uploads":
            return Response(data={"id": "up1"})
        if method == "POST" and path == "/file_uploads/up1/send":
            return Response(data={"id": "up1", "status": "uploaded"})
        if method == "PATCH" and path.startswith("/pages/"):
            return Response(data={"id": path.split("/")[-1], "url": "https://notion.so/linha"})
        raise AssertionError(f"rota inesperada: {method} {path}")


def _id_of(page):
    prop = page["properties"].get("ID da vaga") or {}
    return "".join(p.get("plain_text", "") for p in prop.get("rich_text", []))


def row(key):
    return {"ID da vaga": {"type": "rich_text", "rich_text": [{"plain_text": key}]}}


def client(fake, **kw):
    return NotionClient(TOKEN, session=fake, delay=0, **({"database_id": DB} | kw))


def scored(id_="1", match=None, **kw):
    return ScoredPosting(posting=make_posting(id=id_, **kw), score=30, match=match)


def report(results, new=None):
    keys = {r.posting.key for r in (results if new is None else new)}
    return SearchReport(
        generated_at=datetime(2026, 12, 14), total_fetched=10, results=results, new_keys=frozenset(keys)
    )


def test_normalize_id_accepts_link_and_hyphens():
    expected = "43681a2a-6fdc-8184-b255-e773394a9cac"
    assert normalize_id(DB) == expected
    assert normalize_id(f"https://app.notion.com/p/{DB}?v=43681a2a6fdc8142a3d6000c67985f70") == expected
    assert normalize_id(expected) == expected
    with pytest.raises(ValueError):
        normalize_id("abc")


def test_from_options_requires_token_and_base(monkeypatch):
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    with pytest.raises(ValueError, match="token"):
        NotionNotifier.from_options({"jobs_database_id": DB})
    with pytest.raises(ValueError, match="jobs_database_id"):
        NotionNotifier.from_options({"token": TOKEN})
    monkeypatch.setenv("NOTION_TOKEN", TOKEN)
    assert NotionNotifier.from_options({"jobs_data_source_id": DS}).client.data_source_id == DS


def test_posting_values_and_properties():
    ai = MatchResult(score=82, summary="Boa aderência em Python. Falta Kubernetes.")
    r = scored(
        match=ai,
        source="gupy",
        workplace_type="remote",
        published_at=datetime(2026, 12, 10, 15, tzinfo=UTC),
    )
    values = posting_values(r)
    assert values["Fonte"] == "Gupy" and values["Tipo de candidatura"] == "Gupy"
    assert values["Modalidade"] == "Remoto"
    assert values["Motivo da nota"] == "Boa aderência em Python. Falta Kubernetes."
    assert values["ID da vaga"] == r.posting.key and values["Status"] == "Nova"
    props = to_properties(values, SCHEMA)
    assert props["Nota IA"] == {"number": 82}
    assert props["Publicada em"] == {"date": {"start": "2026-12-10"}}
    assert props["Status"] == {"status": {"name": "Nova"}}
    assert props["Empresa"]["title"][0]["text"]["content"] == r.posting.company
    # colunas que não existem na base e valores vazios ficam de fora
    assert "Status" not in to_properties(values, {k: v for k, v in SCHEMA.items() if k != "Status"})
    assert "Nota IA" not in to_properties(posting_values(scored()), SCHEMA)
    assert to_properties({"Status": "Nova"}, {"Status": "select"}) == {"Status": {"select": {"name": "Nova"}}}


def test_long_text_is_split_not_cut():
    long = "x" * 4500
    parts = to_properties({"Motivo da nota": long}, SCHEMA)["Motivo da nota"]["rich_text"]
    assert [len(p["text"]["content"]) for p in parts] == [2000, 2000, 500]


def test_notify_creates_only_missing_rows():
    a, b = scored("a"), scored("b")
    fake = FakeNotion(pages=[row(a.posting.key)])
    NotionNotifier(client(fake)).notify(report([a, b], new=[]))  # todas as selecionadas, não só novas
    created = [c for c in fake.calls if c[:2] == ("POST", "/pages")]
    assert len(created) == 1
    body = created[0][2]
    assert body["parent"] == {"type": "data_source_id", "data_source_id": DS}
    assert body["properties"]["ID da vaga"]["rich_text"][0]["text"]["content"] == b.posting.key

    fake.calls.clear()  # 2ª execução: nada a criar
    NotionNotifier(client(fake)).notify(report([a, b]))
    assert not [c for c in fake.calls if c[:2] == ("POST", "/pages")]


def test_notify_only_new_and_nothing_to_do():
    fake = FakeNotion()
    NotionNotifier(client(fake), only_new=True).notify(report([scored("a")], new=[]))
    assert fake.calls == []  # nem consulta a base


def test_notify_errors_hide_token():
    fake = FakeNotion()
    fake.fail = Response(404, {"message": "Could not find database"})
    with pytest.raises(NotifierError, match="Conexões") as e:
        NotionNotifier(client(fake)).notify(report([scored("a")]))
    assert TOKEN not in str(e.value)

    class Down:
        def request(self, *a, **kw):
            raise requests.ConnectionError(f"falhou com {TOKEN}")

    with pytest.raises(NotifierError) as e:
        NotionNotifier(client(Down())).notify(report([scored("a")]))
    assert TOKEN not in str(e.value)


def test_notify_requires_id_column():
    fake = FakeNotion(schema={"Empresa": "title"})
    with pytest.raises(NotifierError, match="ID da vaga"):
        NotionNotifier(client(fake)).notify(report([scored("a")]))


def test_rate_limit_retries(monkeypatch):
    monkeypatch.setattr("busca_vagas.adapters.outbound.notion.time.sleep", lambda s: None)
    fake = FakeNotion()
    responses = [Response(429, headers={"Retry-After": "0"})]
    original = fake.request

    def flaky(*a, **kw):
        return responses.pop() if responses else original(*a, **kw)

    fake.request = flaky
    assert client(fake).data_source_id == DS


def test_publisher_attaches_pdf(tmp_path):
    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    r = scored("a")
    fake = FakeNotion(pages=[row(r.posting.key)])
    url = NotionResumePublisher(client(fake, data_source_id=DS)).publish(r.posting, pdf)
    assert url == "https://notion.so/linha"
    patch = [c for c in fake.calls if c[0] == "PATCH"]
    assert patch == [
        (
            "PATCH",
            "/pages/p0",
            {
                "properties": {
                    "CV adaptado": {
                        "files": [{"type": "file_upload", "file_upload": {"id": "up1"}, "name": "cv.pdf"}]
                    }
                }
            },
            None,
        )
    ]
    send = next(c for c in fake.calls if c[1].endswith("/send"))
    assert send[3]["file"][0] == "cv.pdf" and send[3]["file"][2] == "application/pdf"


def test_publisher_errors(tmp_path):
    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(b"%PDF")
    with pytest.raises(PublishError, match="não está no Notion"):
        NotionResumePublisher(client(FakeNotion())).publish(scored("a").posting, pdf)
    with pytest.raises(PublishError, match="CV adaptado"):
        NotionResumePublisher(client(FakeNotion(schema={"ID da vaga": "rich_text"}))).publish(
            scored().posting, pdf
        )


def test_english_posting_is_tagged():
    r = scored(title="Dev", description="We are looking for a developer with experience")
    assert posting_values(r)["Vaga"] == "[EN] Dev"
