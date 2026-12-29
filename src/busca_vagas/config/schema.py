"""Formato do arquivo de configuração (JSON), validado com pydantic.

Este schema é o contrato entre quem escreve a config (pessoa, agente de IA ou, no
futuro, o comando `setup`) e quem a usa (`run`). As descrições dos campos viram o
`config.schema.json` (`busca-vagas schema`), que editores e agentes usam para validar
e documentar a config.
"""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from busca_vagas.domain.areas import JobArea
from busca_vagas.domain.models import Level

SCHEMA_FILE = "config.schema.json"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Open(BaseModel):
    """Aceita campos extras: opções específicas de cada adapter."""

    model_config = ConfigDict(extra="allow")

    @property
    def options(self) -> dict:
        return {**self.model_dump(), **(self.model_extra or {})}


class KeywordConfig(_Strict):
    """Palavra-chave: um nome e os termos que a representam."""

    name: str = Field(description="Nome exibido no resultado, ex.: 'Python'.")
    terms: list[str] = Field(
        min_length=1,
        description="Termos que contam como menção. Palavras/expressões inteiras, sem diferenciar "
        "maiúsculas: 'sql' não casa em 'NoSQL', 'java' não casa em 'JavaScript'.",
    )
    weight: int = Field(1, description="Pontos quando algum termo aparece na vaga.")


class MentionBonusConfig(_Strict):
    """Pontos extras por menção adicional de uma palavra obrigatória."""

    points: int = Field(3, description="Pontos por menção extra.")
    cap: int = Field(5, description="Máximo de menções extras que pontuam.")


class FilterConfig(_Strict):
    """Filtro determinístico (sem IA): decide quais vagas passam e a pontuação de cada uma."""

    required: list[KeywordConfig] = Field(
        min_length=1, description="Palavras obrigatórias: a vaga precisa citar ao menos uma."
    )
    keywords: list[KeywordConfig] = Field([], description="Palavras que só somam pontos (ranking).")
    title_include: list[str] = Field(
        [], description="O título precisa citar ao menos um destes. Vazio = aceita qualquer título."
    )
    title_exclude: list[str] = Field([], description="Títulos com qualquer um destes são descartados.")
    stack_exclude: list[str] = Field(
        [],
        description="Stacks indesejadas, procuradas só no título. Ignorado se o título citar uma "
        "palavra obrigatória (ex.: 'Python/Golang' continua valendo).",
    )
    title_bonus: int = Field(2, description="Multiplicador do peso quando o termo aparece no título.")
    mention_bonus: MentionBonusConfig = MentionBonusConfig()


class LevelsConfig(_Strict):
    """Termos que indicam cada nível de senioridade no título. Os padrões cobrem pt/en."""

    junior: list[str] = [
        "junior",
        "júnior",
        "jr",
        "entry",
        "intern",
        "estagiário",
        "estagiária",
        "estagiario",
        "estagiaria",
        "estágio",
        "estagio",
    ]
    pleno: list[str] = [
        "pleno",
        "pl",
        "mid",
        "mid-level",
        "middle",
        "intermediário",
        "intermediario",
        "intermediate",
    ]
    senior: list[str] = ["senior", "sênior", "sr", "snr"]
    master: list[str] = ["master", "lead", "specialist", "principal", "staff"]


class ProfileConfig(_Strict):
    """Perfil de busca, reutilizável entre fontes (ex.: só sênior numa empresa, pleno em outra)."""

    levels: list[Level] = Field([Level.SENIOR], description="Níveis aceitos.")
    countries: list[str] = Field([], description="Códigos de país aceitos, ex.: ['BR']. Vazio = qualquer.")
    remote_only: bool = Field(False, description="Descarta vagas híbridas ou presenciais.")
    accept_unspecified_level: bool = Field(
        True, description="Aceita vagas cujo título não indica senioridade."
    )
    max_age_days: int | None = Field(
        None,
        ge=1,
        description="Descarta vagas publicadas há mais de N dias. Vagas sem data não são descartadas. "
        "null = sem limite.",
    )
    english_needs_latam_or_remote: bool = Field(
        True,
        description="Vagas em inglês só passam se contratarem no Brasil/LATAM ou se forem remotas "
        "sem dizer que só aceitam outra região (ex.: 'Remote - US' não passa). Em qualquer idioma, não "
        "passam as que só citam outros países da América Latina (ex.: 'Bogotá, Colombia').",
    )


