"""Notion: as vagas selecionadas viram linhas de uma base (database) e o currículo adaptado vira
anexo da linha da vaga.

Configuração (um item em "notifiers"):
  {"type": "notion", "token": "ntn_...", "jobs_database_id": "...", "skills_database_id": "..."}
`jobs_database_id` é a base das vagas (id ou link; ou `jobs_data_source_id`, o id da fonte de
dados). `skills_database_id` é a tabela de habilidades, reservada para a sincronização do mapa de
habilidades (ainda não usada). O token também pode vir de $NOTION_TOKEN. A base precisa estar
conectada à integração ("⋯ → Conexões" na página que a contém), senão a API responde que ela
não existe.

Colunas usadas (as que não existirem na base são ignoradas):
  Empresa (título), Vaga, Link, Fonte, Modalidade, Local, Nota IA, Motivo da nota,
  Publicada em, Tipo de candidatura, ID da vaga, Status (sempre "Nova" ao criar), CV adaptado.

Linhas que já existem (mesmo "ID da vaga") nunca são alteradas pelo notificador: o Status e o
resto ficam com você. Só o comando `cv --notion` mexe numa linha existente, e só no anexo.
"""

import mimetypes
import os
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import requests

from busca_vagas.application.ports.inbound import SearchReport
from busca_vagas.application.ports.notifier import NotifierError
from busca_vagas.application.ports.resume import PublishError
from busca_vagas.domain.hiring import guess_language
from busca_vagas.domain.models import Posting, ScoredPosting

API = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"
TOKEN_ENV = "NOTION_TOKEN"
REQUEST_DELAY = 0.35  # a API aceita ~3 requisições por segundo
MAX_TEXT = 2000  # limite do Notion por trecho de texto; textos maiores vão em vários trechos
MAX_PARTS = 100  # limite de trechos por coluna

# coluna -> tipo esperado (usado para montar o valor; o tipo real vem do esquema da base)
COL_COMPANY = "Empresa"
COL_TITLE = "Vaga"
COL_LINK = "Link"
COL_SOURCE = "Fonte"
COL_WORKPLACE = "Modalidade"
COL_LOCATION = "Local"
COL_SCORE = "Nota IA"
COL_REASON = "Motivo da nota"
COL_PUBLISHED = "Publicada em"
COL_APPLY_TYPE = "Tipo de candidatura"
COL_ID = "ID da vaga"
COL_STATUS = "Status"
COL_RESUME = "CV adaptado"
NEW_STATUS = "Nova"

SOURCE_NAMES = {
    "gupy": "Gupy",
    "lever": "Lever",
    "greenhouse": "Greenhouse",
    "ashby": "Ashby",
    "smartrecruiters": "SmartRecruiters",
    "inhire": "InHire",
}
WORKPLACE_NAMES = {"remote": "Remoto", "hybrid": "Híbrido", "onsite": "Presencial"}
_UUID = re.compile(r"[0-9a-f]{32}")


class NotionError(Exception):
    pass


def normalize_id(value: str) -> str:
    """Aceita o id com ou sem hífens, ou o link da base, e devolve no formato com hífens."""
    found = _UUID.search(str(value).replace("-", "").lower())
    if not found:
        raise ValueError(f"id do Notion inválido: {value!r}")
    h = found.group()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


