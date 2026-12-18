"""Acesso de leitura ao Gmail: login OAuth no navegador e consulta de mensagens.

Arquivos em `<data_dir>/gmail/` (fora do git):
- credentials.json: o cliente OAuth do tipo "App para computador", baixado do Google Cloud.
- token.json: a autorização da conta, gravada por `busca-vagas gmail --login`.

O escopo é só `gmail.readonly`: o programa não consegue enviar, apagar nem alterar nada. Para
revogar: https://myaccount.google.com/permissions
"""

import base64
import hashlib
import json
import os
import secrets
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
LOGIN_COMMAND = "busca-vagas gmail --login"
LOGIN_TIMEOUT = 300  # segundos para a pessoa autorizar no navegador


class GmailError(Exception):
    pass


class GmailAuthError(GmailError):
    """Só se resolve com a pessoa autorizando de novo (`gmail --login`)."""


@dataclass(frozen=True)
class Message:
    id: str
    sender: str
    recipient: str
    received_at: int  # epoch em milissegundos
    html: str


def credentials_path(data_dir: Path) -> Path:
    return Path(data_dir) / "gmail" / "credentials.json"


def token_path(data_dir: Path) -> Path:
    return Path(data_dir) / "gmail" / "token.json"


def _client(data_dir: Path) -> dict[str, str]:
    path = credentials_path(data_dir)
    try:
        client = json.loads(path.read_text(encoding="utf-8"))["installed"]
        return {"client_id": client["client_id"], "client_secret": client.get("client_secret", "")}
    except FileNotFoundError:
        raise GmailError(f"falta o arquivo {path} (veja 'Vagas por e-mail' no README)") from None
    except (ValueError, KeyError, TypeError):
        raise GmailError(
            f"{path} não é um cliente OAuth do tipo 'App para computador' baixado do Google Cloud"
        ) from None


def _post_token(data: Mapping[str, str], timeout: float) -> dict[str, Any]:
    """As mensagens de erro nunca incluem o corpo da requisição, que tem segredos."""
    try:
        response = requests.post(TOKEN_URL, data=data, timeout=timeout)
        body = response.json()
    except (requests.RequestException, ValueError) as e:
        raise GmailError(f"falha ao falar com o login do Google ({type(e).__name__})") from None
    if not response.ok or "access_token" not in body:
        error = body.get("error", response.status_code) if isinstance(body, dict) else response.status_code
        if error == "invalid_grant":
            raise GmailAuthError(f"a autorização do Gmail expirou ou foi revogada: rode `{LOGIN_COMMAND}`")
        raise GmailError(f"o login do Google recusou o pedido: {error}")
    return body


# ---------------------------------------------------------------------- login


def login(data_dir: Path, open_url: Callable[[str], None], timeout: float = LOGIN_TIMEOUT) -> Path:
    """Abre a página de autorização e espera a resposta num servidor local (127.0.0.1)."""
    client = _client(data_dir)
    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    answer: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            valid = secrets.compare_digest(query.get("state", ""), state)
            if valid:
                answer.update(query)
            self.send_response(200 if valid else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if valid:
                self.wfile.write(b"Pronto. Pode fechar esta aba e voltar ao terminal.")

        def log_message(self, *args):  # a URL tem o código de autorização: não vai para o log
            pass

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}"
        params = {
            "client_id": client["client_id"],
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        open_url(f"{AUTH_URL}?{urlencode(params)}")
        deadline = time.monotonic() + timeout
        while not answer and (left := deadline - time.monotonic()) > 0:
            server.timeout = left
            server.handle_request()
    if "code" not in answer:
        raise GmailError(f"autorização não concluída: {answer.get('error', 'tempo esgotado')}")

    body = _post_token(
        {
            **client,
            "code": answer["code"],
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect,
        },
        timeout=30,
    )
    if SCOPE not in str(body.get("scope", "")).split():
        raise GmailError("a permissão de leitura do Gmail não foi marcada na tela do Google")
    if not body.get("refresh_token"):
        raise GmailError("o Google não devolveu uma autorização duradoura; tente de novo")
    path = token_path(data_dir)
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # só o dono lê
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"refresh_token": body["refresh_token"]}, f)
    return path


# ------------------------------------------------------------------- mensagens


class GmailClient:
    def __init__(self, data_dir: Path, timeout: float = 30):
        self._data_dir = Path(data_dir)
        self._timeout = timeout
        self.expires_at: datetime | None = None  # fim da autorização, conhecido depois do 1º acesso

    def check_access(self) -> datetime | None:
        """Confere a autorização sem ler e-mails. Devolve quando ela vence (None = sem prazo)."""
        self._access_token()
        return self.expires_at

    def search(self, query: str, limit: int = 200) -> list[Message]:
        """Mensagens que casam com a busca (mesma sintaxe da caixa de busca), da mais nova para a
        mais antiga."""
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        ids: list[str] = []
        page = ""
        while len(ids) < limit:
            params = {"q": query, "maxResults": "100", **({"pageToken": page} if page else {})}
            data = self._get(API_URL, params, headers)
            ids += [m["id"] for m in data.get("messages", [])]
            page = data.get("nextPageToken", "")
            if not page:
                break
        return [_parse(self._get(f"{API_URL}/{i}", {"format": "full"}, headers)) for i in ids[:limit]]

    def _access_token(self) -> str:
        client = _client(self._data_dir)
        try:
            refresh = json.loads(token_path(self._data_dir).read_text(encoding="utf-8"))["refresh_token"]
        except (OSError, ValueError, KeyError, TypeError):
            raise GmailAuthError(f"Gmail ainda não autorizado: rode `{LOGIN_COMMAND}`") from None
        data = {**client, "refresh_token": refresh, "grant_type": "refresh_token"}
        body = _post_token(data, self._timeout)
        # só vem quando há prazo: num app em modo de teste, 7 dias depois do login
        left = body.get("refresh_token_expires_in")
        self.expires_at = datetime.now() + timedelta(seconds=left) if isinstance(left, int) else None
        return body["access_token"]

    def _get(self, url: str, params: Mapping[str, str], headers: Mapping[str, str]) -> dict[str, Any]:
        try:
            response = requests.get(url, params=params, headers=headers, timeout=self._timeout)
            body = response.json()
        except (requests.RequestException, ValueError) as e:
            raise GmailError(f"falha ao consultar o Gmail ({type(e).__name__})") from None
        if not response.ok:
            detail = (body.get("error") or {}).get("message", "") if isinstance(body, dict) else ""
            if response.status_code == 401:
                raise GmailAuthError(f"o Gmail recusou a autorização: rode `{LOGIN_COMMAND}`")
            raise GmailError(f"a API do Gmail respondeu {response.status_code}: {detail}".rstrip(": "))
        return body


def _parse(data: Mapping[str, Any]) -> Message:
    payload = data.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    html = next(_bodies(payload, "text/html"), "")
    return Message(
        id=str(data.get("id", "")),
        sender=headers.get("from", ""),
        recipient=headers.get("to", ""),
        received_at=int(data.get("internalDate", 0)),
        html=html,
    )


def _bodies(part: Mapping[str, Any], mime: str) -> Iterator[str]:
    raw = (part.get("body") or {}).get("data")
    if part.get("mimeType") == mime and raw:
        yield base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", errors="replace")
    for child in part.get("parts") or []:
        yield from _bodies(child, mime)
