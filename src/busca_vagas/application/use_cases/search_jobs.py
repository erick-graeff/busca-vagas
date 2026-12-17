"""Pipeline: fetch → dedupe → perfil → regras → novas? → match → notify → marcar vistas e
mapa de habilidades → report."""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime

from busca_vagas.application.ports.inbound import Issue, SearchReport, SearchRequest
from busca_vagas.application.ports.notifier import Notifier, NotifierError, is_critical
from busca_vagas.application.ports.skills import SkillsBoard, SkillsBoardError
from busca_vagas.application.ports.sources import JobSource, SourceError
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.application.use_cases.alerts import AlertState
from busca_vagas.application.use_cases.match_jobs import MatchJobs
from busca_vagas.application.use_cases.skills import SkillsCatalog
from busca_vagas.domain.filtering import passes_profile, rank, score
from busca_vagas.domain.models import Posting, ScoredPosting
from busca_vagas.domain.rules import FilterRules, SearchProfile

SEEN_NAMESPACE = "seen"


@dataclass(frozen=True)
class SourceSpec:
    source: JobSource
    profile: SearchProfile


class SearchJobsService:
    """Implementa a porta de entrada `SearchJobs`."""

    def __init__(
        self,
        *,
        sources: Sequence[SourceSpec],
        rules: FilterRules,
        store: KeyValueStore,
        reporters: Sequence[Notifier] = (),  # sempre acionados (console, arquivo)
        notifiers: Sequence[Notifier] = (),  # só com request.notify (Telegram...)
        matcher: MatchJobs | None = None,
        catalog: SkillsCatalog | None = None,  # mapa de habilidades (vagas notificadas)
        skills_board: SkillsBoard | None = None,  # quadro externo de habilidades (Notion)
        skills_min_postings: int = 2,
        workers: int = 4,  # consultas simultâneas a cada plataforma
        clock: Callable[[], datetime] = datetime.now,
    ):
        self._sources = sources
        self._rules = rules
        self._store = store
        self._reporters = reporters
        self._notifiers = notifiers
        self._matcher = matcher
        self._catalog = catalog
        self._skills_board = skills_board
        self._skills_min_postings = skills_min_postings
        self._workers = workers
        self._clock = clock

    def run(self, request: SearchRequest) -> SearchReport:
        if request.match and self._matcher is None:
            raise ValueError("match solicitado, mas nenhum matcher foi configurado")

        now = self._clock()
        errors: list[Issue] = []

        # [1] fetch e [2] dedupe por Posting.key (a primeira fonte que trouxer a vaga vence)
        candidates: dict[str, tuple[Posting, SearchProfile]] = {}
        total = 0
        for spec, postings in zip(self._sources, self._fetch_all(), strict=True):
            if isinstance(postings, SourceError):
                errors.append(Issue(spec.source.name, str(postings)))
                continue
            total += len(postings)
            for p in postings:
                candidates.setdefault(p.key, (p, spec.profile))

        # [3] perfil e [4] regras
        results: list[ScoredPosting] = []
        for posting, profile in candidates.values():
            if not passes_profile(posting, profile, self._rules, now):
                continue
            if (scored := score(posting, self._rules)) is not None:
                results.append(scored)

        # [5] novas?
        new_keys = frozenset(
            r.posting.key for r in results if not self._store.has(SEEN_NAMESPACE, r.posting.key)
        )
        if request.new_only:
            results = [r for r in results if r.posting.key in new_keys]

        # [6] match com IA
        if request.match:
            for r in results:
                r.match = self._matcher.match(r.posting)
                if not r.match.ok:
                    errors.append(Issue(f"match {r.posting.key}", r.match.error))

        report = SearchReport(
            generated_at=now,
            total_fetched=total,
            results=rank(results),
            new_keys=new_keys,
            errors=errors,
        )

        # [7] notify (antes de marcar vistas: se a entrega falhar, as vagas voltam no próximo cron)
        delivered = True
        if request.notify:
            alerts = AlertState(self._store)
            report.new_issues, report.resolved = alerts.diff(errors)  # cada falha é avisada uma vez
            current_issues = list(errors)
            for notifier in self._notifiers:
                try:
                    notifier.notify(report)
                except NotifierError as e:
                    if is_critical(notifier):
                        delivered = False
                    errors.append(Issue(f"notificação {type(notifier).__name__}", str(e)))
            if delivered:
                alerts.replace(current_issues, now)

        # [8] marcar vistas: só com --notify (uma execução manual não "consome" vagas que o cron
        # ainda vai notificar) e, com match ativo, só as avaliadas com sucesso, para retentar as falhas
        if request.notify and delivered:
            marked = [r for r in results if r.posting.key in new_keys and (r.match is None or r.match.ok)]
            for r in marked:
                self._store.set(SEEN_NAMESPACE, r.posting.key, {"first_seen": now.isoformat()})
                if self._catalog:
                    self._catalog.record(r)
            if self._catalog and marked:  # habilidades e prioridades recalculadas com as vagas novas
                self._catalog.rebuild()
                if self._skills_board:
                    try:
                        self._catalog.sync(self._skills_board, self._skills_min_postings)
                    except SkillsBoardError as e:
                        errors.append(Issue("habilidades no quadro", str(e)))

        # [9] report (console, arquivo), já com eventuais erros de notificação
        for reporter in self._reporters:
            reporter.notify(report)
        return report

    def _fetch_all(self) -> list[list[Posting] | SourceError]:
        """Consulta as fontes em paralelo e devolve os resultados na ordem da configuração (a
        deduplicação depende dela). Cada plataforma ("lever", "gupy"...) tem o seu limite de
        consultas simultâneas: são servidores diferentes, e nenhum recebe uma rajada."""

        def fetch(source: JobSource) -> list[Posting] | SourceError:
            try:
                return source.fetch()
            except SourceError as e:
                return e

        platforms = [spec.source.name.partition(":")[0] for spec in self._sources]
        pools = {platform: ThreadPoolExecutor(self._workers) for platform in set(platforms)}
        with self._store.batch():  # o cache das fontes é gravado uma vez só
            try:
                futures = [
                    pools[platform].submit(fetch, spec.source)
                    for platform, spec in zip(platforms, self._sources, strict=True)
                ]
                return [f.result() for f in futures]
            finally:  # bug ou Ctrl+C: não espera a fila inteira
                for pool in pools.values():
                    pool.shutdown(cancel_futures=True)
