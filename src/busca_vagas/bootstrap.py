"""Composition root: o ÚNICO módulo que conhece os adapters concretos.

Lê a configuração, instancia os adapters e injeta tudo nos casos de uso.
"""

from collections.abc import Callable
from datetime import timedelta
from importlib import resources
from pathlib import Path

from busca_vagas.adapters.outbound.discovery import AggregatorDirectory, BoardProber
from busca_vagas.adapters.outbound.gmail import GmailClient, GmailError, login
from busca_vagas.adapters.outbound.llm import LLM_BACKENDS
from busca_vagas.adapters.outbound.notifiers import NOTIFIER_TYPES
from busca_vagas.adapters.outbound.notifiers.console import ConsoleNotifier
from busca_vagas.adapters.outbound.notifiers.json_file import JsonFileNotifier
from busca_vagas.adapters.outbound.notion import (
    NotionClient,
    NotionError,
    NotionResumePublisher,
    NotionSkillsBoard,
    find_row_posting,
)
from busca_vagas.adapters.outbound.resume.html_pdf import HtmlPdfRenderer
from busca_vagas.adapters.outbound.sources import SOURCE_TYPES
from busca_vagas.adapters.outbound.sources.cached import CachedSource, cached_postings
from busca_vagas.adapters.outbound.sources.filtered import FilteredSource
from busca_vagas.adapters.outbound.sources.finder import CompanyPageFinder
from busca_vagas.adapters.outbound.sources.inhire import InhireSource
from busca_vagas.adapters.outbound.sources.linkedin_email import LinkedInEmailSource
from busca_vagas.adapters.outbound.sources.notion import NotionTriageSource
from busca_vagas.adapters.outbound.storage.json_store import JsonStore
from busca_vagas.application.ports.notifier import Notifier, sends_alerts
from busca_vagas.application.use_cases.alerts import AlertFailure
from busca_vagas.application.use_cases.classify_skills import SkillClassifier
from busca_vagas.application.use_cases.discover import COMPANIES_TABLE, DiscoverCompanies, is_relevant
from busca_vagas.application.use_cases.match_jobs import MatchJobs
from busca_vagas.application.use_cases.pipeline import Pipeline
from busca_vagas.application.use_cases.search_jobs import (
    SEEN_NAMESPACE,
    SearchJobsService,
    SourceSpec,
    TriageSpec,
)
from busca_vagas.application.use_cases.skills import SkillsCatalog
from busca_vagas.application.use_cases.tailor_resume import TailorResume
from busca_vagas.config.loader import ConfigError, to_profile, to_rules, to_skill_settings
from busca_vagas.config.schema import AppConfig, MatchConfig
from busca_vagas.domain.models import Posting


def _registered(registry: dict, kind: str, type_: str):
    if type_ not in registry:
        available = ", ".join(sorted(registry)) or "nenhum"
        raise ConfigError(f"{kind} '{type_}' desconhecido (disponíveis: {available})")
    return registry[type_]


def _build_llm(cfg: MatchConfig, model: str | None):
    options = cfg.options
    if model:
        options["model"] = model
    return _registered(LLM_BACKENDS, "backend de IA", cfg.backend)(options)


def _prompt(custom: Path | None, default: str) -> str:
    if custom:
        if not custom.exists():
            raise ConfigError(f"prompt não encontrado: {custom}")
        return custom.read_text(encoding="utf-8")
    return resources.files("busca_vagas.prompts").joinpath(default).read_text("utf-8")


def _build_matcher(cfg: MatchConfig | None, store: JsonStore, model: str | None) -> MatchJobs:
    if cfg is None:
        raise ConfigError("--match exige a seção 'match' na configuração")
    if not cfg.resume.exists():
        raise ConfigError(f"currículo não encontrado: {cfg.resume}")
    llm = _build_llm(cfg, model)
    template = _prompt(cfg.prompt, "match.md")
    return MatchJobs(llm, store, template, cfg.resume.read_text(encoding="utf-8"))


