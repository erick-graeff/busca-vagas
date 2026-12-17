"""Utilitários compartilhados pelas fontes: HTTP educado, texto, datas, modalidade e país."""

import html
import re
import time
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import requests

from busca_vagas.application.ports.sources import SourceError

USER_AGENT = "Mozilla/5.0 (compatible; busca-vagas)"

_TAG = re.compile(r"<[^>]+>")
_BLOCK_END = re.compile(r"</(p|div|li|h[1-6]|tr)>|<br\s*/?>", re.I)
_SPACES = re.compile(r"[ \t\r\f\v]+")


def get_json(
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30,
    what: str = "",
) -> Any:
    """GET que devolve JSON. Qualquer falha (rede, HTTP, JSON inválido) vira SourceError."""
    try:
        response = requests.get(
            url,
            params=params,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})},
        )
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        raise SourceError(f"falha ao consultar {what or url}: {e}") from e


class Throttle:
    """Pausa entre requisições ao mesmo serviço (a primeira não espera)."""

    def __init__(self, delay: float):
        self.delay = delay
        self._first = True

    def wait(self) -> None:
        if not self._first and self.delay > 0:
            time.sleep(self.delay)
        self._first = False


def clean_text(text: str) -> str:
    """HTML (inclusive escapado, como o do Greenhouse) para texto: sem tags nem entidades,
    com quebras de linha nos blocos e espaços normalizados."""
    text = html.unescape(text or "")  # "&lt;p&gt;" vira "<p>" antes de remover as tags
    text = _BLOCK_END.sub("\n", text)
    text = html.unescape(_TAG.sub(" ", text)).replace("\xa0", " ")
    return "\n".join(line for line in (_SPACES.sub(" ", s).strip() for s in text.splitlines()) if line)


def parse_date(value: Any) -> datetime | None:
    """ISO 8601 (com ou sem 'Z') ou epoch em milissegundos. Sem fuso, assume UTC."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


_WORKPLACE = {
    "remote": "remote",
    "remoto": "remote",
    "remota": "remote",
    "fullyremote": "remote",
    "hybrid": "hybrid",
    "hibrido": "hybrid",
    "hibrida": "hybrid",
    "onsite": "onsite",
    "inoffice": "onsite",
    "office": "onsite",
    "presencial": "onsite",
}


def normalize_workplace(value: Any) -> str:
    """'Remote', 'OnSite', 'on-site', 'Híbrido'... para 'remote' | 'hybrid' | 'onsite' | ''."""
    if not isinstance(value, str):
        return ""
    return _WORKPLACE.get(re.sub(r"[^a-z]", "", _ascii(value).lower()), "")


_WORKPLACE_IN_TEXT = [
    ("hybrid", re.compile(r"\b(hybrid|h[ií]brid[oa])\b", re.I)),
    ("remote", re.compile(r"\b(remote|remot[oa]|home ?office|anywhere)\b", re.I)),
    ("onsite", re.compile(r"\b(on-?site|in-?office|presencial)\b", re.I)),
]


def workplace_from_text(text: str) -> str:
    """Modalidade escrita no texto do local (ex.: 'Curitiba | On-site'), ou '' se não houver."""
    for value, pattern in _WORKPLACE_IN_TEXT:
        if pattern.search(text or ""):
            return value
    return ""


def join_locations(main: Any, others: Iterable[Any]) -> str:
    """Local principal e os alternativos, sem repetir: 'New York / São Paulo, Brazil'."""
    names = [n.strip() for n in [main, *others] if isinstance(n, str) and n.strip()]
    return " / ".join(dict.fromkeys(names))


_COUNTRIES = {
    "BR": ["brazil", "brasil"],
    "AR": ["argentina"],
    "CL": ["chile"],
    "CO": ["colombia"],
    "MX": ["mexico"],
    "PE": ["peru"],
    "UY": ["uruguay", "uruguai"],
    "PT": ["portugal"],
    "ES": ["spain", "espanha"],
    "US": ["united states", "usa", "estados unidos"],
    "CA": ["canada"],
    "GB": ["united kingdom", "uk", "reino unido"],
    "DE": ["germany", "alemanha"],
    "NL": ["netherlands", "holanda"],
    "IE": ["ireland", "irlanda"],
}
_COUNTRY_NAMES = {name: code for code, names in _COUNTRIES.items() for name in names}
# capitais/estados brasileiros comuns em locais sem país ("São Paulo", "Curitiba | On-site")
_BR_PLACES = re.compile(
    r"\b(sao paulo|rio de janeiro|curitiba|florianopolis|belo horizonte|porto alegre|recife|"
    r"campinas|brasilia|fortaleza|salvador|joinville|blumenau|barueri)\b"
)
_BR_STATE = re.compile(r",\s*(SP|RJ|MG|PR|SC|RS|BA|PE|CE|DF|GO|ES)\b(,\s*BR)?\s*$")


def country_code(value: Any) -> str:
    """Nome ou código de país ('Brazil', 'br', 'BRA') para ISO 3166-1 alfa-2, ou ''."""
    if not isinstance(value, str) or not value.strip():
        return ""
    raw = value.strip()
    if len(raw) == 2 and raw.isalpha():
        return raw.upper()
    if raw.upper() == "BRA":
        return "BR"
    return _COUNTRY_NAMES.get(_ascii(raw).lower(), "")


def country_from_text(text: str) -> str:
    """País mencionado num texto de local ('Remote - Brazil', 'Curitiba | On-site'), ou ''."""
    norm = _ascii(text or "").lower()
    found = {code for name, code in _COUNTRY_NAMES.items() if re.search(rf"\b{re.escape(name)}\b", norm)}
    if _BR_PLACES.search(norm) or _BR_STATE.search(text or ""):
        found.add("BR")
    return found.pop() if len(found) == 1 else ""  # nenhum ou vários países: desconhecido


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