class SourceConfig(_Open):
    """Fonte de vagas. Os demais campos dependem do `type`.

    lever: `company` (slug de jobs.lever.co/<company>), `timeout` (s, padrão 30).
    gupy: `terms` (lista de buscas no título das vagas do portal.gupy.io, ex.: ["python",
    "backend"]), `workplace_types` (opcional: "remote", "hybrid", "on-site"), `state` (opcional,
    ex.: "Santa Catarina"), `max_pages` (páginas de 100 vagas por termo, padrão 3, máx. 20),
    `since_days` (opcional: ignora vagas mais antigas e para de paginar ao chegar nelas),
    `timeout` (s, padrão 30).
    greenhouse: `company` (slug de job-boards.greenhouse.io/<company>), `timeout`.
    ashby: `company` (slug de jobs.ashbyhq.com/<company>), `timeout`.
    smartrecruiters: `company` (de jobs.smartrecruiters.com/<company>), `country` (opcional, ex.:
    "br"), `query` (opcional, busca da própria API), `max_pages` (páginas de 100, padrão 5),
    `max_details` (descrições buscadas por execução, uma requisição cada, padrão 50), `timeout`.
    inhire: `company` (subdomínio de <company>.inhire.app), `max_details` (padrão 50), `timeout`.
    notion: as linhas com Status "Aguardando triagem" da base do notificador `notion`, que precisa
    estar em `notifiers`. A descrição é o corpo da página. Sem opções próprias.
    """

    type: str = Field(
        description="Tipo da fonte. Disponíveis: 'lever', 'gupy', 'greenhouse', 'ashby', "
        "'smartrecruiters', 'inhire', 'notion'."
    )
    profile: str = Field(description="Nome de um perfil definido em `profiles`.")


class MatchConfig(_Open):
    """Avaliação de aderência vaga x currículo com IA (usada com --match). Os demais campos
    dependem do `backend`.

    opencode: `model` (padrão 'opencode/deepseek-v4.1-flash-free'; `opencode models` lista os
    disponíveis), `timeout` (s, padrão 180), `binary` (padrão 'opencode').
    """

    backend: str = Field("opencode", description="Backend de IA. Disponíveis: 'opencode'.")
    resume: Path = Field(
        description="Currículo em texto/markdown SEM dados pessoais (nome, contato, links): "
        "ele é enviado para a IA."
    )
    prompt: Path | None = Field(None, description="Prompt próprio. Vazio = prompt padrão do pacote.")
    home: list[Annotated[str, Field(min_length=1)]] = Field(
        [],
        description="Onde você mora, com os nomes que valem (ex.: ['Florianópolis', 'Santa Catarina']). "
        "Descarta as vagas que, segundo a IA, exigem morar em outro lugar. Vazio = só "
        "descarta as de fora do Brasil.",
    )
    areas: list[JobArea] = Field(
        [],
        description="Áreas de trabalho aceitas, ex.: ['software', 'ia']. A IA informa a área de cada vaga, "
        "e as de outra área são descartadas com o motivo. Vazio = todas. Um prompt próprio precisa "
        "pedir o campo 'area'.",
    )


class CvConfig(_Strict):
    """Currículo adaptado por vaga (`busca-vagas cv`). Usa o backend de IA da seção `match`."""

    base: dict[str, Path] = Field(
        min_length=1,
        description="Currículo base em Markdown, por idioma, ex.: {'pt': 'curriculo/base.pt.md', "
        "'en': 'curriculo/base.en.md'}. Formato: '# Título', '## Seção', '### Cargo | Empresa | "
        "Período', '- item'. SEM dados de contato: ele é enviado para a IA.",
    )
    contact: Path = Field(
        description="JSON com o cabeçalho, que nunca vai para a IA: {'name', 'email', 'phone', "
        "'location', 'links': [{'label', 'url'}]}."
    )
    mask: dict[str, str] = Field(
        {},
        description="Termos trocados por marcadores antes de ir para a IA e restaurados depois, "
        "ex.: {'Nome do Empregador': 'EMPRESA_A'}.",
    )
    output_dir: Path = Field(Path("data/cv"), description="Onde gravar .md, .html e .pdf.")
    template: Path | None = Field(
        None, description="Template HTML próprio ({{lang}}, {{title}}, {{header}}, {{body}}). Vazio = padrão."
    )
    prompt: Path | None = Field(None, description="Prompt próprio. Vazio = prompt padrão do pacote.")


class OutputConfig(_Strict):
    """Saídas sempre acionadas."""

    console: bool = Field(True, description="Lista as vagas no terminal.")
    json_file: Path | None = Field(
        Path("vagas_filtradas.json"), description="Relatório completo da última execução. null = desliga."
    )


class NotifierConfig(_Open):
    """Notificador extra, acionado com --notify. Os demais campos dependem do `type`.

    telegram: `token` e `chat_id` (ou $TELEGRAM_BOT_TOKEN e $TELEGRAM_CHAT_ID, preferível),
    `only_new` (padrão true), `max_results` (padrão 20), `include_errors` (padrão true).

    notion: `token` (ou $NOTION_TOKEN) e `jobs_database_id` (id ou link da base das vagas) ou
    `jobs_data_source_id`; `skills_database_id` (tabela de habilidades, para `skills --notion`);
    `sync_skills` (padrão false: sincroniza as habilidades também no `run`, quando há vaga nova);
    `skills_min_postings` (padrão 2: só cria habilidades pedidas em ao menos N vagas);
    `only_new` (padrão false: sincroniza todas as selecionadas que ainda não estão na base).
    Também é o destino do `cv --notion`.
    """

    type: str = Field(description="Tipo do notificador. Disponíveis: 'telegram', 'notion'.")
    enabled: bool = Field(True, description="false desliga o notificador sem apagar as opções dele.")


