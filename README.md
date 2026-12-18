# opencode

Fluxo 100% gratuito, sem cartão de crédito, para comandar o opencode pelo Telegram, sem usar o PC.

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

## Funções do bot

- Mensagem livre: pergunta qual repositório usar e cria a issue no escolhido (primeira linha vira título, o resto vira corpo).
- Seleção de repositório: quando o repositório não é informado, o bot lista os repositórios disponíveis numerados, espera a resposta numérica e nunca adivinha.
- `/opencode <tarefa>`, `/licitaradar <tarefa>` e `/aijudi <tarefa>`: escolhem o repositório pelo alias.
- `/pergunta [repo] <pergunta>`: o opencode responde sobre o repositório sem abrir PR; a resposta volta pelo Telegram.
- `/issue [repo] <tarefa>`: cria a issue escolhendo o repositório por alias ou `owner/repo`.
- `/fechar [repo] <numero> [comentario]`: encerra uma issue, com comentário opcional.
- `/status [repo]`: resume issues e PRs abertos.
- `/issues [repo]` e `/prs [repo]`: listam issues e PRs abertos.
- `/pr [repo] [numero] [instrucao]`: comenta em um PR existente para o opencode continuar a tarefa, sem merge automatico. Sem argumentos, o bot pergunta o repositório (numerado); depois lista os PRs abertos (número, título curto e branch de origem) para escolha numerada; por fim pede a instrução em texto livre. O comentário enviado é exatamente `/opencode <instrução>`. Atalhos: `/pr <repo>` pula a pergunta do repositório e lista os PRs, e `/pr <repo> <numero> <instrução>` comenta direto.
- `/promover [repo]`: abre um PR de `staging` para `main` no repositório informado (alias `licitaradar`/`aijudi` ou `owner/repo`), com o título `Produção: staging → main`, sem merge automático. Se já existir um PR aberto de `staging` para `main`, responde com o link existente sem duplicar; se as branches estiverem iguais, avisa que não há nada para promover. O link do PR volta pelo Telegram.
- `/cancelar`: cancela o fluxo guiado do `/pr` sem comentar nada.
- `/repos`: lista os repositórios disponíveis, numerados.
- `/ping`: verifica se o bot está no ar.
- `/ajuda`, `/help` e `/start`: mostram a ajuda.
- Responder uma mensagem anexa o texto respondido como contexto da tarefa.
- A resposta do `/pergunta` chega pelo webhook `/api/github` quando o opencode comenta na issue marcada com a label `pergunta`; depois de entregar a resposta, o bot encerra a issue automaticamente.
- Ao abrir um PR, o bot avisa no Telegram com o link e o resumo do que foi feito; o resumo publicado pelo opencode como comentário no PR também é encaminhado.

Confiabilidade e segurança:

- `update_id` é usado como chave de idempotência para ignorar reentregas do Telegram.
- O fluxo guiado do `/pr` expira após alguns minutos sem resposta e é cancelado se uma nova tarefa ou comando chegar no meio; resposta inválida cancela sem comentar.
- Há um limite simples de mensagens por usuário para evitar abuso/flood.
- O segredo do webhook é comparado em tempo constante.
- Mensagens longas são divididas antes de enviar ao Telegram.
- Comandos desconhecidos não criam issues por engano.
- O comando `/pr` usa o `GITHUB_TOKEN` já configurado na Vercel, sem segredo no código. Para listar PRs e comentar, o token precisa de `Pull requests: read` e `Issues: write` (ou do escopo clássico `repo`); se faltar permissão, o Telegram recebe o motivo resumido e o link do PR.
- O comando `/promover` usa o mesmo `GITHUB_TOKEN` via ambiente, sem segredo no código; para abrir o PR `staging → main`, o token precisa da permissão mínima `Pull requests: write`.
- O placeholder `Working...` do opencode é ignorado; se o evento `edited` chegar desatualizado, a resposta final é relida pela API do GitHub e não é reenviada em duplicidade.
- Quando o fluxo do opencode falha (`workflow_run` com `failure`, `timed_out` ou `action_required`), o bot avisa no Telegram com o título da execução e o link do run.
- Quando o deploy de uma branch do opencode falha (`deployment_status` com `failure` ou `error`), o Telegram avisa com a ref, o ambiente e o link da falha; o bot não pede correção automática.

## App base

- `api/index.py`: app FastAPI com `/`, `/health`, `/api/telegram` e `/api/github`.
- `tests/test_telegram.py`: testes de parsing, comandos, idempotência, limite e webhooks.

## Watchdog de limite gratuito

Ao atingir o limite gratuito, a Action é cancelada automaticamente.
Um aviso é enviado ao Telegram informando o cancelamento.
