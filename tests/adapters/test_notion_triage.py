from datetime import datetime

import pytest

from busca_vagas.adapters.outbound.notion import (
    NotionClient,
    NotionNotifier,
    find_row_posting,
    posting_from_row,
)
from busca_vagas.adapters.outbound.sources.notion import NotionTriageSource
from busca_vagas.application.ports.inbound import SearchReport
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import MatchResult, ScoredPosting

DS = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
TYPES = {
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
    "Status": "select",
}
FULL = {
    "Empresa": "Acme",
    "Vaga": "Desenvolvedor Python Sênior",
    "Link": "https://www.linkedin.com/jobs/view/4497337097/",
    "Fonte": "LinkedIn",
    "Modalidade": "Remoto",
    "Local": "Brasil",
    "Publicada em": "2026-12-15",
    "ID da vaga": "linkedin:Acme:4497337097",
    "Status": "Aguardando triagem",
}


def prop(kind, value):
    if kind in ("title", "rich_text"):
        return {"type": kind, kind: [{"plain_text": value}] if value else []}
    if kind == "select":
        return {"type": kind, kind: {"name": value} if value else None}
    if kind == "date":
        return {"type": kind, kind: {"start": value} if value else None}
    return {"type": kind, kind: value or None}


def page(id_="p1", **columns):
    values = FULL | columns
    return {"id": id_, "properties": {c: prop(t, values.get(c, "")) for c, t in TYPES.items()}}


def block(kind, text, children=()):
    content = {"rich_text": [{"plain_text": text}]}
    return {"id": text, "type": kind, kind: content, "has_children": bool(children), "_children": children}


class FakeClient(NotionClient):
    """Responde no lugar da API, com as linhas e os blocos em memória."""

    def __init__(self, pages, bodies=None, options=("Nova", "Aguardando triagem")):
        super().__init__("ntn_x", data_source_id=DS)
        self.rows, self.updates, self.created = pages, {}, []
        self.bodies = (
            bodies if bodies is not None else {p["id"]: [block("paragraph", "Python")] for p in pages}
        )
        self.status_options = options

    def _request(self, method, path, *, json=None, files=None):
        if path == f"/data_sources/{DS}":
            props = {c: {"type": t, t: {}} for c, t in TYPES.items()}
            props["Status"]["select"] = {"options": [{"name": o} for o in self.status_options]}
            return {"properties": props}
        if path == f"/data_sources/{DS}/query":
            rows = self.rows
            if condition := json.get("filter"):
                column = condition["property"]
                [(op, wanted)] = condition[TYPES[column]].items()
                values = {p["id"]: _value(p["properties"][column]) for p in rows}
                ok = (lambda v: v == wanted) if op == "equals" else (lambda v: wanted in v)
                rows = [p for p in rows if ok(values[p["id"]])]
            return {"results": rows}
        if path.startswith("/blocks/"):
            return {"results": self._blocks(path.split("/")[2])}
        if method == "PATCH":
            self.updates[path.split("/")[-1]] = json["properties"]
            return {}
        if (method, path) == ("POST", "/pages"):
            self.created.append(json["properties"])
            return {}
        raise AssertionError(f"rota inesperada: {method} {path}")

    def _blocks(self, id_):
        if id_ in self.bodies:
            return self.bodies[id_]
        return next(b["_children"] for bs in self.bodies.values() for b in bs if b["id"] == id_)


def _value(p):
    v = p[p["type"]]
    if isinstance(v, list):
        return "".join(x["plain_text"] for x in v)
    return v["name"] if isinstance(v, dict) else v or ""


def content(update, column):
    [(kind, value)] = update[column].items()
    return value[0]["text"]["content"] if isinstance(value, list) else value


def notify(client, posting, **match):
    result = ScoredPosting(posting=posting, score=10, match=MatchResult(**match) if match else None)
    report = SearchReport(
        generated_at=datetime(2026, 12, 18),
        total_fetched=1,
        results=[result],
        new_keys=frozenset({posting.key}),
    )
    NotionNotifier(client).notify(report)


