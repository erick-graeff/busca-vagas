"""Busca: fetch → dedupe → perfil → regras → novas? → descrição → match → notify → vistas e mapa
de habilidades → report.

Com `notify` (o cron), as vagas novas entram no pipeline em disco (veja pipeline.py) e cada etapa
grava o que fez. Sem `notify`, a execução é só uma consulta e não mexe nele.
"""

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from busca_vagas.application.ports.descriptions import DescriptionFinder
from busca_vagas.application.ports.inbound import Discarded, Issue, SearchReport, SearchRequest
from busca_vagas.application.ports.notifier import Notifier, NotifierError, is_critical
from busca_vagas.application.ports.skills import SkillsBoard, SkillsBoardError
from busca_vagas.application.ports.sources import JobSource, SourceError, TriageSource
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.application.use_cases.alerts import AlertState
from busca_vagas.application.use_cases.classify_skills import SkillClassifier
from busca_vagas.application.use_cases.match_jobs import MatchJobs
from busca_vagas.application.use_cases.pipeline import Pipeline, PipelineItem, Stage
from busca_vagas.application.use_cases.skills import SkillsCatalog
from busca_vagas.domain.areas import JobArea, area_rejection
from busca_vagas.domain.filtering import passes_profile, rank, rejection, same_job_key, score
from busca_vagas.domain.models import Posting, ScoredPosting
from busca_vagas.domain.rules import FilterRules, SearchProfile

SEEN_NAMESPACE = "seen"
AI_NAMESPACE = "ai"  # "paused_until": a IA recusou por cota e disse quando volta
MAX_AI_FAILURES = 3  # falhas seguidas que indicam IA fora do ar ou sem cota: para por esta execução
MAX_ATTEMPTS = 5  # falhas da própria vaga numa etapa; depois disso ela segue sem o resultado


@dataclass(frozen=True)
class SourceSpec:
    source: JobSource
    profile: SearchProfile
    discovered: bool = False  # veio do `discover`: uma falha isolada não vira aviso