class NotionClient:
    """O mínimo da API do Notion que o busca-vagas usa. Erros viram NotionError, sem o token."""

    def __init__(
        self,
        token: str,
        *,
        database_id: str = "",
        data_source_id: str = "",
        timeout: float = 30,
        delay: float = REQUEST_DELAY,
        session: Any = None,
    ):
        if not database_id and not data_source_id:
            raise ValueError("o Notion exige jobs_database_id (id ou link da base das vagas)")
        self._token = token
        self._database_id = normalize_id(database_id) if database_id else ""
        self._data_source_id = normalize_id(data_source_id) if data_source_id else ""
        self.timeout = timeout
        self.delay = delay
        self._http = session or requests
        self._last = 0.0
        self._schema: dict[str, str] | None = None

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "NotionClient":
        token = options.get("token") or os.environ.get(TOKEN_ENV)
        if not token:
            raise ValueError(f"notificador 'notion' exige token (na config ou em ${TOKEN_ENV})")
        return cls(
            str(token),
            database_id=str(options.get("jobs_database_id") or ""),
            data_source_id=str(options.get("jobs_data_source_id") or ""),
            timeout=options.get("timeout", 30),
        )

    # ------------------------------------------------------------ HTTP

    def _request(self, method: str, path: str, *, json: Any = None, files: Any = None) -> dict:
        headers = {"Authorization": f"Bearer {self._token}", "Notion-Version": NOTION_VERSION}
        for attempt in range(3):
            wait = self._last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                response = self._http.request(
                    method, f"{API}{path}", headers=headers, json=json, files=files, timeout=self.timeout
                )
            except requests.RequestException as e:
                raise NotionError(f"falha de rede ao falar com o Notion ({type(e).__name__})") from None
            finally:
                self._last = time.monotonic()
            if response.status_code == 429 and attempt < 2:  # limite de requisições: espera e tenta
                time.sleep(float(response.headers.get("Retry-After", 1)))
                continue
            break
        try:
            data = response.json()
        except ValueError:
            data = {}
        if not response.ok:
            detail = data.get("message", "") if isinstance(data, dict) else ""
            hint = ""
            if response.status_code == 404:
                hint = " (a base está conectada à integração? '⋯ → Conexões' na base)"
            elif response.status_code == 401:
                hint = " (token inválido?)"
            raise NotionError(f"o Notion respondeu {response.status_code}: {detail}{hint}".rstrip())
        return data

    # ------------------------------------------------------------ base

    @property
    def data_source_id(self) -> str:
        if not self._data_source_id:
            sources = self._request("GET", f"/databases/{self._database_id}").get("data_sources") or []
            if not sources:
                raise NotionError(
                    "a integração vê a base, mas não a fonte de dados dela (é uma visualização "
                    "vinculada de outra base?): conecte a integração à base original ou à página "
                    "que a contém ('⋯ → Conexões'), ou use jobs_data_source_id"
                )
            self._data_source_id = sources[0]["id"]
        return self._data_source_id

    def schema(self) -> dict[str, str]:
        """Nome da coluna -> tipo (title, rich_text, select, status, files...)."""
        if self._schema is None:
            props = self._request("GET", f"/data_sources/{self.data_source_id}").get("properties") or {}
            self._schema = {name: p.get("type", "") for name, p in props.items()}
        return self._schema

    def find_pages(self, column: str, value: str) -> list[dict]:
        kind = self.schema().get(column)
        if kind not in ("rich_text", "title", "url"):
            raise NotionError(f"a base do Notion não tem a coluna de texto '{column}'")
        body = {"filter": {"property": column, kind: {"equals": value}}, "page_size": 10}
        return self._request("POST", f"/data_sources/{self.data_source_id}/query", json=body).get(
            "results", []
        )

    def existing_values(self, column: str) -> set[str]:
        """Todos os valores de uma coluna de texto (para saber o que já está na base)."""
        values: set[str] = set()
        body: dict[str, Any] = {"page_size": 100}
        while True:
            data = self._request("POST", f"/data_sources/{self.data_source_id}/query", json=body)
            for page in data.get("results", []):
                prop = (page.get("properties") or {}).get(column) or {}
                text = plain_text(prop)
                if text:
                    values.add(text)
            if not data.get("has_more"):
                return values
            body["start_cursor"] = data.get("next_cursor")

    def create_page(self, properties: dict) -> dict:
        body = {
            "parent": {"type": "data_source_id", "data_source_id": self.data_source_id},
            "properties": properties,
        }
        return self._request("POST", "/pages", json=body)

    def update_page(self, page_id: str, properties: dict) -> dict:
        return self._request("PATCH", f"/pages/{page_id}", json={"properties": properties})

    def upload_file(self, path: Path) -> str:
        """Envia um arquivo (até 20 MB) e devolve o id do upload, para anexar numa página."""
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        upload = self._request(
            "POST", "/file_uploads", json={"filename": path.name, "content_type": content_type}
        )
        with path.open("rb") as fh:
            self._request(
                "POST", f"/file_uploads/{upload['id']}/send", files={"file": (path.name, fh, content_type)}
            )
        return upload["id"]


def plain_text(prop: Mapping[str, Any]) -> str:
    kind = prop.get("type")
    if kind in ("title", "rich_text"):
        return "".join(part.get("plain_text", "") for part in prop.get(kind) or [])
    if kind == "url":
        return prop.get("url") or ""
    return ""


# ------------------------------------------------------------------ valores das colunas


def _text(value: str) -> list[dict]:
    parts = [value[i : i + MAX_TEXT] for i in range(0, len(value), MAX_TEXT)][:MAX_PARTS]
    return [{"type": "text", "text": {"content": part}} for part in parts]


