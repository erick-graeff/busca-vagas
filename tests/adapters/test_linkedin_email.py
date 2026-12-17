import base64
import json
import stat
import threading
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import pytest
import requests

from busca_vagas.adapters.inbound import cli
from busca_vagas.adapters.outbound import gmail
from busca_vagas.adapters.outbound.gmail import SCOPE, GmailClient, GmailError, Message
from busca_vagas.adapters.outbound.sources.linkedin_email import (
    ACCESS,
    ALERTS,
    DEADLINE,
    SUGGESTIONS,
    LinkedInEmailSource,
    anonymize,
    read_email,
)
from busca_vagas.application.ports.sources import SourceError

# Montado a partir do visual dos e-mails (não é o HTML original do LinkedIn).
LINK = "https://www.linkedin.com/comm/jobs/view/{}/?trackingId=SEGREDO&otpToken=SEGREDO"


def card(job_id, title, where, badge="Recrutando agora"):
    link = LINK.format(job_id)
    return f"""<tr><td><a href="{link}"><img alt="logo"></a></td><td><table>
      <tr><td><a href="{link}">{title}</a></td></tr>
      <tr><td><p>{where}</p></td></tr>
      <tr><td><a href="{link}"><span>{badge}</span></a></td></tr></table></td></tr>"""


ALERT = f"""<html><head><style>a · b</style></head><body>
<p>Olá. <b>BairesDev</b> está contratando para
<a href="{LINK.format(11)}">Python Backend Engineer</a>.</p>
<table>{card(11, "Python Backend Engineer - Remote Work", "BairesDev &middot; Brasil (Remoto)")}
{card(22, "Engenheiro de Software", "CAST&nbsp;· <span>São Paulo</span> (Híbrido)")}</table>
<a href="https://www.linkedin.com/comm/jobs/search?x=1">Veja todas as vagas</a>
<p>Cancelar inscrição · Ajuda</p></body></html>"""


def test_parses_cards_and_drops_tracking():
    first, second = read_email(ALERT, 1765814700000).postings
    assert (first.title, first.company) == ("Python Backend Engineer - Remote Work", "BairesDev")
    assert (first.country, first.workplace_type) == ("BR", "remote")
    assert first.url == "https://www.linkedin.com/jobs/view/11/" and first.key == "linkedin:BairesDev:11"
    assert first.published_at.year == 2025 and first.description == ""
    assert (second.company, second.workplace_type) == ("CAST", "hybrid")


def test_parses_card_inside_a_single_link():
    html = f'<a href="{LINK.format(7)}"><div>Dev · Python</div><div>Acme · Brasil (Remoto)</div></a>'
    [posting] = read_email(html).postings
    assert (posting.title, posting.company) == ("Dev · Python", "Acme")


class Inbox:
    def __init__(self, *messages, expires_at=None):
        self.messages, self.expires_at = messages, expires_at

    def search(self, query):
        assert "newer_than:3d" in query
        return list(self.messages)


def message(html, sender=ALERTS, id="m1"):
    return Message(id, f"LinkedIn <{sender}>", "Fulano Souza <fulano@example.com>", 0, html)


def test_source_dedupes_alerts(tmp_path):
    assert len(LinkedInEmailSource(Inbox(message(ALERT), message(ALERT)), data_dir=tmp_path).fetch()) == 2
    assert LinkedInEmailSource(Inbox(), data_dir=tmp_path).fetch() == []
    assert LinkedInEmailSource(Inbox(message("<p>dicas</p>", SUGGESTIONS)), data_dir=tmp_path).fetch() == []


def test_only_the_two_senders_are_read(tmp_path):
    fakes = ("x@linkedin.com", f"{ALERTS}.golpe.com", f"a{SUGGESTIONS}")
    inbox = Inbox(*(message(ALERT, sender) for sender in fakes))
    assert LinkedInEmailSource(inbox, data_dir=tmp_path).fetch() == []
    forged_name = Message("m", f'"{ALERTS}" <golpe@example.com>', "", 0, ALERT)
    assert LinkedInEmailSource(Inbox(forged_name), data_dir=tmp_path).fetch() == []
    assert len(LinkedInEmailSource(Inbox(message(ALERT, ALERTS.upper())), data_dir=tmp_path).fetch()) == 2


def test_heading_of_similar_jobs_is_not_a_posting():
    heading = f'<h2><a href="{LINK.format(99)}">Vagas semelhantes à de Dev Python na Acme</a></h2>'
    reading = read_email(heading + card(11, "Dev Python", "Outra &middot; Brasil (Remoto)"))
    assert [p.id for p in reading.postings] == ["11"] and reading.missing == []
    assert read_email(f'<a href="{LINK.format(99)}">Dev Python</a>').missing == ["99"]  # este é falha


def test_warns_before_the_access_expires(tmp_path):
    def fetch(days):
        inbox = Inbox(message(ALERT), expires_at=datetime.now() + timedelta(days=days))
        return LinkedInEmailSource(inbox, data_dir=tmp_path).fetch()

    assert len(fetch(3)) == 2
    with pytest.raises(SourceError, match="renove com") as e:
        fetch(1)
    assert list(e.value.problems) == [DEADLINE] and len(e.value.postings) == 2  # as vagas seguem


