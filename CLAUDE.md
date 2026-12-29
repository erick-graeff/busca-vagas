# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

O projeto é todo em português: comentários, docstrings, mensagens da CLI, commits e README. Mantenha assim (identificadores em inglês).

## Comandos

```bash
uv sync                                                  # instala (Python >= 3.13)
uv run pytest                                            # todos os testes (rápidos, sem rede)
uv run pytest tests/domain/test_filtering.py             # um arquivo
uv run pytest tests/application/test_search_jobs.py -k quota   # por nome
uv run ruff check . && uv run ruff format .              # lint e formatação (linha de 110)
uv run busca-vagas schema > config.schema.json           # obrigatório depois de mexer em config/schema.py
```

Subcomandos da CLI: `run`, `discover`, `pipeline`, `skills`, `cv`, `schema` (detalhes no README).

Para experimentar sem efeitos externos, rode `run` **sem** `--notify`: ele não envia nada, não marca vagas como vistas e não toca no pipeline. `run --notify`, `skills --notion` e `cv --notion` gravam no Telegram/Notion reais do `config.json`; `skills --notion --dry-run` só simula. `--match`, `cv`, `skills --reprocess` e `skills --notion` (sem `--dry-run`) gastam a cota gratuita da IA.

## Arquitetura

Hexagonal, com dependências só para dentro: `adapters → application → domain`. `tests/test_architecture.py` falha se `domain/` ou `application/` importarem adapters, config, bootstrap, `requests`, `pydantic` ou `subprocess`.

- `bootstrap.py` é o único módulo que conhece os adapters concretos: monta tudo e injeta nos casos de uso. A CLI (`adapters/inbound/cli.py`) importa dele dentro de cada comando.
- `config/schema.py` (pydantic) valida o JSON; `config/loader.py` resolve caminhos relativos à pasta da config e converte para os tipos do domínio (`FilterRules`, `SearchProfile`). O núcleo nunca vê os modelos pydantic.
- Fontes, IAs e notificadores são escolhidos pelo `type`/`backend` da config em registros (`SOURCE_TYPES`, `LLM_BACKENDS`, `NOTIFIER_TYPES`) nos `__init__.py` dos pacotes. Cada classe tem `from_options(dict)`, que levanta `ValueError` para opção inválida (o bootstrap converte em `ConfigError`).
- Cache e filtro de fontes são decorators de `JobSource` (`CachedSource`, `FilteredSource`); a fonte só busca e normaliza para `Posting`.

### Fluxo do `run` (`application/use_cases/search_jobs.py`)

fetch paralelo → dedupe por `Posting.key` → perfil → regras → novas → match IA → notificação → vistas e mapa de habilidades → report.

Há dois caminhos: sem `notify` é só consulta; com `notify` (o cron) cada vaga nova passa por `data/pipeline.json` (`avaliar → notificar`, em `pipeline.py`) e cada etapa grava na hora, para uma execução interrompida continuar depois. Ao mexer aqui, preserve:

- A vaga só vira vista (`seen`) e sai do pipeline quando **todos** os notificadores a receberam; `delivered` guarda quem já recebeu, para não repetir.
- Falhas não fatais viram `Issue` no relatório (saída 2), não exceções. `Issue.subject` precisa ser estável entre execuções: é por ele que o alerta sai uma vez só e que se detecta o "voltou a funcionar".
- Cota da IA esgotada (`LLMError.retry_after`) pausa a avaliação até o horário informado e não conta como falha da vaga.
- A fonte `notion` (`TriageSpec`) lê linhas "Aguardando triagem": elas ignoram as vistas e o cache, e toda linha lida precisa de resposta. As aprovadas são respondidas pelo notificador e as reprovadas por `reject`, com o motivo de `filtering.rejection`.
- A IA só classifica a área da vaga (`MatchResult.area`); quem descarta é `domain/areas.py`, pela lista `match.areas`. Área vazia ou desconhecida não descarta. O mesmo vale para `MatchResult.must_live_in` (onde a vaga exige morar ou poder trabalhar): quem descarta é `residence_rejection`, em `domain/hiring.py`, comparando com `match.home`.
- Cada porta tem sua exceção (`SourceError`, `LLMError`, `NotifierError`, `PublishError`, `SkillsBoardError`); os adapters traduzem os erros de rede para ela, sem expor tokens nas mensagens.

### Dados

`KeyValueStore`/`JsonStore` guarda um arquivo JSON por namespace em `data/` (`sources`, `match`, `seen`, `pipeline`, `companies`, `alerts`, `ai`...). O "banco" do mapa de habilidades é outro store, em `data/db/` (`postings`, `skills`).

- `Posting.key` (`fonte:empresa:id`) é a identidade da vaga em todo lugar, inclusive na coluna "ID da vaga" do Notion. Mudar sua formação faz vagas antigas voltarem como novas.
- A chave do cache de match é o hash de modelo + prompt completo: alterar `prompts/match.md` ou o currículo invalida as avaliações salvas.
- Em `skills`, `known`, `known_source` e `notes` são da pessoa e sobrevivem ao recálculo; `category` e `area` também, e a IA só preenche o que está vazio no Notion. No Notion, o notificador nunca altera linhas existentes, a não ser as com Status "Aguardando triagem".

### Currículo (`cv`)

A IA reescreve o currículo base (Markdown com convenção fixa: `##` seção, `### Cargo | Empresa | Período`) e `check_tailored` (`domain/resume.py`) confere o resultado contra o base: entradas, seções, números e palavras do filtro. Essa conferência não pega exageros em texto livre (ex.: anos de experiência com uma tecnologia), então o resultado ainda precisa de leitura. Os dados de contato e os termos de `cv.mask` nunca vão para a IA.

## Testes

- `tests/conftest.py` bloqueia `requests` e remove as credenciais do Telegram do ambiente em todos os testes. Testes de `application/` usam os fakes de `tests/application/fakes.py`; `make_posting` (conftest) cria vagas.
- `tests/fixtures/baseline_ciandt.json` caracteriza o filtro com 107 vagas reais: uma diferença ali é mudança de comportamento do filtro, não algo a regenerar sem pensar.
- Um teste compara `config.schema.json` com o schema gerado.

## Cuidados

- `config.json`, `data/`, `curriculo/` e `PROXIMOS_PASSOS.md` são pessoais e ficam fora do git, e o repositório é público: não copie nada deles para código, testes, fixtures ou exemplos.
- O cron do usuário pode estar rodando o código deste diretório (`run --refresh --new-only --match --notify`, a cada 30 min): uma alteração pela metade na árvore de trabalho já vale para a próxima execução. `data/cron.log` mostra o resultado de cada uma.
- `PROXIMOS_PASSOS.md`, quando existe, traz o estado atual e as próximas tarefas.