@dataclass(frozen=True)
class TriageSpec(SourceSpec):
    """Vagas que a pessoa pediu para avaliar: valem mais que as de outra fonte, entram mesmo se já
    foram vistas, e as reprovadas são devolvidas com o motivo."""

    source: TriageSource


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
        skill_classifier: SkillClassifier | None = None,  # categoria e área das habilidades novas
        finder: DescriptionFinder | None = None,  # completa as vagas sem descrição
        max_minutes: float = 25,  # depois disso não começa outra vaga: fica para a próxima execução
        areas: frozenset[JobArea] = frozenset(),  # áreas aceitas, na avaliação da IA (vazio = todas)
        workers: int = 4,  # consultas simultâneas a cada plataforma
        clock: Callable[[], datetime] = datetime.now,
        monotonic: Callable[[], float] = time.monotonic,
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
        self._skill_classifier = skill_classifier
        self._finder = finder
        self._max_seconds = max_minutes * 60
        self._monotonic = monotonic
        self._areas = areas
        self._workers = workers
        self._clock = clock

    def run(self, request: SearchRequest) -> SearchReport:
        if request.match and self._matcher is None:
            raise ValueError("match solicitado, mas nenhum matcher foi configurado")

        now = self._clock()
        self._deadline = self._monotonic() + self._max_seconds
        errors: list[Issue] = []
        discarded: list[Discarded] = []

        # [1] fetch e [2] dedupe por Posting.key (a primeira fonte que trouxer a vaga vence)
        candidates: dict[str, tuple[Posting, SearchProfile]] = {}
        triage: dict[str, TriageSource] = {}  # vagas que esperam uma resposta
        total = 0
        discovered_failures: list[str] = []
        for spec, postings in zip(self._sources, self._fetch_all(), strict=True):
            if isinstance(postings, SourceError):
                if spec.discovered:
                    discovered_failures.append(str(postings))
                else:
                    errors += [Issue(k or spec.source.name, v) for k, v in postings.problems.items()]
                postings = postings.postings
            total += len(postings)
            for p in postings:
                if isinstance(spec, TriageSpec):
                    triage[p.key] = spec.source
                    candidates[p.key] = (p, spec.profile)
                else:
                    candidates.setdefault(p.key, (p, spec.profile))

        discovered = sum(s.discovered for s in self._sources)
        if discovered_failures and len(discovered_failures) * 2 > discovered:  # não é caso isolado
            errors.append(
                Issue(
                    "empresas do discover",
                    f"{len(discovered_failures)} de {discovered} falharam "
                    f"(última: {discovered_failures[-1]})",
                )
            )

        # [3] perfil e [4] regras
        results: list[ScoredPosting] = []
        # a mesma vaga numa fonte com descrição vale mais que a do alerta por e-mail
        described = {same_job_key(p) for p, _ in candidates.values() if p.description}
        for posting, profile in candidates.values():
            if not posting.description and same_job_key(posting) in described:
                continue
            if not passes_profile(posting, profile, self._rules, now):
                continue
            if (scored := score(posting, self._rules, profile.allow_missing_description)) is not None:
                results.append(scored)

        # [5] novas?
        new = [
            r
            for r in results
            if r.posting.key in triage or not self._store.has(SEEN_NAMESPACE, r.posting.key)
        ]
        known = [] if request.new_only else [r for r in results if r not in new]

        if not request.notify:  # só consulta: [6] match na hora, sem tocar no pipeline
            shown = new + known
            if request.match:
                errors += self._match_now(shown)
                shown = self._wanted_areas(shown, discarded)
            report = SearchReport(
                generated_at=now,
                total_fetched=total,
                results=rank(shown),
                new_keys=frozenset(r.posting.key for r in new),
                errors=errors,
                discarded=discarded,
            )
        else:
            pipeline = Pipeline(self._store, self._clock)
            with self._store.batch():
                for r in new:
                    if r.posting.key not in pipeline:
                        pipeline.add(r, self._first_stage(r))
            selected = {r.posting.key for r in results}
            reasons = {
                k: rejection(*candidates[k], self._rules, now)
                for k in triage
                if k not in selected and k not in pipeline
            }
            errors += self._reject(reasons, triage)[1]
            # [6] cada etapa processa as vagas que estão nela, inclusive as de execuções anteriores
            errors += self._find_descriptions(pipeline, now)
            if request.match:
                errors += self._evaluate(pipeline)
                errors += self._discard_areas(pipeline, triage, discarded, now)
                errors += self._match_now(known)
                known = self._wanted_areas(known, discarded)
            ready = [i for i in pipeline.items(Stage.NOTIFY) if not self._area_rejection(i.result)]
            if not request.match:  # sem IA nesta execução: entrega sem a nota
                ready += pipeline.items(Stage.MATCH)
            report = self._deliver(pipeline, ready, known, errors, total, now)
            report.discarded = discarded

        # [9] report (console, arquivo), já com eventuais erros de notificação
        for reporter in self._reporters:
            reporter.notify(report)
        return report

    # --- etapas do pipeline ----------------------------------------------------------------

    def _first_stage(self, r: ScoredPosting) -> Stage:
        if not r.title_only:
            return Stage.MATCH
        return Stage.DESCRIPTION if self._finder else Stage.NOTIFY

    @staticmethod
    def _reject(reasons: dict[str, str], triage: dict[str, TriageSource]) -> tuple[set[str], list[Issue]]:
        """Devolve à fonte de triagem as vagas reprovadas. Retorna as que não deu para devolver."""
        by_source: dict[str, tuple[TriageSource, dict[str, str]]] = {}
        for key, reason in reasons.items():
            by_source.setdefault(triage[key].name, (triage[key], {}))[1][key] = reason
        failed: set[str] = set()
        errors = []
        for source, rejected in by_source.values():
            try:
                source.reject(rejected)
            except SourceError as e:  # a linha continua esperando: tenta de novo na próxima
                failed |= set(rejected)
                errors.append(Issue(f"{source.name}: vagas reprovadas", str(e)))
        return failed, errors

    def _area_rejection(self, r: ScoredPosting) -> str:
        return area_rejection(r.match.area, self._areas) if r.match else ""

    def _wanted_areas(self, results: list[ScoredPosting], discarded: list[Discarded]) -> list[ScoredPosting]:
        discarded += [Discarded(r.posting, why) for r in results if (why := self._area_rejection(r))]
        return [r for r in results if not self._area_rejection(r)]

    def _discard_areas(
        self,
        pipeline: Pipeline,
        triage: dict[str, TriageSource],
        discarded: list[Discarded],
        now: datetime,
    ) -> list[Issue]:
        """Tira do pipeline as vagas já avaliadas que são de uma área que não interessa. Elas viram
        vistas, com o motivo, e as da triagem são devolvidas."""
        found = {
            i.key: (i, why) for i in pipeline.items(Stage.NOTIFY) if (why := self._area_rejection(i.result))
        }
        failed, errors = self._reject({k: why for k, (_, why) in found.items() if k in triage}, triage)
        with self._store.batch():
            for key, (item, why) in found.items():
                if key in failed:  # fica no pipeline, sem ser notificada, para devolver na próxima
                    continue
                seen = {"first_seen": item.queued_at or now.isoformat(), "discarded": why}
                self._store.set(SEEN_NAMESPACE, key, seen)
                pipeline.remove(key)
                discarded.append(Discarded(item.result.posting, why))
        return errors

    def _out_of_time(self) -> bool:
        return self._monotonic() >= self._deadline

    def _find_descriptions(self, pipeline: Pipeline, now: datetime) -> list[Issue]:
        """Troca a vaga sem descrição pela mesma vaga na página da empresa, quando existe."""
        last_error = ""
        for item in pipeline.items(Stage.DESCRIPTION):
            if self._out_of_time():
                break
            original = item.result.posting
            try:
                found = self._finder.find(original) if self._finder else None
            except SourceError as e:
                item.attempts, item.error = item.attempts + 1, str(e)
                last_error = str(e)
                if item.attempts >= MAX_ATTEMPTS:
                    item.move(Stage.NOTIFY)
                pipeline.save(item)
                continue
            if found is None:  # segue só com o título
                item.move(Stage.NOTIFY)
                pipeline.save(item)
                continue
            # daqui em diante ela é a vaga da empresa: agora dá para exigir a palavra obrigatória
            found = replace(
                found,
                country=found.country or original.country,
                location=found.location or original.location,
                workplace_type=found.workplace_type or original.workplace_type,
            )
            scored = score(found, self._rules)
            duplicated = found.key in pipeline or self._store.has(SEEN_NAMESPACE, found.key)
            if scored and not duplicated:
                pipeline.add(scored, Stage.MATCH)
            outcome = {"same_as": found.key} if scored else {"discarded": "a descrição não passou no filtro"}
            self._store.set(SEEN_NAMESPACE, item.key, {"first_seen": now.isoformat(), **outcome})
            pipeline.remove(item.key)
        return [Issue("descrição das vagas por e-mail", last_error)] if last_error else []

    def _evaluate(self, pipeline: Pipeline) -> list[Issue]:
        """Nota da IA. Cada resultado é gravado na hora; as que faltarem ficam para a próxima."""
        if not pipeline.items(Stage.MATCH):
            return []
        paused_until = self._store.get(AI_NAMESPACE, "paused_until")
        if paused_until and self._clock() < datetime.fromisoformat(paused_until):
            return [self._quota_issue(pipeline, paused_until)]

        failed: list[PipelineItem] = []
        streak, any_ok = 0, False
        # as que já falharam vão para o fim, para não travar as outras
        for item in sorted(pipeline.items(Stage.MATCH), key=lambda i: bool(i.error)):
            if streak >= MAX_AI_FAILURES or self._out_of_time():
                break
            result = self._matcher.match(item.result.posting)
            if result.retry_after is not None:  # cota: não é culpa da vaga, e insistir não adianta
                paused_until = (self._clock() + timedelta(seconds=result.retry_after)).isoformat()
                self._store.set(AI_NAMESPACE, "paused_until", paused_until)
                return [self._quota_issue(pipeline, paused_until)]
            if result.ok:
                streak, any_ok = 0, True
                item.result.match = result
                item.move(Stage.NOTIFY)
            else:
                streak += 1
                item.error = result.error
                failed.append(item)
            pipeline.save(item)
        if not failed:
            return []
        last_error = failed[-1].error
        if any_ok:  # a IA respondeu para outras: conta como falha da vaga
            for item in failed:
                item.attempts += 1
                if item.attempts >= MAX_ATTEMPTS:
                    item.move(Stage.NOTIFY)
                pipeline.save(item)
        waiting = len(pipeline.items(Stage.MATCH))
        return [Issue("avaliação com IA", f"{waiting} vagas aguardam a próxima execução ({last_error})")]

    @staticmethod
    def _quota_issue(pipeline: Pipeline, paused_until: str) -> Issue:
        waiting = len(pipeline.items(Stage.MATCH))
        back = datetime.fromisoformat(paused_until)
        return Issue(
            "avaliação com IA",
            f"a cota de uso acabou; {waiting} vagas aguardam na fila e voltam a ser avaliadas "
            f"depois de {back:%d/%m %H:%M}",
        )

    def _match_now(self, results: list[ScoredPosting]) -> list[Issue]:
        errors, streak = [], 0
        for r in results:
            if r.title_only:  # sem descrição, a nota da IA seria um chute
                continue
            if streak >= MAX_AI_FAILURES:
                break
            r.match = self._matcher.match(r.posting)
            streak = 0 if r.match.ok else streak + 1
            if not r.match.ok:
                errors.append(Issue(f"match {r.posting.key}", r.match.error))
            if r.match.retry_after is not None:
                break
        return errors

    def _deliver(
        self,
        pipeline: Pipeline,
        ready: list[PipelineItem],
        known: list[ScoredPosting],
        errors: list[Issue],
        total: int,
        now: datetime,
    ) -> SearchReport:
        """[7] notify: cada notificador recebe só o que ainda não recebeu. [8] As vagas entregues a
        todos viram vistas e saem do pipeline; se um falhar, ele tenta de novo na próxima."""

        def report_for(items: list[PipelineItem]) -> SearchReport:
            return SearchReport(
                generated_at=now,
                total_fetched=total,
                results=rank([i.result for i in items] + known),
                new_keys=frozenset(i.key for i in items),
                errors=errors,
                pending=len(pipeline.items()) - len(ready),
                new_issues=new_issues,
                resolved=resolved,
            )

        alerts = AlertState(self._store)
        new_issues, resolved = alerts.diff(errors)  # cada falha é avisada uma vez
        current_issues = list(errors)
        alerted = True
        names = [getattr(n, "type", type(n).__name__) for n in self._notifiers]
        for name, notifier in zip(names, self._notifiers, strict=True):
            waiting = [i for i in ready if name not in i.delivered]
            try:
                notifier.notify(report_for(waiting))
            except NotifierError as e:
                alerted = alerted and not is_critical(notifier)
                errors.append(Issue(f"notificação {type(notifier).__name__}", str(e)))
                continue
            with self._store.batch():
                for item in waiting:
                    item.delivered.append(name)
                    pipeline.save(item)
        if alerted:
            alerts.replace(current_issues, now)

        report = report_for(ready)
        done = [i for i in ready if set(names) <= set(i.delivered)]
        with self._store.batch():
            for item in done:
                self._store.set(SEEN_NAMESPACE, item.key, {"first_seen": item.queued_at or now.isoformat()})
                if self._catalog and not item.result.title_only:
                    self._catalog.record(item.result)
                pipeline.remove(item.key)
        if self._catalog and done:  # habilidades e prioridades recalculadas com as vagas novas
            self._catalog.rebuild()
            if self._skills_board:
                try:
                    synced = self._catalog.sync(
                        self._skills_board, self._skills_min_postings, classifier=self._skill_classifier
                    )
                    if synced.classify_error:
                        errors.append(Issue("categorias das habilidades", synced.classify_error))
                except SkillsBoardError as e:
                    errors.append(Issue("habilidades no quadro", str(e)))
        return report

    # --- busca -----------------------------------------------------------------------------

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