def test_new_layout_keeps_what_was_read_and_saves_a_sample(tmp_path, capsys):
    odd = f'<p>Olá, Fulano</p><a href="{LINK.format(33)}">Dev Fulano</a><p>Acme - Brasil</p><p>Oi Fulano</p>'
    source = LinkedInEmailSource(Inbox(message(ALERT), message(odd, id="m2")), data_dir=tmp_path)
    with pytest.raises(SourceError, match="1 e-mail") as e:
        source.fetch()
    assert len(e.value.postings) == 2
    [sample] = source.failures_dir.glob("*.html")
    assert sample.name == "m2.html" and "SEGREDO" not in sample.read_text()
    assert cli._check_samples(source.failures_dir) == cli.EXIT_PARTIAL and sample.exists()
    sample.write_text(ALERT)  # como se o leitor tivesse sido corrigido
    assert cli._check_samples(source.failures_dir) == cli.EXIT_OK and not sample.exists()


def test_anonymized_sample_reads_the_same():
    html = ALERT.replace("<p>Olá.", "<p>Olá, Fulano.").replace("Ajuda", "enviado para fulano@example.com")
    clean = anonymize(html, "Fulano Souza <fulano@example.com>")
    for personal in ("Fulano", "fulano@", "SEGREDO", "trackingId"):
        assert personal not in clean
    assert read_email(clean) == read_email(html)


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "gmail").mkdir()
    client = {"installed": {"client_id": "cid", "client_secret": "shh"}}
    (tmp_path / "gmail" / "credentials.json").write_text(json.dumps(client))
    return tmp_path


def _json(data, status=200):
    response = requests.Response()
    response.status_code = status
    response.json = lambda: data
    return response


def test_login_then_search(data_dir, monkeypatch):
    posts, pages = [], []

    def post(url, data, timeout):
        posts.append(data)
        return _json({"access_token": "at", "refresh_token": "rt", "scope": SCOPE})

    def open_url(url):
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert query["scope"] == SCOPE and query["code_challenge_method"] == "S256"

        def browser():
            for state in ("errado", query["state"]):  # um pedido de fora não conclui o login
                try:
                    urlopen(f"{query['redirect_uri']}/?state={state}&code={state}").read()
                except OSError:
                    pass

        pages.append(query["state"])
        threading.Thread(target=browser).start()

    monkeypatch.setattr(requests, "post", post)
    path = gmail.login(data_dir, open_url, timeout=5)
    assert json.loads(path.read_text()) == {"refresh_token": "rt"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert posts[0]["code"] == pages[0] and len(posts[0]["code_verifier"]) >= 43

    body = base64.urlsafe_b64encode("<p>olá</p>".encode()).decode().rstrip("=")
    full = {
        "id": "m1",
        "internalDate": "5",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "From", "value": ALERTS}],
            "parts": [
                {"mimeType": "text/plain", "body": {}},
                {"mimeType": "text/html", "body": {"data": body}},
            ],
        },
    }

    def get(url, params, headers, timeout):
        assert headers == {"Authorization": "Bearer at"}
        return _json(full if url.endswith("/m1") else {"messages": [{"id": "m1"}]})

    monkeypatch.setattr(requests, "get", get)
    assert GmailClient(data_dir).search("x") == [Message("m1", ALERTS, "", 5, "<p>olá</p>")]


def test_errors_say_what_to_do_without_leaking_secrets(tmp_path, data_dir, monkeypatch):
    with pytest.raises(GmailError, match="--login"):
        GmailClient(data_dir).search("x")
    (data_dir / "gmail" / "token.json").write_text('{"refresh_token": "rt-secreto"}')
    monkeypatch.setattr(requests, "post", lambda *a, **k: _json({"error": "invalid_grant"}, 400))
    with pytest.raises(GmailError, match="expirou") as e:
        GmailClient(data_dir).search("x")
    assert "secreto" not in str(e.value) and "shh" not in str(e.value)
    with pytest.raises(GmailError, match="credentials.json"):
        GmailClient(tmp_path / "vazio").search("x")


def test_expired_access_has_its_own_alert_and_status_tells(data_dir, monkeypatch, capsys):
    (data_dir / "gmail" / "token.json").write_text('{"refresh_token": "rt"}')
    client = GmailClient(data_dir)
    replies = [
        _json({"access_token": "at", "refresh_token_expires_in": 90000}),
        _json({"access_token": "at"}),
        _json({"error": "invalid_grant"}, 400),
        _json({"error": "invalid_grant"}, 400),
    ]
    monkeypatch.setattr(requests, "post", lambda *a, **k: replies.pop(0))
    assert cli._gmail_status(client) == cli.EXIT_OK and "(faltam 1d 0h)" in capsys.readouterr().out
    assert cli._gmail_status(client) == cli.EXIT_OK and "sem prazo" in capsys.readouterr().out
    assert cli._gmail_status(client) == cli.EXIT_PARTIAL and "--login" in capsys.readouterr().err
    with pytest.raises(SourceError) as e:
        LinkedInEmailSource(client, data_dir=data_dir).fetch()
    assert set(e.value.problems) == {ACCESS, DEADLINE}
