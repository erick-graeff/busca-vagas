---
name: renovar-gmail
description: Renova a autorização do Gmail usada pela fonte linkedin_email do busca-vagas, que vence a cada 7 dias com o app do Google em modo de teste. Use quando chegar o aviso "prazo do acesso ao Gmail" ou "acesso ao Gmail", quando os alertas do LinkedIn pararem de entrar, ou quando a pessoa pedir para renovar, reautorizar ou fazer login no Gmail.
---

# Renovar o acesso ao Gmail

Rode tudo na raiz do repositório. Nunca abra, mostre ou copie `data/gmail/credentials.json` nem
`data/gmail/token.json`: juntos, eles dão acesso ao e-mail da pessoa.

## 1. Diagnóstico

```bash
uv run busca-vagas gmail --status
```

- **"acesso válido até ..."** com mais de 2 dias: não precisa renovar. Se a queixa era falta de vagas,
  vá para o passo 3.
- **"sem acesso: ..."** (saída 2) ou menos de 2 dias: passo 2, salvo se a tabela do fim disser outra coisa.

## 2. Login

Avise a pessoa antes: o navegador vai abrir, é preciso entrar com a conta que recebe os alertas,
passar por "O Google não verificou este app" (**Avançado → Acessar**), deixar a permissão de leitura
marcada e concluir em até 5 minutos. Então rode, com tempo limite acima de 5 minutos:

```bash
uv run busca-vagas gmail --login --days 3
```

Só a pessoa pode autorizar: não tente clicar nem preencher a tela do Google por ela. Se o navegador
não abrir, passe a ela o endereço que o comando imprime.

## 3. Conferência

1. `uv run busca-vagas gmail --status` deve mostrar a nova validade.
2. A lista do login deve trazer vagas. Com "não reconheci", rode `uv run busca-vagas gmail --check`.
3. Procure `Gmail` e `linkedin_email` no fim de `data/cron.log`. O próximo `run` do cron avisa sozinho
   que voltou a funcionar; não rode `run --notify` só para testar, porque ele envia mensagens de verdade.

Diga à pessoa até quando o acesso vale. Só são relidos os e-mails dos últimos `since_days` dias da
config: se ficou vencido por mais tempo, rode `gmail --days N` para listar as vagas que o cron perdeu.

## Erros

| Mensagem | Causa e solução |
| --- | --- |
| `expirou ou foi revogada`, `recusou a autorização` | Prazo de 7 dias, senha trocada ou acesso revogado: passo 2. |
| `ainda não autorizado` | Falta o `token.json`: passo 2. |
| `falta o arquivo ... credentials.json` | Baixar de novo o cliente "App para computador" (README, "Vagas por e-mail"). |
| `recusou o pedido: invalid_client` ou `deleted_client` | O cliente foi apagado no Google Cloud: criar outro e salvar como `credentials.json`. |
| `access_denied` ou "app em teste" no navegador | O e-mail não está em "Usuários de teste" de https://console.cloud.google.com/auth/audience |
| `permissão de leitura do Gmail não foi marcada` | Refazer o passo 2 deixando a caixa marcada. |
| `tempo esgotado` | Passaram os 5 minutos: refazer o passo 2. |
| `respondeu 403` | A API do Gmail está desativada no projeto: https://console.cloud.google.com/apis/library/gmail.googleapis.com |
| `falha ao falar com o login`, `falha ao consultar` | Rede ou Google fora do ar: tentar mais tarde, sem refazer o login. |

## Para não precisar mais renovar

O prazo de 7 dias só existe com o app em "Teste". Em https://console.cloud.google.com/auth/audience,
"Publicar app" muda para "Em produção"; para usuários do tipo "Externo" isso não exige Google
Workspace nem verificação para uso próprio. Depois de publicar, refaça o login uma vez.
