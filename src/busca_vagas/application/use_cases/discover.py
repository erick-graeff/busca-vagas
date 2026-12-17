"""Descoberta de empresas: percorre as listas públicas de cada plataforma e guarda as empresas
com ao menos uma vaga que interessa (título, perfil e contratação no Brasil/LATAM ou remota).

A varredura é longa, então o progresso é gravado aos poucos: se for interrompida, a próxima
execução continua de onde parou. As plataformas andam ao mesmo tempo (são servidores diferentes),
cada uma com algumas consultas simultâneas; o ritmo máximo é controlado pelo CompanyProber.

Tabelas no KeyValueStore:
- "discover": "state" = {started_at, finished_at, done: {plataforma: [empresas]}}.
- "companies": "plataforma:empresa" = {platform, company, jobs, example, first_found, last_found}.
"""

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from busca_vagas.application.ports.discovery import CompanyDirectory, CompanyProber, DiscoveryError
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.domain.filtering import passes_profile, title_passes
from busca_vagas.domain.hiring import can_apply
from busca_vagas.domain.models import Posting
from busca_vagas.domain.rules import FilterRules, SearchProfile

STATE_TABLE = "discover"
COMPANIES_TABLE = "companies"
STATE_KEY = "state"


def is_relevant(posting: Posting, rules: FilterRules, profile: SearchProfile) -> bool:
    """Vale a pena acompanhar? Não olha a data nem a descrição (a consulta leve pode não trazê-la)."""
    return (
        title_passes(posting.title, rules)
        and passes_profile(posting, replace(profile, max_age_days=None), rules)
        and can_apply(posting)
    )


@dataclass
class DiscoverReport:
    skipped: bool = False  # a última varredura completa é recente
    finished_at: str = ""
    complete: bool = False
    checked: int = 0  # empresas consultadas nesta execução
    total_companies: int = 0  # empresas na lista de acompanhamento
    new: list[str] = field(default_factory=list)  # "plataforma:empresa"
    errors: list[str] = field(default_factory=list)


class DiscoverCompanies:
    def __init__(
        self,
        *,
        directory: CompanyDirectory,
        prober: CompanyProber,
        store: KeyValueStore,
        rules: FilterRules,
        profile: SearchProfile,
        platforms: Sequence[str],
        min_interval: timedelta = timedelta(days=1),
        max_failures: int = 20,  # falhas seguidas que fazem desistir da plataforma nesta execução
        save_every: int = 25,
        workers: int = 4,  # consultas simultâneas por plataforma
        clock: Callable[[], datetime] = datetime.now,
        log: Callable[[str], None] = lambda message: None,
    ):
        self._directory = directory
        self._prober = prober
        self._store = store
        self._rules = rules
        self._profile = profile
        self._platforms = list(platforms)
        self._min_interval = min_interval
        self._max_failures = max_failures
        self._save_every = save_every
        self._workers = workers
        self._clock = clock
        self._log = log
        self._lock = threading.Lock()  # o store e o relatório são compartilhados pelas threads
        self._stop = threading.Event()

    def run(self, *, force: bool = False, limit: int | None = None) -> DiscoverReport:
        """`force` ignora a data da última varredura; `limit` = empresas por plataforma."""
        report = DiscoverReport()
        state = self._store.get(STATE_TABLE, STATE_KEY) or {}
        finished = state.get("finished_at") or ""
        in_progress = bool(state.get("started_at"))
        if not in_progress and not force and finished:
            if self._clock() - datetime.fromisoformat(finished) < self._min_interval:
                return DiscoverReport(skipped=True, finished_at=finished, total_companies=self._count())
        if not in_progress:
            state = {"started_at": self._clock().isoformat(), "finished_at": finished, "done": {}}
        self._state = state
        self._save_state()

        self._stop.clear()
        with ThreadPoolExecutor(max_workers=max(1, len(self._platforms))) as pool:
            try:
                futures = [pool.submit(self._sweep, p, limit, report) for p in self._platforms]
                complete = all([f.result() for f in futures])
            finally:  # Ctrl+C: as threads param na próxima empresa, com o progresso salvo
                self._stop.set()

        if complete:
            now = self._clock().isoformat()
            self._state = {"started_at": None, "finished_at": now, "done": {}}
            self._save_state()
            report.finished_at = now
        report.complete = complete
        report.total_companies = self._count()
        return report

    def _sweep(self, platform: str, limit: int | None, report: DiscoverReport) -> bool:
        """Percorre uma plataforma. True = não falta nenhuma empresa."""
        try:
            companies = self._directory.companies(platform)
        except DiscoveryError as e:
            with self._lock:
                report.errors.append(f"{platform}: {e}")
            return False
        with self._lock:
            done = set(self._state["done"].get(platform, []))
        pending = [c for c in dict.fromkeys(companies) if c not in done]
        batch = pending if limit is None else pending[:limit]
        self._log(f"{platform}: {len(pending)} empresas a consultar de {len(companies)}")

        queue = iter(batch)
        failed: list[str] = []  # falhas seguidas: só contam como feitas se outra empresa responder
        checked = 0
        gave_up = False

        def work() -> None:
            nonlocal checked, gave_up
            while True:
                with self._lock:
                    if gave_up or self._stop.is_set() or (company := next(queue, None)) is None:
                        return
                try:
                    postings = self._prober.probe(platform, company)
                except DiscoveryError as e:
                    with self._lock:
                        failed.append(company)
                        if len(failed) >= self._max_failures and not gave_up:
                            gave_up = True
                            report.errors.append(
                                f"{platform}: {len(failed)} falhas seguidas, parei por agora (última: {e})"
                            )
                    continue
                with self._lock:
                    checked += 1
                    done.add(company)
                    if not gave_up:
                        done.update(failed)
                        failed.clear()
                    self._update(platform, company, postings or [], report)
                    if checked % self._save_every == 0:
                        self._save_done(platform, done)
                    if checked % 500 == 0:
                        self._log(f"{platform}: {checked}/{len(batch)}")

        try:
            with ThreadPoolExecutor(self._workers) as pool:
                futures = [pool.submit(work) for _ in range(self._workers)]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:  # bug numa thread: as outras param na próxima empresa
                    self._stop.set()
                    raise
            if not gave_up and not self._stop.is_set():
                done.update(failed)  # falhas isoladas no fim da lista
        finally:
            with self._lock:
                self._save_done(platform, done)
                report.checked += checked
        return all(c in done for c in pending)

    def _update(self, platform: str, company: str, postings: list[Posting], report: DiscoverReport) -> None:
        key = f"{platform}:{company}"
        relevant = [p for p in postings if is_relevant(p, self._rules, self._profile)]
        previous = self._store.get(COMPANIES_TABLE, key)
        if not relevant:
            if previous is not None:
                self._store.delete(COMPANIES_TABLE, key)
            return
        now = self._clock().isoformat()
        if previous is None:
            report.new.append(key)
        row = {
            "platform": platform,
            "company": company,
            "jobs": len(relevant),
            "example": relevant[0].title,
            "first_found": (previous or {}).get("first_found", now),
            "last_found": now,
        }
        self._store.set(COMPANIES_TABLE, key, row)

    def _save_done(self, platform: str, done: set[str]) -> None:
        self._state["done"][platform] = sorted(done)
        self._save_state()

    def _save_state(self) -> None:
        self._store.set(STATE_TABLE, STATE_KEY, self._state)

    def _count(self) -> int:
        return len(self._store.items(COMPANIES_TABLE))
