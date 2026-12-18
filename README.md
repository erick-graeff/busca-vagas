# busca-vagas

Busca vagas em fontes configuráveis, aplica um **filtro determinístico** por palavras-chave e,
opcionalmente, pede a uma IA (via [opencode](https://opencode.ai)) uma avaliação de aderência entre
cada vaga e o seu currículo. Pensado para rodar no cron e avisar só das vagas novas, inclusive pelo Telegram.

Fontes suportadas hoje:

- **Lever:** qualquer empresa em `jobs.lever.co/<empresa>`.
- **Gupy:** busca por termo no [portal.gupy.io](https://portal.gupy.io), em todas as empresas que
  usam a Gupy (muitas vagas brasileiras). Não é uma API oficial: a fonte usa o endpoint JSON
  público que a própria busca do portal consulta, com a descrição completa e paginação de 100
  vagas por página (`max_pages` por termo, padrão 3; `since_days` para de paginar ao chegar em
  vagas antigas). Vagas confidenciais, sem empresa, são descartadas. Se a Gupy mudar a API, a
  fonte falha com um aviso (e o Telegram avisa uma vez).
- **Greenhouse:** qualquer empresa em `job-boards.greenhouse.io/<empresa>` (ex.: `ebanx`). País e
  modalidade são deduzidos do texto do local, quando ele diz.
- **Ashby:** qualquer empresa em `jobs.ashbyhq.com/<empresa>` (ex.: `nubank`).
- **SmartRecruiters:** qualquer empresa em `jobs.smartrecruiters.com/<empresa>`. A descrição exige
  uma requisição por vaga: em empresas grandes, use `country` e `query` para a API filtrar antes.
- **LinkedIn, pelos alertas por e-mail:** lê no seu Gmail os alertas de vaga que o LinkedIn manda
  ([como configurar](#vagas-por-e-mail-linkedin)). Nada é consultado no LinkedIn.
- **InHire:** ATS brasileiro, qualquer empresa em `<empresa>.inhire.app` (ex.: `dock`). Também
  busca a descrição vaga a vaga (`max_details`).

As APIs de Greenhouse, Ashby, SmartRecruiters e InHire são públicas e sem autenticação; os
scanners foram escritos a partir dos do [career-ops](https://github.com/career-ops-hq/career-ops)
(MIT). Para achar o slug, abra a página de vagas da empresa e veja o endereço.

## Instalação

Requisitos: Python ≥ 3.13, [uv](https://docs.astral.sh/uv/) e, só para `--match`,
o [opencode](https://opencode.ai) no `PATH`.

```bash
uv sync
cp config.example.json config.json        # ajuste ao seu perfil
cp examples/curriculo.example.md curriculo.md   # só se for usar --match
mkdir -p curriculo                              # só se for usar `cv`:
cp examples/curriculo-base.example.md curriculo/base.pt.md
cp examples/contato.example.json curriculo/contato.json
```

## Uso

```bash
uv run busca-vagas run                    # usa o cache, filtra e lista
uv run busca-vagas run --refresh          # consulta as fontes de novo
uv run busca-vagas run --match            # avalia as vagas filtradas com IA
uv run busca-vagas run --new-only         # só vagas ainda não vistas
uv run busca-vagas run --match --model opencode/big-pickle
```

| Flag         | Descrição                                                                    |
| ------------ | ---------------------------------------------------------------------------- |
| `--config`   | Arquivo de config (padrão: `$BUSCA_VAGAS_CONFIG` ou `./config.json`).         |
| `--refresh`  | Ignora o cache e consulta as fontes. Sem cache, a fonte é consultada sempre. |
| `--new-only` | Mostra só vagas que ainda não apareceram em execuções anteriores.             |
| `--match`    | Avalia as vagas filtradas com IA (resultado em cache).                       |
| `--model`    | Sobrescreve o modelo de `match` (`opencode models` lista os disponíveis).    |
| `--notify`   | Aciona os notificadores de `notifiers` ([Telegram](#telegram), [Notion](#notion)). |

Códigos de saída: `0` ok · `1` erro de configuração · `2` executou com falhas parciais
(fonte fora do ar, erro da IA, notificação não entregue), com avisos no stderr · `3` erro
inesperado (bug), com o traceback no stderr.

### Cron

```cron
PATH=/caminho/do/opencode/bin:/usr/local/bin:/usr/bin:/bin
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=123456789
*/30 * * * *  /caminho/busca-vagas/.venv/bin/busca-vagas run --config /caminho/busca-vagas/config.json --refresh --new-only --match --notify >> /caminho/busca-vagas/data/cron.log 2>&1
```

Caminhos relativos da config são resolvidos a partir da pasta do arquivo, então o cron funciona
de qualquer diretório. Uma vaga só é marcada como vista em execuções com `--notify`, depois de
avaliada e notificada: rodar à mão sem `--notify` não "consome" vagas que o cron ainda vai mandar.

#### Pipeline das vagas novas

Com `--notify`, cada vaga nova é gravada em `data/pipeline.json` com a etapa em que está, e cada
passo lê as vagas da sua etapa e grava o resultado na hora:

```
descricao ─▶ avaliar ─▶ notificar ─▶ vistas (data/seen.json)
```

- **Muitas vagas de uma vez:** depois de `max_minutes` (padrão 25) a execução não começa outra
  avaliação, entrega o que está pronto e deixa o resto para a próxima. As de maior pontuação vão
  primeiro. Uma trava impede duas execuções ao mesmo tempo.
- **Cota da IA esgotada:** para na primeira recusa, avisa uma vez com o horário em que a cota volta e
  não chama a IA até lá. As vagas esperam na fila, mesmo que já tenham saído da fonte.
- **IA fora do ar:** depois de 3 falhas seguidas, para por aquela execução e tenta na próxima.
- **Vaga que só ela falha:** depois de 5 tentativas com a IA funcionando, segue sem nota.
- **Notion ou Telegram fora do ar:** cada um recebe depois só as vagas que ainda não recebeu.

`busca-vagas pipeline` mostra em que etapa está cada vaga.

O cron não lê o `.bashrc`: defina no crontab o `PATH` (para achar o `opencode`) e as variáveis
do Telegram.

#### Acompanhando falhas

Cada execução fica delimitada no log, com horário e resultado:

```
=== 2026-11-19 14:30:02 · busca-vagas run ===
...
=== fim · exit=0 · 3 selecionadas, 1 novas, 0 avisos · 32.8s ===
```

```bash
grep -nE "AVISO|erro|Traceback|exit=[123]" data/cron.log   # só os problemas
```

Com `--notify`, as falhas também chegam no Telegram, **uma vez cada**: o mesmo problema não é
avisado de novo a cada execução, e chega um "✅ voltou a funcionar" quando ele some. Isso vale
para falhas parciais (fonte, IA) e para erros graves (config inválida, bug). Se a própria
config estiver quebrada, o alerta só sai com o token e o chat_id em variáveis de ambiente.

### Telegram

As vagas chegam por um **bot** no seu chat privado com ele.

1. No Telegram, fale com o [@BotFather](https://t.me/BotFather), envie `/newbot` e guarde o
   **token** que ele devolve.
2. Abra o chat com o seu bot e mande qualquer mensagem (o bot só pode escrever para quem já
   falou com ele).
3. Descubra o **chat_id**: o número em `"chat":{"id":...}` na resposta de

   ```bash
   curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates"
   ```
4. Ative o notificador no `config.json` e passe as credenciais por variável de ambiente:

   ```json
   "notifiers": [{"type": "telegram"}]
   ```

   ```bash
   export TELEGRAM_BOT_TOKEN=123456:ABC...
   export TELEGRAM_CHAT_ID=123456789
   uv run busca-vagas run --refresh --new-only --match --notify
   ```

| Opção            | Padrão | Descrição                                                         |
| ---------------- | ------ | ----------------------------------------------------------------- |
| `only_new`       | `true` | Só vagas novas. Com `false`, envia todas as selecionadas.         |
| `max_results`    | `20`   | Máximo de vagas por execução; o resto fica no relatório local.    |
| `include_errors` | `true` | Avisa falhas (uma vez cada) e quando elas se resolvem.            |
| `token`/`chat_id`| env    | Alternativa às variáveis `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`. |

Sem vagas novas e sem avisos, nada é enviado. Para testar com vagas que você já viu, rode uma
vez com `"only_new": false`.

### Notion

Cada vaga selecionada vira uma linha numa base (database) do Notion, onde você acompanha as
candidaturas pelo `Status`. Linhas que já existem (mesmo `ID da vaga`) **não são alteradas**: o
status e o resto ficam com você. A exceção são as que você põe em
["Aguardando triagem"](#vagas-que-você-coloca-no-notion).

1. Em [notion.so/my-integrations](https://www.notion.so/my-integrations), crie uma integração
   interna e copie o token (`ntn_...`).
2. Na base, em "⋯ → Conexões", adicione a integração. Se a base for uma visualização vinculada
   de outra, conecte a original ou a página que contém as duas.
3. Na config, ao lado do Telegram:
   ```json
   {
     "type": "notion",
     "token": "ntn_...",
     "jobs_database_id": "<id ou link da base das vagas>",
     "skills_database_id": "<id ou link da tabela de habilidades>"
   }
   ```
   `skills_database_id` é opcional: a tabela do [mapa de habilidades](#habilidades-no-notion).

| Coluna               | Tipo     | Valor                                                     |
| -------------------- | -------- | --------------------------------------------------------- |
| `Empresa`            | título   | empresa                                                   |
| `Vaga`, `Local`      | texto    | título e local da vaga                                    |
| `Link`               | URL      | link da vaga                                              |
| `Fonte`              | seleção  | Gupy, Lever, Greenhouse... (opções novas são criadas)     |
| `Modalidade`         | seleção  | Remoto, Híbrido, Presencial                               |
| `Nota IA`            | número   | nota do `--match`                                         |
| `Motivo da nota`     | texto    | avaliação da IA, inteira                                  |
| `Publicada em`       | data     | publicação da vaga                                        |
| `Tipo de candidatura`| seleção  | Gupy ou Site externo                                      |
| `ID da vaga`         | texto    | chave da vaga (`fonte:empresa:id`), evita duplicar        |
| `Status`             | status   | `Nova` ao criar                                           |
| `CV adaptado`        | arquivos | preenchido só pelo `cv --notion`                          |

Colunas que não existirem na base são ignoradas. Por padrão o Notion recebe **todas** as vagas
selecionadas que ainda não estão lá, não só as novas (`"only_new": true` muda isso): se ele
ficar fora do ar, as vagas entram na execução seguinte, sem que o Telegram as reenvie. Por isso,
para descartar uma vaga, mude o `Status` em vez de apagar a linha.

#### Vagas que você coloca no Notion

A fonte `notion` faz o caminho inverso: lê da base as linhas com `Status` "Aguardando triagem" e
responde nelas mesmas. Serve para vagas de qualquer origem, preenchidas por você ou por um chat com
acesso ao Notion.

1. Crie a opção `Aguardando triagem` na coluna `Status`.
2. Adicione a fonte na config (ela usa a base e o token do notificador `notion`):
   ```json
   "sources": [{"type": "notion", "profile": "pleno_ou_senior"}]
   ```
3. Preencha `Empresa`, `Vaga`, `Link` e, no **corpo da página**, a descrição completa. `Modalidade`,
   `Local`, `Fonte` e `ID da vaga` ajudam; sem o ID, ele é criado a partir do link.

No próximo `run --notify`, a linha vira `Nova`, com a nota da IA, ou `Descartada`, com o motivo do
filtro em `Motivo da nota`. Uma linha incompleta continua esperando e gera um aviso. Para avaliar de
novo uma vaga que já está na base (ex.: chegou sem descrição), cole o texto no corpo da página e volte
o status para `Aguardando triagem`. O `cv` também lê a descrição do corpo da página.

### Mapa de habilidades

Cada vaga notificada (com `--match --notify`) é gravada num "banco" em JSON, com as
habilidades que a IA extraiu da descrição. A cada vaga nova, a tabela de habilidades é
recalculada. Ela serve para montar um plano de estudos e, no futuro, uma UI:

| Arquivo                | Uma linha por      | Conteúdo                                                              |
| ---------------------- | ------------------ | --------------------------------------------------------------------- |
| `data/db/postings.json`| vaga notificada    | dados da vaga, nota do filtro, avaliação da IA e habilidades pedidas  |
| `data/db/skills.json`  | habilidade         | vagas que a pedem, `priority`, `priority_score`, `known`, `known_source` |

- **`priority`** (`alta`, `média`, `baixa`) mede a demanda: cada vaga soma 2 se a habilidade é
  obrigatória e 1 se é desejável, sobre o máximo possível (`priority_score`, de 0 a 100). Os
  limiares ficam em `skills.high` e `skills.medium` na config (padrão 40 e 20).
- **`known`** diz se você já domina a habilidade. Começa com a avaliação da IA (pela maioria das
  vagas, comparando com o currículo; `known_source: "ia"`) e passa a valer o que você marcar
  (`known_source: "voce"`), que nunca é sobrescrito. O campo `notes` também é preservado.

```bash
uv run busca-vagas skills                      # da maior prioridade para a menor
uv run busca-vagas skills --dont-know Kafka    # marca à mão (--know, --reset volta para a IA)
uv run busca-vagas skills --json               # a tabela inteira, para outra ferramenta ou IA
uv run busca-vagas skills --reprocess          # reavalia com IA as vagas já vistas (ex.: prompt novo)
```

Na listagem, `←` marca o que estudar primeiro: prioridade alta ou média que você não domina.
Se a IA usar nomes diferentes para a mesma coisa, junte-os em `skills.aliases`, ex.:
`{"Amazon Web Services": "AWS"}` (maiúsculas e acentos já são ignorados).

#### Habilidades no Notion

```bash
uv run busca-vagas skills --notion --dry-run   # mostra o que mudaria, sem gravar
uv run busca-vagas skills --notion             # sincroniza
```

| Coluna                          | Sentido            | Valor                                              |
| ------------------------------- | ------------------ | -------------------------------------------------- |
| `Requirement` (título)          | vai para o Notion  | nome da habilidade                                 |
| `Priority` (seleção)            | vai para o Notion  | High, Medium ou Low                                |
| `Count` (número)                | vai para o Notion  | quantas vagas a pedem                              |
| `Vagas` (relação)               | vai para o Notion  | linhas da base de vagas (só acrescenta)            |
| `Category` (seleção)            | os dois            | o que é: linguagem, framework, banco...            |
| `Área` (seleção)                | os dois            | assunto: IA/LLM, Backend, Dados, Segurança...      |
| `Prioridade da área` (seleção)  | vai para o Notion  | High, Medium ou Low, somando a área toda           |
| `My Proficiency` (seleção)      | volta do Notion    | Expert/Proficient = domina; as outras = não domina |

`My Proficiency` preenchido no Notion vale mais que a avaliação da IA e que `--know`. As outras
colunas (`Notes`...) são suas e nunca são gravadas, e nenhuma linha é apagada. Só são criadas as
habilidades pedidas em ao menos `skills_min_postings` vagas (padrão 2). Com `"sync_skills": true` no
item `notion`, o `run --notify` também sincroniza quando há vaga nova. Uma coluna que não existir na
tabela é ignorada.

`Category` e `Área` são preenchidas pela IA da seção `match` só onde estão vazias: o que você escolher
no Notion fica. Um assunto espalhado em muitos nomes (RAG, LangChain, agentes...) aparece com a demanda
real em `Prioridade da área`, que conta cada vaga uma vez. `Outros` não tem prioridade de área.

### Descoberta de empresas

Greenhouse, Lever e Ashby não têm uma busca geral: cada empresa tem a sua página. O `discover`
percorre as listas públicas de empresas do
[job-board-aggregator](https://github.com/Feashliaa/job-board-aggregator) (MIT) e guarda as que
têm vaga com o título e o perfil que você procura, no Brasil/LATAM ou remota. O `run` passa a
consultar essas empresas sozinho, sem precisar listá-las em `sources`.

```json
"discover": {"profile": "pleno_ou_senior"}
```

```bash
uv run busca-vagas discover --limit 20   # teste: 20 empresas por plataforma
uv run busca-vagas discover              # varredura completa
uv run busca-vagas discover --list       # empresas encontradas
```

São cerca de 16 mil empresas, uma consulta cada. As plataformas são varridas ao mesmo tempo, cada
uma com até `workers` consultas simultâneas (padrão 4) e no máximo uma nova a cada `delay`
segundos (padrão 0.15); se uma pedir para diminuir o ritmo, todas as consultas a ela esperam. O progresso fica em
`data/discover.json`: se o computador desligar, a próxima execução continua de onde parou. O
comando sai na hora se a última varredura completa tem menos de `min_interval_days` (padrão 1)
ou se outra está em andamento, então o cron pode tentar várias vezes no dia:

```cron
*/30 * * * 6 cd /caminho/busca-vagas && .venv/bin/busca-vagas discover >> data/discover.log 2>&1
```

No `run --refresh`, cada empresa encontrada é consultada no máximo a cada `refresh_hours`
(padrão 6). Falhas isoladas delas não geram aviso; só quando mais da metade falha.

Empresas fora das listas públicas entram em `companies`, sem varredura e com o mesmo ritmo. É o caso de
todas as da InHire (o nome é o começo do endereço, `<empresa>.inhire.app`), em que só as vagas com
título e perfil que interessam têm a descrição consultada:

```json
"discover": {"profile": "pleno_ou_senior", "companies": {"inhire": ["dock", "contabilizei"]}}
```

### Vagas por e-mail (LinkedIn)

A fonte `linkedin_email` lê os alertas de vaga que chegam no seu Gmail, com acesso **só de
leitura**. A API do Gmail é gratuita e não pede cartão nem conta de faturamento.

1. No [Google Cloud](https://console.cloud.google.com/projectcreate), crie um projeto.
2. Ative a [API do Gmail](https://console.cloud.google.com/apis/library/gmail.googleapis.com) nele.
3. Em [Google Auth Platform](https://console.cloud.google.com/auth/overview), configure o app no
   **modo pessoal** (só para a sua conta, sem verificação). Se só aparecer "Externo", use-o e
   publique o app ("Em produção", não exige Google Workspace). Em "Teste", inclua o seu e-mail em
   "Usuários de teste"; a autorização [vence a cada 7 dias](#renovar-o-acesso-ao-gmail).
4. Em [Clientes](https://console.cloud.google.com/auth/clients), crie um do tipo **App para
   computador**, baixe o JSON e salve como `data/gmail/credentials.json`.
5. Autorize e confira o que é lido dos e-mails:

```bash
uv run busca-vagas gmail --login   # abre o navegador; depois lista as vagas dos alertas
uv run busca-vagas gmail --days 7  # só lista, sem filtrar
uv run busca-vagas gmail --status  # o acesso vale? até quando?
```

6. Adicione o perfil e a fonte na config:

```json
"profiles": {"alertas": {"levels": ["pleno", "senior"], "remote_only": true, "allow_missing_description": true}},
"sources": [{"type": "linkedin_email", "since_days": 3, "profile": "alertas"}]
```

O alerta só traz título, empresa, local e link. A descrição é procurada na página da própria
empresa: vaga com o mesmo título na Gupy ou, se a empresa estiver nas listas públicas, no
Greenhouse, Lever ou Ashby. Quando acha, a vaga segue o caminho normal (palavra obrigatória, nota da
IA, mapa de habilidades) com o link da empresa. Quando não acha, é julgada só pelo título, por causa
do `allow_missing_description`, e chega sem nota. Para o currículo, copie a descrição para um
arquivo: `busca-vagas cv linkedin:Empresa:123 --file vaga.txt`.

A página da vaga no LinkedIn não é lida: o `robots.txt` e os termos de uso dele proíbem acesso
automatizado.

**Quando o LinkedIn muda o e-mail:** todo link de vaga precisa render título, empresa e local. Se
algum não render, as outras vagas seguem, chega um aviso (uma vez) e uma amostra sem dados pessoais
fica em `data/gmail/falhas/`. Para corrigir:

1. `busca-vagas gmail --check` lista as amostras que falham e diz o que pedir ao agente de código.
2. Ajuste `read_email` com a amostra como fixture e rode o `--check` de novo: as já lidas são apagadas.
3. Os e-mails dos últimos `since_days` dias são relidos sozinhos no próximo `run`.

`busca-vagas gmail --save-samples` salva e-mails bons, também sem dados pessoais, para os testes.

#### Renovar o acesso ao Gmail

Com o app em "Teste", a autorização vence 7 dias depois de cada login. O `run` avisa 2 dias antes
("prazo do acesso ao Gmail") e de novo se vencer ("acesso ao Gmail"); as outras fontes seguem. Para
renovar, rode `busca-vagas gmail --login` ou, no Claude Code, peça `/renovar-gmail`. Os e-mails dos
últimos `since_days` dias são relidos no próximo `run`, então nada se perde se você renovar nesse prazo.

A autorização também para de valer se você trocar a senha do Google, revogar o acesso em
[myaccount.google.com/permissions](https://myaccount.google.com/permissions) ou passar 6 meses sem usar.

### Currículo adaptado por vaga

`busca-vagas cv` adapta o seu currículo para uma vaga com IA e grava `.md`, `.html` e `.pdf` em
`cv.output_dir` (padrão `data/cv/`). A IA pode reordenar, resumir e usar os termos da vaga, mas
o resultado é **conferido contra o currículo base**: linhas `###` (cargo, empresa, período)
alteradas ou removidas, seções novas, números que não existem no base e tecnologias do filtro
(`filter.required` e `filter.keywords`) que você não citou são apontados. Se houver problema, a
IA recebe a lista e tenta de novo; o que sobrar aparece como aviso (saída `2`) para você revisar.

```bash
uv run busca-vagas cv --base                         # só renderiza o base, para conferir o visual
uv run busca-vagas cv gupy:deliverit:13029656        # vaga já buscada: chave, URL ou id
uv run busca-vagas cv --file vaga.txt --company ACME # vaga de qualquer lugar (1ª linha = título)
uv run busca-vagas cv <vaga> --lang en --no-pdf      # força o idioma; só .md e .html
uv run busca-vagas cv <vaga> --notion                # e anexa o PDF na linha da vaga no Notion
uv run busca-vagas cv <vaga> --notion --attach data/cv/arquivo.md  # .md corrigido à mão, sem IA
```

Com `--notion`, o PDF só é anexado se a conferência passar; se não, corrija o `.md` e use
`--attach`, que renderiza de novo e anexa (substituindo o anexo anterior).

O currículo base é um Markdown por idioma (`cv.base`), sem dados de contato:

```markdown
# Desenvolvedor Python
## Sobre
Parágrafo de resumo.
## Experiência profissional
### Cargo | Empresa | 08/2024 – 11/2026
- Realização com o resultado.
```

O idioma segue o da vaga (ou `--lang`). O cabeçalho (nome, e-mail, links) vem de `cv.contact`,
um JSON local que nunca vai para a IA, e `cv.mask` troca termos como o nome do empregador por
marcadores antes do envio. O template padrão (`src/busca_vagas/templates/curriculo.html`) é de
uma coluna, sem tabelas nem ícones, o formato que os sistemas de triagem (ATS) leem melhor;
`cv.template` aceita um HTML próprio. Exemplos em `examples/`. O PDF usa o
[WeasyPrint](https://weasyprint.org), que precisa da biblioteca Pango do sistema (já vem na
maioria das distribuições Linux).

## Configuração

Tudo fica no `config.json`. O [`config.example.json`](config.example.json) é um ponto de
partida completo, e o [`config.schema.json`](config.schema.json) documenta e valida cada campo:

- **Editores** (VS Code e afins) leem o `"$schema"` do início do arquivo e passam a autocompletar,
  mostrar a descrição de cada campo ao passar o mouse e marcar erros enquanto você digita.
- **Agentes de IA** podem receber o schema e o seu currículo e gerar uma config válida.
- `uv run busca-vagas schema` imprime o schema atualizado.

```json
{
  "$schema": "./config.schema.json",
  "data_dir": "data",
  "filter": {
    "title_include": ["developer", "engineer", "software"],
    "title_exclude": ["devops", "qa", "manager"],
    "stack_exclude": ["java", ".net"],
    "required": [{"name": "Python", "terms": ["python"], "weight": 10}],
    "keywords": [{"name": "AWS", "terms": ["aws", "amazon web services"], "weight": 5}]
  },
  "profiles": {
    "senior_remoto_br": {"levels": ["senior"], "countries": ["BR"], "remote_only": true}
  },
  "sources": [{"type": "lever", "company": "ciandt", "profile": "senior_remoto_br"}],
  "match": {"backend": "opencode", "model": "opencode/deepseek-v4.1-flash-free", "resume": "curriculo.md"},
  "notifiers": [{"type": "telegram"}]
}
```

| Campo                  | O que faz                                                                  |
| ---------------------- | -------------------------------------------------------------------------- |
| `filter.title_include` | O título precisa citar ao menos um. Vazio aceita qualquer título.          |
| `filter.title_exclude` | Descarta a vaga se o título citar algum.                                   |
| `filter.stack_exclude` | Descarta pela stack no título, a menos que ele cite uma palavra obrigatória. |
| `filter.required`      | A vaga precisa citar ao menos uma (e elas pontuam).                        |
| `filter.keywords`      | Só pontuam.                                                                |
| `profiles`             | Perfis por nome: `levels` (`junior`, `pleno`, `senior`, `master`), `countries`, `remote_only`, `max_age_days` (descarta vagas publicadas há mais de N dias). |
| `sources`              | Fontes; `type` escolhe o adapter e os demais campos são dele.               |
| `match`                | IA do `--match`; `resume` é o currículo **sem dados pessoais**.             |
| `match.areas`          | Áreas aceitas, informadas pela IA (veja [Área da vaga](#área-da-vaga)). Vazio = todas. |
| `workers`              | No `run`, consultas simultâneas a cada plataforma (padrão 4).               |
| `max_minutes`          | No `run`, depois de N minutos deixa o resto para a próxima execução (padrão 25). |
| `notifiers`            | Acionados com `--notify`.                                                  |
| `skills`               | Mapa de habilidades: `high`, `medium` (limiares da prioridade) e `aliases`. |

Os termos são palavras inteiras, sem diferenciar maiúsculas: `sql` não casa em "NoSQL", `java`
não casa em "JavaScript".

### Área da vaga

O título nem sempre diz o que a vaga é: "engineer" serve para software, redes ou mecânica. Na mesma
avaliação do `--match`, a IA informa a área do trabalho principal, e `match.areas` diz quais interessam:

```json
"match": {"resume": "curriculo.md", "areas": ["software", "ia"]}
```

As áreas são `software`, `ia`, `dados`, `seguranca`, `infra` e `outra`. As vagas das demais não são
notificadas: aparecem no fim da saída como `[descartada]`, com o motivo, e ficam em `data/seen.json`. Se
a vaga veio da triagem do Notion, a linha vira "Descartada". Sem uma área reconhecida, a vaga passa.

```bash
grep -a -A1 "^\[descartada\]" data/cron.log   # para conferir o que foi descartado
```

### Vagas em inglês

Vagas em inglês aparecem com `[EN]` e só passam se contratarem no Brasil/LATAM ou se forem
remotas. Uma remota que diz aceitar só outra região ("Remote - US", "must be based in the UK")
não passa. Para desligar: `"english_needs_latam_or_remote": false` no perfil.

### Como a vaga é pontuada

1. **Perfil da fonte:** país, modalidade (remoto) e senioridade detectada no título. Campos que a
   fonte não informa não reprovam a vaga.
2. **Título:** precisa casar `title_include` e não casar `title_exclude` nem `stack_exclude`.
3. **Palavras obrigatórias:** pelo menos uma no título ou na descrição.
4. **Pontuação:** peso de cada termo encontrado, mais `mention_bonus` por menção extra das
   obrigatórias. Termos no título valem `title_bonus` vezes mais.

## Arquitetura

Hexagonal (ports & adapters). O núcleo não conhece nenhuma fonte, IA, armazenamento ou
canal de notificação: só as **portas** (interfaces) que eles implementam.

```
 ENTRADA                       NÚCLEO                                SAÍDA
                ┌─────────────────────────────────────────┐
 ┌─────────┐    │ application/ports/inbound  SearchJobs   │
 │ cli.py  │───▶│        ▲                                │
 └─────────┘    │ use_cases/search_jobs.py ──────────────────▶ JobSource  ◀── LeverSource, CachedSource
 ┌─────────┐    │        │                                │
 │ setup   │    │ use_cases/match_jobs.py ───────────────────▶ LLMClient  ◀── OpencodeCLI
 │ (futuro)│    │        │                                │
 └─────────┘    │        ▼                         ──────────▶ KeyValueStore ◀── JsonStore
                │ domain/ (puro): Posting, regras,  ──────────▶ Notifier   ◀── Console, JsonFile,
                │ filtro, níveis                          │                    Telegram
                └─────────────────────────────────────────┘
 config.json ─▶ config/loader ─▶ bootstrap.py (único que conhece os adapters concretos)
```

As dependências apontam sempre para dentro: `adapters → application → domain`. O teste
`tests/test_architecture.py` garante isso.

### Pipeline (`application/use_cases/search_jobs.py`)

```
 [1] fetch          todas as fontes em paralelo, até `workers` consultas por plataforma (com
                    cache, a menos que --refresh)
 [2] dedupe         por Posting.key = "fonte:empresa:id"
 [3] perfil         país · remoto · senioridade
 [4] regras         título · stacks · palavra obrigatória · pontuação
 [5] novas?         --new-only: descarta as já vistas. As da triagem do Notion sempre contam como
                    novas; com --notify, as reprovadas em [3] e [4] voltam para lá com o motivo
 [6] descrição e    --match: prompt + currículo → LLMClient → JSON (com cache); com --notify, cada
     match IA       vaga tem a etapa gravada em data/pipeline.json
 [7] notify         --notify: cada notificador recebe as vagas que ainda não recebeu + falhas novas
 [8] marcar vistas  só com --notify, e só as entregues a todos; grava as vagas em data/db e
                    recalcula o mapa de habilidades
 [9] report         console + arquivo JSON (sempre), já com os avisos
```

### Estrutura

```
src/busca_vagas/
├── domain/                  # entidades e regras puras (sem I/O)
├── application/
│   ├── ports/               # interfaces: inbound, sources, llm, storage, notifier
│   └── use_cases/           # search_jobs, pipeline, match_jobs, skills, discover, tailor_resume (cv)
├── adapters/
│   ├── inbound/cli.py
│   └── outbound/            # sources/, llm/, storage/, notifiers/, discovery/, resume/ (HTML e PDF)
├── config/                  # schema (pydantic → config.schema.json) e loader (JSON → domínio)
├── bootstrap.py             # composition root
├── prompts/                 # prompts padrão: match.md e tailor.md
└── templates/curriculo.html # template padrão do currículo
```

## Estendendo

Cada extensão é um módulo novo, mais uma linha no registro do pacote correspondente.

| Quero adicionar...           | Implemente a porta                   | Registre em                              |
| ---------------------------- | ------------------------------------ | ---------------------------------------- |
| Fonte (Workday, Catho...)    | `JobSource` (`name`, `fetch()`)      | `adapters/outbound/sources/__init__.py`  |
| IA (Claude, Ollama...)       | `LLMClient` (`model_id`, `complete`) | `adapters/outbound/llm/__init__.py`      |
| Notificação (e-mail...)      | `Notifier` (`notify(report)`)        | `adapters/outbound/notifiers/__init__.py`|

Cada classe recebe as opções do seu bloco na config via `from_options(dict)`. Por exemplo,
`{"type": "greenhouse", "company": "..."}` em `sources`. Documente as opções novas na descrição
do modelo em `config/schema.py` e regenere o schema (`uv run busca-vagas schema > config.schema.json`;
um teste avisa se ele ficar desatualizado).

## Privacidade

- O currículo enviado à IA é o arquivo de `match.resume` (e, no `cv`, os de `cv.base`).
  **Remova deles nome, contatos e links**; no `cv`, eles ficam em `cv.contact`, que não é enviado,
  e `cv.mask` esconde outros termos (ex.: o nome do empregador).
  Os modelos gratuitos do opencode rodam num serviço externo.
- O opencode roda numa pasta temporária, então o agente não enxerga os arquivos do projeto.
- O acesso ao Gmail é só de leitura, e a fonte só usa e-mails de `jobalerts-noreply@linkedin.com` e
  `jobs-noreply@linkedin.com`. A autorização
  fica em `data/gmail/token.json`, legível só pelo seu usuário: quem tiver esse arquivo e o
  `credentials.json` consegue ler o seu e-mail.
- O token do bot dá controle total sobre ele: guarde-o em variável de ambiente, não no git. As
  mensagens de erro nunca mostram o token.
- `config.json`, `data/`, `curriculo*` e as saídas ficam fora do git (veja o `.gitignore`).

## Desenvolvimento

```bash
uv run pytest
uv run ruff check . && uv run ruff format .
```

Os testes de `application/` usam fakes das portas, sem rede e sem IA. Os de `domain/` incluem
uma caracterização com 107 vagas reais (`tests/fixtures/`).

## Licença

[MIT](LICENSE)