def build_search(
    config: AppConfig,
    *,
    refresh: bool = False,
    match: bool = False,
    model: str | None = None,
    notify: bool = False,
) -> SearchJobsService:
    store = JsonStore(config.data_dir)

    sources = []
    for src in config.sources:
        factory = _registered(SOURCE_TYPES, "tipo de fonte", src.type)
        triage = src.type == NotionTriageSource.type
        board = _notion_options(config) if triage else {}
        if board is None:  # é ele que grava a resposta na linha
            raise ConfigError("a fonte 'notion' exige um notificador 'notion' em 'notifiers'")
        try:
            source = factory({**board, **src.options, "data_dir": config.data_dir})
        except ValueError as e:
            raise ConfigError(str(e)) from e
        profile = to_profile(config.profiles[src.profile])
        if triage:  # sem cache: ele traria de volta linhas já respondidas
            sources.append(TriageSpec(source, profile))
        else:
            sources.append(SourceSpec(CachedSource(source, store, refresh=refresh), profile))

    sources += _discovered_sources(config, store, refresh, {s.source.name for s in sources})

    reporters: list[Notifier] = []
    if config.output.console:
        reporters.append(ConsoleNotifier())
    if config.output.json_file:
        reporters.append(JsonFileNotifier(config.output.json_file))

    notifiers: list[Notifier] = []  # só montados com --notify: credenciais não são exigidas sem ele
    for n in config.notifiers if notify else []:
        factory = _registered(NOTIFIER_TYPES, "notificador", n.type)
        try:
            notifiers.append(factory(n.options))
        except ValueError as e:
            raise ConfigError(str(e)) from e

    by_email = any(s.type == LinkedInEmailSource.type for s in config.sources)
    finder = CompanyPageFinder(AggregatorDirectory(), store) if by_email else None

    notion = _notion_options(config) if notify else None
    sync_skills = bool(notion and notion.get("sync_skills"))
    return SearchJobsService(
        sources=sources,
        rules=to_rules(config.filter, config.levels),
        store=store,
        reporters=reporters,
        notifiers=notifiers,
        matcher=_build_matcher(config.match, store, model) if match else None,
        catalog=build_catalog(config),
        skills_board=build_skills_board(config) if sync_skills else None,
        skills_min_postings=skills_min_postings(config),
        skill_classifier=build_skill_classifier(config, model) if sync_skills and match else None,
        areas=frozenset(config.match.areas) if config.match else frozenset(),
        workers=config.workers,
        max_minutes=config.max_minutes,
        finder=finder,
    )


def build_pipeline(config: AppConfig) -> Pipeline:
    return Pipeline(JsonStore(config.data_dir))


def gmail_login(config: AppConfig, open_url: Callable[[str], None]) -> Path:
    try:
        return login(config.data_dir, open_url)
    except GmailError as e:
        raise ConfigError(str(e)) from e


def build_gmail(config: AppConfig) -> GmailClient:
    return GmailClient(config.data_dir)


def build_linkedin_email(config: AppConfig, since_days: int) -> LinkedInEmailSource:
    try:
        return LinkedInEmailSource.from_options({"data_dir": config.data_dir, "since_days": since_days})
    except ValueError as e:
        raise ConfigError(str(e)) from e


def _discovered_sources(
    config: AppConfig, store: JsonStore, refresh: bool, configured: set[str]
) -> list[SourceSpec]:
    """As empresas que o `discover` encontrou e as de `discover.companies`, menos as que já estão em
    `sources`."""
    cfg = config.discover
    if cfg is None:
        return []
    rules, profile = to_rules(config.filter, config.levels), to_profile(config.profiles[cfg.profile])

    def wanted(posting: Posting) -> bool:
        return is_relevant(posting, rules, profile)

    found = [(r["platform"], r["company"]) for r in store.items(COMPANIES_TABLE).values()]
    companies = [(p, c) for p, c in found if p in cfg.platforms]
    companies += [(p, c) for p, names in cfg.companies.items() for c in names]
    specs = []
    for platform, company in dict.fromkeys(companies):
        if platform == InhireSource.type:  # a descrição é uma consulta por vaga: só das que interessam
            source = InhireSource(company, timeout=cfg.timeout, wanted=wanted)
        else:
            source = SOURCE_TYPES[platform]({"company": company, "timeout": cfg.timeout})
        if source.name in configured:
            continue
        relevant = FilteredSource(source, wanted)
        cached = CachedSource(relevant, store, refresh, max_age=timedelta(hours=cfg.refresh_hours))
        specs.append(SourceSpec(cached, profile, discovered=True))
    return specs


def build_discover(config: AppConfig, log: Callable[[str], None] = print) -> DiscoverCompanies:
    cfg = config.discover
    if cfg is None:
        raise ConfigError("`discover` exige a seção 'discover' na configuração (veja config.example.json)")
    return DiscoverCompanies(
        directory=AggregatorDirectory(),
        prober=BoardProber(cfg.delay, cfg.timeout),
        store=JsonStore(config.data_dir),
        rules=to_rules(config.filter, config.levels),
        profile=to_profile(config.profiles[cfg.profile]),
        platforms=cfg.platforms,
        min_interval=timedelta(days=cfg.min_interval_days),
        workers=cfg.workers,
        log=log,
    )


DB_DIR = "db"  # "banco" em JSON: data/db/<tabela>.json


def build_catalog(config: AppConfig) -> SkillsCatalog:
    return SkillsCatalog(JsonStore(config.data_dir / DB_DIR), to_skill_settings(config.skills))


def build_reprocess(config: AppConfig, model: str | None = None):
    """Para `skills --reprocess`: o catálogo, as vagas já vistas que ainda estão no cache, as que
    sumiram do cache, as regras do filtro e o matcher."""
    store = JsonStore(config.data_dir)
    seen = store.items(SEEN_NAMESPACE)
    cached = cached_postings(store)
    postings = [cached[k] for k in seen if k in cached]
    missing = [k for k in seen if k not in cached]
    rules = to_rules(config.filter, config.levels)
    return build_catalog(config), postings, missing, rules, _build_matcher(config.match, store, model)