class SkillsConfig(_Strict):
    """Mapa de habilidades (`busca-vagas skills`), montado com as vagas notificadas e avaliadas
    pela IA. A prioridade usa `priority_score` (0-100): cada vaga soma 2 se a habilidade é
    obrigatória e 1 se é desejável, sobre o máximo possível (2 x número de vagas)."""

    high: int = Field(40, ge=0, le=100, description="priority_score mínimo para prioridade 'alta'.")
    medium: int = Field(20, ge=0, le=100, description="priority_score mínimo para prioridade 'média'.")
    aliases: dict[str, str] = Field(
        {},
        description="Junta variações de nome numa só habilidade, ex.: {'Amazon Web Services': 'AWS', "
        "'Postgres': 'PostgreSQL'}. Maiúsculas e acentos já são ignorados.",
    )


class DiscoverConfig(_Strict):
    """Descoberta de empresas (`busca-vagas discover`). As empresas encontradas viram fontes do
    `run`, com o perfil indicado aqui, sem precisar aparecer em `sources`."""

    profile: str = Field(description="Perfil usado para escolher as empresas e filtrar as vagas delas.")
    platforms: list[Literal["greenhouse", "lever", "ashby"]] = Field(
        ["greenhouse", "lever", "ashby"], min_length=1, description="Plataformas varridas."
    )
    companies: dict[
        Literal["greenhouse", "lever", "ashby", "inhire"],
        list[Annotated[str, Field(pattern=r"^[A-Za-z0-9][\w.-]*$")]],
    ] = Field(
        {},
        description="Empresas a acompanhar mesmo sem a varredura, por plataforma, ex.: {'inhire': "
        "['dock']}. É o caminho para a InHire, que não tem lista pública de empresas.",
    )
    delay: float = Field(
        0.15, ge=0.1, description="Intervalo mínimo (s) entre o início de duas consultas à mesma plataforma."
    )
    workers: int = Field(4, ge=1, le=8, description="Consultas simultâneas a cada plataforma.")
    timeout: float = Field(20, gt=0, description="Tempo máximo (s) de cada consulta.")
    min_interval_days: float = Field(
        7, ge=0, description="Não varre de novo se a última varredura completa tem menos de N dias."
    )
    refresh_hours: float = Field(
        6, ge=0, description="No `run --refresh`, consulta cada empresa encontrada no máximo a cada N horas."
    )


class AppConfig(_Strict):
    """Configuração do busca-vagas. Caminhos relativos são resolvidos a partir da pasta do arquivo."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_ref: str | None = Field(
        None, alias="$schema", description="Caminho do JSON Schema (para editores e agentes)."
    )
    data_dir: Path = Field(Path("data"), description="Onde ficam caches e o registro de vagas vistas.")
    filter: FilterConfig
    levels: LevelsConfig = LevelsConfig()
    profiles: dict[str, ProfileConfig] = Field(min_length=1, description="Perfis de busca, por nome.")
    sources: list[SourceConfig] = Field(min_length=1, description="Fontes de vagas.")
    workers: int = Field(
        4,
        ge=1,
        le=8,
        description="No `run`, consultas simultâneas a cada plataforma (as plataformas sempre andam juntas).",
    )
    max_minutes: float = Field(
        25,
        gt=0,
        description="No `run`, depois de N minutos não começa a avaliar outra vaga: as que faltam ficam em "
        "data/pipeline.json para a próxima execução. Use menos que o intervalo do cron.",
    )
    match: MatchConfig | None = None
    cv: CvConfig | None = None
    output: OutputConfig = OutputConfig()
    notifiers: list[NotifierConfig] = Field([], description="Notificadores acionados com --notify.")
    skills: SkillsConfig = SkillsConfig()
    discover: DiscoverConfig | None = None

    @model_validator(mode="after")
    def _profiles_exist(self) -> "AppConfig":
        for source in self.sources:
            if source.profile not in self.profiles:
                raise ValueError(
                    f"fonte '{source.type}' usa o perfil '{source.profile}', que não existe em profiles"
                )
        if self.discover and self.discover.profile not in self.profiles:
            raise ValueError(f"discover usa o perfil '{self.discover.profile}', que não existe em profiles")
        return self


def json_schema() -> dict:
    """JSON Schema da config (o conteúdo de config.schema.json)."""
    schema = AppConfig.model_json_schema(by_alias=True)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema, "title": "busca-vagas"}
