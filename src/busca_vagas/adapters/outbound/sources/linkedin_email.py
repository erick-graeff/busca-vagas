"""Fonte `linkedin_email`: as vagas dos e-mails de alerta do LinkedIn, lidas do seu Gmail.

O e-mail traz só título, empresa, local e link: não há descrição. Use um perfil com
`allow_missing_description`, senão a palavra obrigatória do filtro reprova quase tudo.
Nada é consultado no LinkedIn; o link guardado é refeito a partir do número da vaga, sem os
códigos de rastreio do e-mail.

Cada e-mail lido é conferido: se algum link de vaga ficar sem título, empresa ou local, a amostra
(sem dados pessoais) vai para `data/gmail/falhas/` e a fonte avisa, sem perder as vagas lidas.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parseaddr
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag
from bs4.element import PreformattedString

from busca_vagas.adapters.outbound.gmail import (
    LOGIN_COMMAND,
    GmailAuthError,
    GmailClient,
    GmailError,
    Message,
)
from busca_vagas.adapters.outbound.sources._common import (
    country_from_text,
    parse_date,
    workplace_from_text,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

ALERTS = "jobalerts-noreply@linkedin.com"  # alertas que você criou
SUGGESTIONS = "jobs-noreply@linkedin.com"  # recomendações ("Amplie sua pesquisa")
SENDERS = frozenset({ALERTS, SUGGESTIONS})
# as recomendações dividem o remetente com as confirmações de candidatura
QUERY = (
    f"from:({ALERTS} OR {SUGGESTIONS}) newer_than:{{days}}d "
    '-subject:"sua candidatura" -subject:"your application"'
)
# assuntos dos avisos: separados da leitura dos e-mails, para um não esconder o outro
ACCESS = "acesso ao Gmail"
DEADLINE = "prazo do acesso ao Gmail"
WARN_BEFORE = timedelta(days=2)  # cobre o domingo, quando o cron costuma não rodar
JOB_URL = "https://www.linkedin.com/jobs/view/{id}/"

_JOB_LINK = re.compile(r"^https://(?:[a-z]+\.)?linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)")
_BLOCKS = frozenset("a br div h1 h2 h3 h4 li p table tbody td th tr ul".split())
# título da recomendação: o link é da vaga de referência, que não está no e-mail
_HEADING = re.compile(r"(vagas (semelhantes|similares|parecidas)|similar jobs|jobs similar) ", re.I)
_INVISIBLE = re.compile("[\u200b-\u200f\u034f\u00ad\ufeff]")


class LinkedInEmailSource:
    type = "linkedin_email"

    def __init__(self, client: GmailClient, since_days: int = 3, data_dir: Path = Path("data")):
        self._client = client
        self.samples_dir = Path(data_dir) / "gmail" / "amostras"
        self.failures_dir = Path(data_dir) / "gmail" / "falhas"
        self.since_days = since_days

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "LinkedInEmailSource":
        since_days = options.get("since_days", 3)
        if not isinstance(since_days, int) or not 1 <= since_days <= 30:
            raise ValueError("fonte 'linkedin_email': since_days deve ser um inteiro de 1 a 30")
        data_dir = Path(options.get("data_dir", "data"))
        return cls(GmailClient(data_dir, options.get("timeout", 30)), since_days, data_dir)

    @property
    def name(self) -> str:
        return f"{self.type}:gmail"

    def messages(self) -> list[Message]:
        """Só o que veio dos dois endereços: a busca do Gmail também casa com trechos do remetente."""
        try:
            found = self._client.search(QUERY.format(days=self.since_days))
        except GmailAuthError as e:
            problems = {ACCESS: str(e), DEADLINE: "vencido ou sem autorização"}
            raise SourceError(str(e), problems=problems) from e
        except GmailError as e:
            raise SourceError(str(e)) from e
        return [m for m in found if parseaddr(m.sender)[1].lower() in SENDERS]

    def fetch(self) -> list[Posting]:
        found: dict[str, Posting] = {}
        broken = 0
        for message in self.messages():
            reading = read_email(message.html, message.received_at)
            for posting in reading.postings:
                found.setdefault(posting.key, posting)  # a mesma vaga volta em vários alertas
            if reading.missing or (ALERTS in message.sender and not reading.postings):
                broken += 1
                save_sample(self.failures_dir, message)
        problems = {}
        if broken:
            problems[""] = (
                f"{broken} e-mail(s) com vagas que não reconheci (o LinkedIn mudou o formato?). "
                "Amostras salvas: veja `busca-vagas gmail --check`"
            )
        expires_at = self._client.expires_at
        if expires_at and expires_at - datetime.now() < WARN_BEFORE:
            problems[DEADLINE] = f"vence em {expires_at:%d/%m %H:%M}: renove com `{LOGIN_COMMAND}`"
        if problems:  # o que foi lido segue em frente; a falha vira um aviso
            message = " · ".join(problems.values())
            raise SourceError(message, postings=list(found.values()), problems=problems)
        return list(found.values())


@dataclass(frozen=True)
class Reading:
    postings: list[Posting]
    missing: list[str]  # ids com link no e-mail, mas sem título, empresa ou local reconhecidos


def read_email(html: str, received_at: int = 0) -> Reading:
    """Cada vaga é um título com link para /jobs/view/<id>, seguido de "Empresa · Local".
    Não depende de classes nem da estrutura das tabelas, que mudam mais."""
    found: dict[str, Posting] = {}
    linked: dict[str, None] = {}
    last: tuple[str, str] | None = None  # último texto com link de vaga: (id, texto)
    for link, text in _lines(_soup(html)):
        if link and _HEADING.match(text):
            continue
        if link:
            linked[link] = None
        if " · " in text and last:
            (job_id, title), last = last, None
            company, location = (part.strip() for part in text.split(" · ", 1))
            if job_id not in found and company and location:
                url = JOB_URL.format(id=job_id)
                found[job_id] = Posting(
                    source="linkedin",
                    company=company,
                    id=job_id,
                    title=title,
                    url=url,
                    apply_url=url,
                    country=country_from_text(location),
                    location=location,
                    workplace_type=workplace_from_text(location),
                    published_at=parse_date(received_at) if received_at else None,
                )
        elif link:
            last = (link, text)
    return Reading(list(found.values()), [i for i in linked if i not in found])


def _soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["head", "script", "style", "title"]):
        tag.decompose()
    for comment in soup.find_all(string=lambda t: isinstance(t, PreformattedString)):
        comment.extract()
    return soup


def _job_id(tag: Tag) -> str:
    found = _JOB_LINK.match(str(tag.get("href") or "")) if tag.name == "a" else None
    return found.group(1) if found else ""


def _lines(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """Texto do e-mail em linhas, cada uma com o id da vaga do link em que está (ou '')."""
    lines: list[tuple[str, str]] = []
    pending: list[str] = []

    def flush(link: str) -> None:
        text = " ".join(_INVISIBLE.sub("", "".join(pending)).split())
        pending.clear()
        if text:
            lines.append((link, text))

    def walk(node: Tag, link: str) -> None:
        for child in node.children:
            if not isinstance(child, Tag):
                pending.append(str(child))
                continue
            block = child.name in _BLOCKS
            if block:
                flush(link)
            inner = _job_id(child) if child.name == "a" else link
            walk(child, inner)
            if block:
                flush(inner)

    walk(soup, "")
    flush("")
    return lines


# ------------------------------------------------------------ amostras de e-mails


def anonymize(html: str, recipient: str = "") -> str:
    """O e-mail sem dados pessoais, para servir de fixture ou ser mostrado a uma IA: só ficam a
    estrutura, os links sem parâmetros e os textos do trecho das vagas."""
    soup = _soup(html)
    nodes = list(soup.descendants)
    jobs = [i for i, n in enumerate(nodes) if isinstance(n, Tag) and _job_id(n)]
    texts = [i for i, n in enumerate(nodes) if not isinstance(n, Tag) and n.strip()]
    after = [i for i in texts if jobs and i > jobs[-1]]
    end = after[min(len(after), 4) - 1] if after else -1  # título, empresa e local da última vaga
    name, address = parseaddr(recipient)
    personal = [address, *(part for part in name.split() if len(part) > 2)]
    pattern = re.compile("|".join(re.escape(p) for p in personal if p) or r"(?!)", re.I)
    for i in texts:
        keep = bool(jobs) and jobs[0] < i <= end
        nodes[i].replace_with(pattern.sub("[nome]", str(nodes[i])) if keep else "[texto]")
    for tag in soup.find_all(True):
        href = str(tag.get("href") or "")
        tag.attrs = {}
        if tag.name == "a" and (url := urlsplit(href)).hostname:
            public = (url.hostname or "").endswith("linkedin.com")
            tag["href"] = f"https://{url.hostname}{url.path}" if public else "#"
    return str(soup)


def save_sample(folder: Path, message: Message) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{re.sub(r'[^A-Za-z0-9]', '', message.id) or 'sem-id'}.html"
    path.write_text(anonymize(message.html, message.recipient), encoding="utf-8")
    return path