def property_value(kind: str, value: Any) -> dict | None:
    """Valor no formato da API para uma coluna do tipo `kind`. None = não dá para gravar."""
    if value in (None, ""):
        return None
    match kind:
        case "title":
            return {"title": _text(str(value))}
        case "rich_text":
            return {"rich_text": _text(str(value))}
        case "url":
            return {"url": str(value)}
        case "number":
            return {"number": value}
        case "select":
            return {"select": {"name": str(value).replace(",", " ")}}  # vírgula é proibida no select
        case "status":
            return {"status": {"name": str(value)}}
        case "date":
            return {"date": {"start": str(value)}}
    return None


def posting_values(result: ScoredPosting) -> dict[str, Any]:
    """Coluna -> valor (Python) de uma vaga selecionada."""
    p = result.posting
    ai = result.match if result.match and result.match.ok else None
    return {
        COL_COMPANY: p.company or "?",
        COL_TITLE: f"[EN] {p.title}" if guess_language(p.searchable_text) == "en" else p.title,
        COL_LINK: p.url,
        COL_SOURCE: SOURCE_NAMES.get(p.source, p.source),
        COL_WORKPLACE: WORKPLACE_NAMES.get(p.workplace_type, ""),
        COL_LOCATION: p.location,
        COL_SCORE: ai.score if ai else None,
        COL_REASON: ai.summary if ai else "",
        COL_PUBLISHED: p.published_at.date().isoformat() if p.published_at else "",
        COL_APPLY_TYPE: "Gupy" if p.source == "gupy" else "Site externo",
        COL_ID: p.key,
        COL_STATUS: NEW_STATUS,
    }


def to_properties(values: Mapping[str, Any], schema: Mapping[str, str]) -> dict[str, dict]:
    """Só as colunas que existem na base, no tipo que elas têm lá."""
    properties = {}
    for column, value in values.items():
        kind = schema.get(column)
        converted = property_value(kind, value) if kind else None
        if converted is not None:
            properties[column] = converted
    return properties


# ------------------------------------------------------------------ notificador


class NotionNotifier:
    """Cria uma linha por vaga selecionada que ainda não está na base (pelo "ID da vaga").

    Por padrão sincroniza todas as selecionadas, não só as novas: se o Notion ficar fora do ar
    numa execução, as vagas entram na seguinte. Uma linha apagada à mão volta enquanto a vaga
    continuar selecionada; para descartar, use o Status.
    """

    type = "notion"
    critical = False  # uma falha aqui não faz o Telegram reenviar as vagas no próximo cron
    sends_alerts = False  # não recebe avisos de falha (eles iriam para o vazio)

    def __init__(self, client: NotionClient, *, only_new: bool = False):
        self.client = client
        self.only_new = only_new

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "NotionNotifier":
        return cls(NotionClient.from_options(options), only_new=options.get("only_new", False))

    def notify(self, report: SearchReport) -> None:
        results = report.new_results if self.only_new else report.results
        if not results:
            return
        try:
            self.sync(results)
        except NotionError as e:
            raise NotifierError(str(e)) from None

    def sync(self, results: Iterable[ScoredPosting]) -> list[str]:
        """Cria as linhas que faltam. Devolve as chaves criadas."""
        schema = self.client.schema()
        if schema.get(COL_ID) not in ("rich_text", "title", "url"):
            raise NotionError(f"a base do Notion precisa da coluna de texto '{COL_ID}'")
        existing = self.client.existing_values(COL_ID)
        created = []
        for result in results:
            key = result.posting.key
            if key in existing:
                continue
            self.client.create_page(to_properties(posting_values(result), schema))
            existing.add(key)
            created.append(key)
        return created


# ------------------------------------------------------------------ currículo


class NotionResumePublisher:
    """Anexa o PDF do currículo adaptado na coluna "CV adaptado" da linha da vaga."""

    def __init__(self, client: NotionClient):
        self.client = client

    def publish(self, posting: Posting, file: Path) -> str:
        try:
            if self.client.schema().get(COL_RESUME) != "files":
                raise NotionError(f"a base do Notion precisa da coluna de arquivos '{COL_RESUME}'")
            pages = self.client.find_pages(COL_ID, posting.key)
            if not pages:
                raise NotionError(
                    f"a vaga {posting.key} não está no Notion "
                    "(ela entra lá quando o `run --notify` a seleciona)"
                )
            upload_id = self.client.upload_file(file)
            attachment = {"type": "file_upload", "file_upload": {"id": upload_id}, "name": file.name}
            page = self.client.update_page(pages[0]["id"], {COL_RESUME: {"files": [attachment]}})
        except (NotionError, OSError) as e:
            raise PublishError(str(e)) from None
        return page.get("url") or pages[0].get("url", "")