def build_failure_alert(config: AppConfig | None, config_path: Path) -> AlertFailure | None:
    """Alerta de erro grave. Se a config nem carregou, usa o que der para montar só com
    variáveis de ambiente (ex.: TELEGRAM_BOT_TOKEN) e guarda o estado em <pasta da config>/data."""
    if config is not None:
        specs = [(n.type, n.options) for n in config.notifiers]
        data_dir = config.data_dir
    else:
        specs = [(type_, {}) for type_ in NOTIFIER_TYPES]
        data_dir = Path(config_path).resolve().parent / "data"

    notifiers: list[Notifier] = []
    for type_, options in specs:
        factory = NOTIFIER_TYPES.get(type_)
        if factory is None:
            continue
        try:
            notifier = factory(options)
        except ValueError:  # faltam credenciais: não dá para usar este
            continue
        if sends_alerts(notifier):
            notifiers.append(notifier)
    return AlertFailure(notifiers, JsonStore(data_dir)) if notifiers else None


def build_tailor(
    config: AppConfig, *, model: str | None = None, pdf: bool = True, notion: bool = False
) -> TailorResume:
    """Para `busca-vagas cv`: currículo base, IA (da seção `match`), renderizador e checagem."""
    cv = config.cv
    if cv is None:
        raise ConfigError("`cv` exige a seção 'cv' na configuração (veja config.example.json)")
    if config.match is None:
        raise ConfigError("`cv` usa o backend de IA da seção 'match', que não está na configuração")
    for path in [*cv.base.values(), cv.contact, *([cv.template] if cv.template else [])]:
        if not path.exists():
            raise ConfigError(f"arquivo do currículo não encontrado: {path}")
    try:
        renderer = HtmlPdfRenderer.from_files(cv.contact, cv.template, pdf=pdf)
    except ValueError as e:
        raise ConfigError(str(e)) from e
    rules = to_rules(config.filter, config.levels)
    return TailorResume(
        llm=_build_llm(config.match, model),
        renderer=renderer,
        prompt_template=_prompt(cv.prompt, "tailor.md"),
        bases={lang: path.read_text(encoding="utf-8") for lang, path in cv.base.items()},
        output_dir=cv.output_dir,
        vocabulary=[*rules.required, *rules.keywords],
        masks=cv.mask,
        publisher=_notion_publisher(config) if notion else None,
    )


def _notion_options(config: AppConfig) -> dict | None:
    return next((n.options for n in config.notifiers if n.type == "notion"), None)


def skills_min_postings(config: AppConfig) -> int:
    return int((_notion_options(config) or {}).get("skills_min_postings", 2))


def build_skills_board(config: AppConfig) -> NotionSkillsBoard:
    options = _notion_options(config)
    if options is None:
        raise ConfigError("--notion exige um notificador 'notion' em 'notifiers' na configuração")
    try:
        return NotionSkillsBoard.from_options(options)
    except ValueError as e:
        raise ConfigError(str(e)) from e


def build_skill_classifier(config: AppConfig, model: str | None = None) -> SkillClassifier | None:
    """A IA da seção `match`; sem ela, categoria e área ficam para a pessoa preencher."""
    if config.match is None:
        return None
    return SkillClassifier(_build_llm(config.match, model), _prompt(None, "classify_skills.md"))


def _notion_publisher(config: AppConfig) -> NotionResumePublisher:
    options = _notion_options(config)
    if options is None:
        raise ConfigError("--notion exige um notificador 'notion' em 'notifiers' na configuração")
    try:
        return NotionResumePublisher(NotionClient.from_options(options))
    except ValueError as e:
        raise ConfigError(str(e)) from e


def find_posting(config: AppConfig, ref: str):
    """Vaga do cache das fontes ou, se não estiver lá com a descrição, da linha dela no Notion."""
    cached = _cached_posting(config, ref)
    options = _notion_options(config)
    if options is None or (cached and cached.description):
        return cached
    try:
        row = find_row_posting(NotionClient.from_options(options), cached.key if cached else ref)
    except NotionError as e:
        if cached:
            return cached
        raise ConfigError(f"a vaga não está no cache, e a busca no Notion falhou: {e}") from e
    return row if row and (row.description or not cached) else cached


def _cached_posting(config: AppConfig, ref: str):
    """Vaga do cache das fontes por chave (fonte:empresa:id), URL ou id. None se não achar;
    ValueError se o trecho for ambíguo."""
    postings = cached_postings(JsonStore(config.data_dir))
    if ref in postings:
        return postings[ref]
    exact = [p for p in postings.values() if ref in (p.url, p.apply_url, p.id)]
    if exact:
        return exact[0]
    partial = [p for p in postings.values() if ref in p.key]
    if len(partial) > 1:
        raise ValueError(f"'{ref}' corresponde a {len(partial)} vagas; use a chave completa")
    return partial[0] if partial else None
