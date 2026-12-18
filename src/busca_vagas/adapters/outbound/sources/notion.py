"""Fonte `notion`: as linhas da base de vagas com Status "Aguardando triagem", que você (ou um chat
com acesso ao Notion) preenche. A descrição da vaga é o corpo da página.

Usa a base e o token do notificador `notion`. As linhas aprovadas passam a "Nova", com a nota da IA
(quem grava é o notificador); as reprovadas pelo filtro passam a "Descartada", com o motivo. Uma
linha sem empresa, vaga, link ou descrição continua esperando e vira aviso.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from busca_vagas.adapters.outbound.notion import (
    COL_COMPANY,
    COL_ID,
    COL_LINK,
    COL_REASON,
    COL_STATUS,
    COL_TITLE,
    REJECTED_STATUS,
    TRIAGE_STATUS,
    NotionClient,
    NotionError,
    posting_from_row,
    to_properties,
)
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting


class NotionTriageSource:
    type = "notion"

    def __init__(self, client: NotionClient):
        self.client = client
        self._pages: dict[str, list[str]] = {}  # Posting.key -> linhas lidas

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> "NotionTriageSource":
        return cls(NotionClient.from_options(options))

    @property
    def name(self) -> str:
        return "notion:triagem"

    def fetch(self) -> list[Posting]:
        self._pages = {}
        postings: list[Posting] = []
        problems: dict[str, str] = {}
        try:
            for page in self._waiting():
                posting = posting_from_row(page)
                posting = replace(posting, description=self.client.page_text(page["id"]))
                required = {
                    COL_COMPANY: posting.company,
                    COL_TITLE: posting.title,
                    COL_LINK: posting.url,
                    "descrição no corpo da página": posting.description,
                }
                if missing := [name for name, value in required.items() if not value]:
                    label = posting.title or posting.company or page.get("url") or page["id"]
                    problems[f"linha incompleta no Notion ({label})"] = f"falta: {', '.join(missing)}"
                    continue
                self._pages.setdefault(posting.key, []).append(page["id"])
                postings.append(posting)
        except NotionError as e:
            raise SourceError(str(e), postings, {**problems, "": str(e)}) from None
        if problems:
            raise SourceError("linhas incompletas no Notion", postings, problems)
        return postings

    def _waiting(self) -> list[dict]:
        kind = self.client.schema().get(COL_STATUS, "")
        if TRIAGE_STATUS not in self.client.options(COL_STATUS):  # filtrar por ela seria um erro
            return []
        return self.client.pages({"property": COL_STATUS, kind: {"equals": TRIAGE_STATUS}})

    def reject(self, reasons: Mapping[str, str]) -> None:
        try:
            schema = self.client.schema()
            for key, reason in reasons.items():
                values = {COL_STATUS: REJECTED_STATUS, COL_REASON: f"Filtro: {reason}.", COL_ID: key}
                for page_id in self._pages.get(key, []):
                    self.client.update_page(page_id, to_properties(values, schema))
        except NotionError as e:
            raise SourceError(str(e)) from None
