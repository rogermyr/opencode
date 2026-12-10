# opencode

Fluxo 100% gratuito, sem cartão de crédito, para comandar o opencode pelo Telegram, sem usar o PC.

## Como usar

Basta enviar a tarefa para o bot no Telegram. Ele cuida do resto: abre o PR e devolve o link no chat.

## Fluxo planejado

Telegram -> rota de API na Vercel (`/api/telegram`) -> comentário `/opencode <tarefa>` em uma issue do GitHub -> opencode roda no GitHub Actions -> abre PR -> Vercel gera o preview e o Neon cria uma branch de banco -> o link do PR volta para o Telegram.

## Stack

- Python (FastAPI) na Vercel
- Postgres (Neon), com branch de banco por PR; o agente nunca acessa o banco de produção
- GitHub Actions + opencode (modelo gratuito do OpenCode Zen)
- Telegram Bot API (webhook)

## Regras

- Nenhum serviço que exija cartão de crédito.
- Segredos somente em GitHub Secrets e variáveis de ambiente da Vercel, nunca no código.
- Permissões mínimas no workflow e no token do GitHub.
- Comandos destrutivos bloqueados ou em "ask" na configuração do opencode.
- Nada de merge automático; todo merge é manual.

## App base

- `api/index.py`: app FastAPI mínimo (rota `/` e `/health`).
- A rota `/api/telegram` será adicionada em etapa posterior.