def test_reads_waiting_rows_with_the_page_body():
    body = [
        block("heading_2", "Requisitos"),
        block("bulleted_list_item", "Python", [block("bulleted_list_item", "FastAPI")]),
    ]
    client = FakeClient([page(), page("p2", Status="Interesse")], {"p1": body})
    [posting] = NotionTriageSource(client).fetch()
    assert posting.key == "linkedin:Acme:4497337097"
    assert posting.description == "Requisitos\n- Python\n- FastAPI"
    assert posting.workplace_type == "remote" and posting.location == "Brasil"
    assert posting.published_at.date().isoformat() == "2026-12-15"


def test_without_the_status_option_there_is_nothing_to_read():
    assert NotionTriageSource(FakeClient([page()], options=("Nova",))).fetch() == []


def test_incomplete_row_is_reported_and_the_others_continue():
    client = FakeClient(
        [page(), page("p2", Vaga="Dev Backend", Link="")], {"p1": [block("code", "x")], "p2": []}
    )
    with pytest.raises(SourceError) as e:
        NotionTriageSource(client).fetch()
    assert [p.id for p in e.value.postings] == ["4497337097"]
    assert e.value.problems == {
        "linha incompleta no Notion (Dev Backend)": "falta: Link, descrição no corpo da página"
    }
    assert client.updates == {}


@pytest.mark.parametrize(
    "columns, key",
    [
        ({"ID da vaga": ""}, "linkedin:Acme:4497337097"),
        (
            {"ID da vaga": "", "Link": "https://br.linkedin.com/jobs/view/dev-at-acme-4497337097?x=1"},
            "linkedin:Acme:4497337097",
        ),
        (
            {"ID da vaga": "", "Link": "https://www.linkedin.com/jobs/search/?currentJobId=4497337097"},
            "linkedin:Acme:4497337097",
        ),
        ({"Empresa": "Acme Brasil"}, "linkedin:Acme:4497337097"),  # o ID escrito vale mais
        ({"ID da vaga": "gupy:a:b:9"}, "gupy:a:b:9"),
    ],
)
def test_row_identity(columns, key):
    assert posting_from_row(page(**columns)).key == key


def test_identity_from_the_link_when_there_is_no_id():
    columns = {"ID da vaga": "", "Link": "https://acme.com/vagas/1", "Fonte": "Site da empresa"}
    assert posting_from_row(page(**columns)).key.startswith("notion:Acme:h-")


def test_approved_row_is_answered_in_place():
    client = FakeClient([page(**{"Motivo da nota": "antigo", "Modalidade": "", "Fonte": "Recrutador"})])
    [posting] = NotionTriageSource(client).fetch()
    notify(client, posting, score=70, summary="Boa")
    update = client.updates["p1"]
    assert client.created == []
    assert content(update, "Status") == {"name": "Nova"}
    assert content(update, "Nota IA") == 70 and content(update, "Motivo da nota") == "Boa"
    assert not {"Fonte", "Empresa", "Link", "Local", "Publicada em"} & set(update)  # já preenchidas


def test_row_without_id_is_answered_and_gets_one():
    client = FakeClient([page(**{"ID da vaga": ""})])
    [posting] = NotionTriageSource(client).fetch()
    notify(client, posting)
    assert client.created == []
    assert content(client.updates["p1"], "ID da vaga") == posting.key


def test_row_the_person_already_moved_is_not_touched():
    client = FakeClient([page()])
    [posting] = NotionTriageSource(client).fetch()
    client.rows = [page(Status="Interesse")]
    notify(client, posting, score=70)
    assert client.updates == {} and client.created == []


def test_rejected_row_gets_the_reason():
    client = FakeClient([page()])
    source = NotionTriageSource(client)
    [posting] = source.fetch()
    source.reject({posting.key: "não é remota"})
    assert content(client.updates["p1"], "Status") == {"name": "Descartada"}
    assert content(client.updates["p1"], "Motivo da nota") == "Filtro: não é remota."


def test_find_row_posting_for_the_resume():
    client = FakeClient([page(), page("p2", **{"ID da vaga": "linkedin:Outra:4497337000", "Link": "x"})])
    for ref in ("linkedin:Acme:4497337097", "4497337097", FULL["Link"]):
        assert find_row_posting(client, ref).description == "Python"
    assert find_row_posting(client, "999") is None
    with pytest.raises(ValueError, match="2 linhas"):
        find_row_posting(client, "4497337")
