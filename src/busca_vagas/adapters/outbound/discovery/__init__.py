"""Listas públicas de empresas e consulta leve às vagas de cada uma, para o `discover`.

As listas são do projeto job-board-aggregator (MIT), o mesmo que o career-ops usa:
https://github.com/Feashliaa/job-board-aggregator
"""

import re
import threading
import time
from urllib.parse import unquote

import requests

from busca_vagas.adapters.outbound.sources._common import get_json
from busca_vagas.adapters.outbound.sources.ashby import AshbySource
from busca_vagas.adapters.outbound.sources.greenhouse import GreenhouseSource
from busca_vagas.adapters.outbound.sources.lever import LeverSource
from busca_vagas.application.ports.discovery import DiscoveryError
from busca_vagas.application.ports.sources import SourceError
from busca_vagas.domain.models import Posting

DIRECTORY_URL = (
    "https://raw.githubusercontent.com/Feashliaa/job-board-aggregator/main/data/{platform}_companies.json"
)
MAX_ATTEMPTS = 3  # por empresa, quando a plataforma pede para diminuir o ritmo
MAX_WAIT = 120  # espera máxima quando a plataforma pede para diminuir o ritmo (429)
_SLUG = re.compile(r"[\w][\w .&+-]*")  # a lista é de terceiros: só entra o que parece um slug

PROBES = {
    "greenhouse": lambda company, timeout: GreenhouseSource(company, timeout, content=False),
    "lever": LeverSource,
    "ashby": AshbySource,
}


class AggregatorDirectory:
    def __init__(self, timeout: float = 60):
        self.timeout = timeout

    def companies(self, platform: str) -> list[str]:
        try:
            data = get_json(
                DIRECTORY_URL.format(platform=platform),
                timeout=self.timeout,
                what=f"a lista de empresas ({platform})",
            )
        except SourceError as e:
            raise DiscoveryError(str(e)) from e
        slugs = [unquote(s).strip() for s in data if isinstance(s, str)] if isinstance(data, list) else []
        valid = [s for s in slugs if _SLUG.fullmatch(s)]
        if not valid:
            raise DiscoveryError(f"a lista de empresas ({platform}) veio vazia ou mudou de formato")
        return valid


class Pacer:
    """Ritmo compartilhado por várias threads: no máximo um início de consulta a cada `delay`."""

    def __init__(self, delay: float):
        self._delay = delay
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self._delay
        if start > now:
            time.sleep(start - now)

    def hold(self, seconds: float) -> None:
        """A plataforma pediu uma pausa: ninguém começa outra consulta antes disso."""
        with self._lock:
            self._next = max(self._next, time.monotonic() + seconds)


class BoardProber:
    """Uma requisição por empresa, no ritmo máximo de uma a cada `delay` em cada plataforma."""

    def __init__(self, delay: float = 0.15, timeout: float = 20):
        self.timeout = timeout
        self._pacers = {platform: Pacer(delay) for platform in PROBES}

    def probe(self, platform: str, company: str) -> list[Posting] | None:
        source = PROBES[platform](company, self.timeout)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._pacers[platform].wait()
            try:
                return source.fetch()
            except SourceError as e:
                response = getattr(e.__cause__, "response", None)
                status = getattr(response, "status_code", None)
                if status == 404:
                    return None
                if status == 429 and attempt < MAX_ATTEMPTS:
                    self._pacers[platform].hold(_retry_after(response))
                    continue
                raise DiscoveryError(str(e)) from e
        raise AssertionError("inalcançável")


def _retry_after(response: requests.Response) -> float:
    try:
        return min(float(response.headers.get("Retry-After", 30)), MAX_WAIT)
    except ValueError:  # a data por extenso também é válida no cabeçalho
        return 30
