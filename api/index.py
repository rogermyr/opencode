import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI(title="opencode")

GITHUB_API = "https://api.github.com"
TELEGRAM_API = "https://api.telegram.org"
GITHUB_REPO = os.environ.get("GITHUB_REPO", "rogermyr/opencode")

REPOS = {
    "opencode": "rogermyr/opencode",
    "licitaradar-frontend": "rogermyr/licita-frontend-vercel",
    "licitaradar-backend": "rogermyr/licita_backend_vercel",
    "licitaradar-worker": "rogermyr/vercel_saas",
}

HELP_COMMANDS = {"ajuda", "help", "start", "comandos"}
CREATE_COMMANDS = {"issue", "nova", "new", "criar", "task", "tarefa"}
CLOSE_COMMANDS = {"fechar", "encerrar", "close", "fecha"}
QUESTION_COMMANDS = {"pergunta", "perguntar", "question", "ask", "duvida"}
QUESTION_LABEL = "pergunta"
QUESTION_INSTRUCTION = (
    "Responda apenas com a resposta, em portugues, sem alterar arquivos "
    "e sem abrir pull request. Pergunta: "
)
REPO_PATTERN = re.compile(r"^[\w.-]+/[\w.-]+$")
COMMAND_PATTERN = re.compile(r"^[a-z0-9_-]+$")
ISSUE_REF_PATTERN = re.compile(r"^#?(\d+)$")

READ_COMMANDS = {
    "status": "issues",
    "st": "issues",
    "resumo": "issues",
    "issues": "issues",
    "listar": "issues",
    "prs": "pulls",
    "pr": "pulls",
    "pulls": "pulls",
}

HELP_TEXT = (
    "🤖 opencode • Central de Ajuda\n"
    "\n"
    "Transforme mensagens em tarefas no GitHub sem sair do Telegram. 🚀\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "🚀 COMEÇO RÁPIDO\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• Envie uma mensagem para criar uma issue no repositório padrão.\n"
    "• Responda a uma mensagem para anexar o contexto à tarefa.\n"
    "• Exemplo: /opencode corrigir o botão de login\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "📁 REPOSITÓRIOS\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• /opencode <tarefa> — repositório opencode\n"
    "• /licitaradar-frontend <tarefa>\n"
    "• /licitaradar-backend <tarefa>\n"
    "• /licitaradar-worker <tarefa>\n"
    "• /repos — lista os repositórios disponíveis\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "📌 TAREFAS E ISSUES\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• /issue [repo] <tarefa> — cria uma issue escolhendo o repositório\n"
    "• /fechar [repo] <número> [comentário] — encerra uma issue\n"
    "• /status [repo] — resumo de issues e PRs abertos\n"
    "• /issues [repo] — lista as issues abertas\n"
    "• /prs [repo] — lista os PRs abertos\n"
    "• /pergunta [repo] <pergunta> — o opencode responde sem abrir PR\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "⚙️ UTILITÁRIOS\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• /ping — verifica se o bot está no ar\n"
    "• /ajuda, /help ou /start — mostra esta mensagem\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "💡 DICAS\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• A primeira linha vira o título da issue; o restante vira o corpo.\n"
    "• O [repo] é opcional: sem ele, vale o repositório padrão.\n"
    "• Comandos desconhecidos não criam issues por engano.\n"
    "\n"
    "É só mandar sua tarefa. ✨"
)

MAX_MESSAGE_LENGTH = 4096
SEEN_UPDATES_MAX = 1000
SEEN_UPDATES_TTL = 24 * 60 * 60
RATE_LIMIT = 20
RATE_WINDOW = 60

_seen_updates: dict[int, float] = {}
_rate_events: dict[int, list[float]] = {}
_state_lock = threading.Lock()


def split_command(text: str) -> tuple[str, str]:
    """Separa um comando (/nome@bot) dos argumentos restantes."""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return "", stripped
    first, _, rest = stripped.partition(" ")
    command = first[1:].split("@", 1)[0].lower()
    return command, rest.strip()


def is_help_command(text: str) -> bool:
    command, args = split_command(text)
    return command in HELP_COMMANDS and not args


def parse_command(text: str) -> tuple[str, str]:
    """Retorna (repo, tarefa). Sem prefixo conhecido, usa o repo padrao."""
    command, args = split_command(text)
    if command in REPOS and args:
        return REPOS[command], args
    return GITHUB_REPO, (text or "").strip()


def resolve_repo(args: str, default: str | None = None) -> tuple[str, str]:
    """Resolve o repo a partir de um alias ou de owner/repo no inicio dos args."""
    default = default or GITHUB_REPO
    text = (args or "").strip()
    if not text:
        return default, ""
    first, _, rest = text.partition(" ")
    key = first.lower()
    if key in REPOS:
        return REPOS[key], rest.strip()
    if REPO_PATTERN.match(first):
        return first, rest.strip()
    return default, text


def parse_issue_ref(args: str, default: str | None = None) -> tuple[str, int | None, str]:
    """Resolve repo, numero da issue e comentario opcional.

    Aceita "123", "#123", "repo 123" e "repo #123 comentario".
    """
    repo, rest = resolve_repo(args, default)
    first, _, remainder = rest.partition(" ")
    match = ISSUE_REF_PATTERN.match(first)
    if not match:
        return repo, None, rest
    return repo, int(match.group(1)), remainder.strip()


def format_repo_list() -> str:
    lines = ["Repositorios disponiveis:"]
    for alias, repo in REPOS.items():
        marker = " (padrao)" if repo == GITHUB_REPO else ""
        lines.append(f"- /{alias}{marker} -> {repo}")
    lines.append("Sem prefixo, a tarefa vai para o repositorio padrao.")
    return "\n".join(lines)


def _json_request(
    method: str, url: str, payload: dict | None = None, headers: dict | None = None
) -> dict:
    request = urllib.request.Request(
        url,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read() or b"{}")


def _post_json(url: str, payload: dict, headers: dict | None = None) -> dict:
    return _json_request("POST", url, payload, headers)


def _patch_json(url: str, payload: dict, headers: dict | None = None) -> dict:
    return _json_request("PATCH", url, payload, headers)


def _get_json(url: str, headers: dict | None = None) -> dict | list:
    request = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read() or b"{}")


def extract_task(update: dict) -> tuple[int | None, int | None, str]:
    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    return sender.get("id"), chat.get("id"), (message.get("text") or "").strip()


def extract_context(update: dict) -> dict:
    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    reply = message.get("reply_to_message") or {}
    return {
        "user_id": sender.get("id"),
        "chat_id": chat.get("id"),
        "text": (message.get("text") or "").strip(),
        "message_id": message.get("message_id"),
        "update_id": update.get("update_id"),
        "reply_text": (reply.get("text") or "").strip(),
    }


def valid_webhook_secret(provided: str | None, expected: str) -> bool:
    if not expected:
        return True
    return provided is not None and hmac.compare_digest(provided, expected)


def claim_update(update_id: int | None, now: float | None = None) -> bool:
    """Evita processar duas vezes o mesmo update_id (reentrega do Telegram)."""
    if update_id is None:
        return True
    now = now or time.time()
    with _state_lock:
        while _seen_updates:
            oldest_id = next(iter(_seen_updates))
            expired = now - _seen_updates[oldest_id] > SEEN_UPDATES_TTL
            if not expired and len(_seen_updates) < SEEN_UPDATES_MAX:
                break
            del _seen_updates[oldest_id]
        if update_id in _seen_updates:
            return False
        _seen_updates[update_id] = now
        return True


def rate_limited(user_id: int | None, now: float | None = None) -> bool:
    if user_id is None:
        return False
    now = now or time.time()
    with _state_lock:
        events = [t for t in _rate_events.get(user_id, []) if now - t < RATE_WINDOW]
        events.append(now)
        _rate_events[user_id] = events
        return len(events) > RATE_LIMIT


def github_headers() -> dict | None:
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return None
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "opencode-telegram-bot",
    }


def build_issue_payload(task: str) -> dict:
    """Primeira linha vira titulo; o restante vira corpo da issue."""
    task = (task or "").strip()
    first, _, rest = task.partition("\n")
    title = (first.strip() or task)[:120]
    body_text = rest.strip() or task
    return {
        "title": title,
        "body": f"Tarefa enviada pelo Telegram:\n\n{body_text}",
    }


def create_issue(repo: str, task: str, headers: dict) -> dict:
    issue = _post_json(f"{GITHUB_API}/repos/{repo}/issues", build_issue_payload(task), headers)
    _post_json(
        f"{GITHUB_API}/repos/{repo}/issues/{issue['number']}/comments",
        {"body": f"/opencode {task}"},
        headers,
    )
    return issue


def build_question_payload(question: str) -> dict:
    """Primeira linha vira titulo; o restante vira corpo da issue de pergunta."""
    question = (question or "").strip()
    first, _, _ = question.partition("\n")
    title = f"Pergunta: {first.strip() or question}"[:120]
    return {
        "title": title,
        "body": f"Pergunta enviada pelo Telegram:\n\n{question}",
        "labels": [QUESTION_LABEL],
    }


def build_question_comment(question: str) -> dict:
    """Comentario que dispara o opencode apenas para responder, sem abrir PR."""
    return {"body": f"/opencode {QUESTION_INSTRUCTION}{question}"}


def create_question_issue(repo: str, question: str, headers: dict) -> dict:
    issue = _post_json(
        f"{GITHUB_API}/repos/{repo}/issues",
        build_question_payload(question),
        headers,
    )
    _post_json(
        f"{GITHUB_API}/repos/{repo}/issues/{issue['number']}/comments",
        build_question_comment(question),
        headers,
    )
    return issue


def close_issue(repo: str, number: int, headers: dict, comment: str = "") -> dict:
    """Comenta (opcionalmente) e encerra a issue informada."""
    comment = (comment or "").strip()
    if comment:
        _post_json(
            f"{GITHUB_API}/repos/{repo}/issues/{number}/comments",
            {"body": comment},
            headers,
        )
    return _patch_json(
        f"{GITHUB_API}/repos/{repo}/issues/{number}",
        {"state": "closed"},
        headers,
    )


def split_message(text: str, limit: int = MAX_MESSAGE_LENGTH) -> list[str]:
    text = text or ""
    if len(text) <= limit:
        return [text]
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks


def telegram_payload(chat_id: int, text: str, reply_to: int | None = None) -> dict:
    payload: dict = {"chat_id": chat_id, "text": text}
    if "https://" in text or "http://" in text:
        payload["disable_web_page_preview"] = True
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    return payload


def send_message(bot_token: str, chat_id: int, text: str, reply_to: int | None = None) -> None:
    for chunk in split_message(text):
        _post_json(
            f"{TELEGRAM_API}/bot{bot_token}/sendMessage",
            telegram_payload(chat_id, chunk, reply_to),
        )


def _issue_lines(items: list[dict], limit: int) -> list[str]:
    return [
        f"- #{item.get('number')} {item.get('title', '')} ({item.get('html_url', '')})"
        for item in items[:limit]
    ]


def format_status(repo: str, items: list[dict], limit: int = 5) -> str:
    prs = [item for item in items if "pull_request" in item]
    issues = [item for item in items if "pull_request" not in item]
    lines = [
        f"Status de {repo}:",
        f"- Issues abertas: {len(issues)}",
        f"- PRs abertos: {len(prs)}",
    ]
    if prs:
        lines += ["", "PRs recentes:", *_issue_lines(prs, limit)]
    if issues:
        lines += ["", "Issues recentes:", *_issue_lines(issues, limit)]
    return "\n".join(lines)


def format_issues(repo: str, items: list[dict], limit: int = 10) -> str:
    issues = [item for item in items if "pull_request" not in item]
    if not issues:
        return f"Nenhuma issue aberta em {repo}."
    return "\n".join([f"Issues abertas em {repo}:", *_issue_lines(issues, limit)])


def format_pulls(repo: str, items: list[dict], limit: int = 10) -> str:
    if not items:
        return f"Nenhum PR aberto em {repo}."
    return "\n".join([f"PRs abertos em {repo}:", *_issue_lines(items, limit)])


def fetch_repo_items(repo: str, kind: str, headers: dict) -> list[dict]:
    if kind == "pulls":
        url = f"{GITHUB_API}/repos/{repo}/pulls?state=open&per_page=100"
    else:
        url = f"{GITHUB_API}/repos/{repo}/issues?state=open&per_page=100"
    items = _get_json(url, headers)
    return items if isinstance(items, list) else []


FORMATTERS = {
    "status": format_status,
    "st": format_status,
    "resumo": format_status,
    "issues": format_issues,
    "listar": format_issues,
    "prs": format_pulls,
    "pr": format_pulls,
    "pulls": format_pulls,
}


def _github_error_message(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"Erro ao consultar o GitHub: HTTP {exc.code}. Verifique o GITHUB_TOKEN."
    return "Erro inesperado ao consultar o GitHub."


_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_WORKING_TEXT = {"working", "working on it", "processando", "em andamento"}


def strip_markdown_links(text: str) -> str:
    """Troca [texto](url) por texto, para comparar o conteudo real da mensagem."""
    return _MARKDOWN_LINK.sub(r"\1", text or "").strip()


def is_working_placeholder(body: str) -> bool:
    """Detecta o comentario provisorio do opencode ("Working...").

    A acao do opencode publica exatamente "Working..." (as vezes como
    "[Working...](link)" ou "Working…") e depois edita o mesmo comentario
    com a resposta final. Esse placeholder nunca deve virar resposta.
    """
    text = strip_markdown_links(body)
    if not text:
        return True
    first = text.splitlines()[0].strip()
    plain = first.strip(" .…!•-").strip().lower()
    return plain in _WORKING_TEXT


def is_question_issue(issue: dict) -> bool:
    """Identifica a issue de /pergunta pela label ou pelo titulo."""
    labels = {
        str(label.get("name", "")).strip().lower()
        for label in issue.get("labels") or []
    }
    if QUESTION_LABEL in labels:
        return True
    title = str(issue.get("title", "")).strip().lower()
    return title.startswith("pergunta:")


def refresh_edited_comment(payload: dict) -> dict:
    """Busca o corpo atual do comentario editado.

    O payload de "edited" pode chegar com o corpo antigo (o placeholder
    "Working...") por atraso de propagacao do GitHub. Quando isso acontece,
    buscamos o comentario na API para nao perder a resposta final.
    """
    comment = payload.get("comment") or {}
    body = (comment.get("body") or "").strip()
    if body and not is_working_placeholder(body):
        return payload
    url = str(comment.get("url") or "")
    headers = github_headers()
    if not headers or not url.startswith(f"{GITHUB_API}/"):
        return payload
    try:
        fresh = _get_json(url, headers)
    except Exception as exc:  # noqa: BLE001
        print(f"github: falha ao atualizar comentario: {exc}", flush=True)
        return payload
    fresh_body = (fresh.get("body") or "").strip() if isinstance(fresh, dict) else ""
    if not fresh_body:
        return payload
    return {**payload, "comment": {**comment, "body": fresh_body}}


_sent_answers: dict[str, float] = {}
ANSWER_DEDUPE_TTL = 10 * 60


def should_forward_answer(comment: dict, now: float | None = None) -> bool:
    """Evita mandar a mesma resposta duas vezes para o Telegram."""
    comment_id = comment.get("id")
    body = (comment.get("body") or "").strip()
    if comment_id is None or not body:
        return True
    key = f"{comment_id}:{hashlib.sha256(body.encode()).hexdigest()}"
    now = now or time.time()
    with _state_lock:
        while _sent_answers:
            oldest = next(iter(_sent_answers))
            expired = now - _sent_answers[oldest] > ANSWER_DEDUPE_TTL
            if not expired and len(_sent_answers) < SEEN_UPDATES_MAX:
                break
            del _sent_answers[oldest]
        if key in _sent_answers:
            return False
        _sent_answers[key] = now
        return True


def github_event_message(event: str, payload: dict) -> str | None:
    """Monta a mensagem para o Telegram a partir de um evento do GitHub."""
    if event == "pull_request":
        pr = payload.get("pull_request") or {}
        action = payload.get("action")
        if action == "opened":
            return f"PR aberto: {pr.get('title', '')}\n{pr.get('html_url', '')}"
        if action == "closed" and pr.get("merged"):
            return f"PR mergeado: {pr.get('title', '')}\n{pr.get('html_url', '')}"
        return None

    if event == "issue_comment":
        # O opencode publica "Working..." e depois edita o mesmo comentario
        # com a resposta final; por isso os eventos "edited" tambem importam.
        if payload.get("action") not in {"created", "edited"}:
            return None
        issue = payload.get("issue") or {}
        if not is_question_issue(issue):
            return None
        body = ((payload.get("comment") or {}).get("body") or "").strip()
        if not body or body.startswith("/opencode") or body.startswith("/oc"):
            return None
        if is_working_placeholder(body):
            return None
        title = issue.get("title", "")
        return f"Resposta do opencode para \"{title}\":\n\n{body}"

    return None


@app.get("/")
def root():
    return {"status": "ok", "app": "opencode"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/telegram")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    webhook_secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not valid_webhook_secret(x_telegram_bot_api_secret_token, webhook_secret):
        print("telegram: segredo do webhook invalido", flush=True)
        raise HTTPException(status_code=401, detail="invalid webhook secret")

    update = await request.json()
    ctx = extract_context(update)
    user_id, chat_id, text = ctx["user_id"], ctx["chat_id"], ctx["text"]

    allowed = os.environ.get("TELEGRAM_ALLOWED_USER_ID", "")
    if not allowed or str(user_id) != allowed or not text:
        print(f"telegram: ignorado user_id={user_id} texto={bool(text)}", flush=True)
        return {"ok": True}

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")

    def notify(message: str, reply_to: int | None = None) -> None:
        if bot_token and chat_id:
            try:
                send_message(bot_token, chat_id, message, reply_to)
            except Exception as exc:  # noqa: BLE001
                print(f"telegram: falha ao responder: {exc}", flush=True)

    if not claim_update(ctx["update_id"]):
        print(f"telegram: update duplicado update_id={ctx['update_id']}", flush=True)
        return {"ok": True, "duplicate": True}

    if rate_limited(user_id):
        print(f"telegram: limite de mensagens user_id={user_id}", flush=True)
        notify("Muitas mensagens em pouco tempo. Aguarde um minuto.")
        return {"ok": False, "stage": "rate_limit"}

    command, args = split_command(text)

    if command in HELP_COMMANDS or is_help_command(text):
        print(f"telegram: ajuda solicitada user_id={user_id}", flush=True)
        notify(HELP_TEXT)
        return {"ok": True, "help": True}

    if command == "ping":
        notify("pong")
        return {"ok": True, "pong": True}

    if command in {"repos", "repo", "repositorios"}:
        notify(format_repo_list())
        return {"ok": True, "repos": True}

    if command in READ_COMMANDS:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        repo, _ = resolve_repo(args)
        kind = READ_COMMANDS[command]
        try:
            items = fetch_repo_items(repo, kind, headers)
        except Exception as exc:  # noqa: BLE001
            print(f"github: falha {exc}", flush=True)
            notify(_github_error_message(exc))
            return {"ok": False, "stage": "github"}
        notify(FORMATTERS[command](repo, items), ctx["message_id"])
        return {"ok": True, "command": command, "repo": repo}

    if command in CLOSE_COMMANDS:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        repo, number, comment = parse_issue_ref(args)
        if number is None:
            notify(
                "Informe o numero da issue, por exemplo: "
                "/fechar 123 ou /fechar licitaradar-frontend 123."
            )
            return {"ok": False, "stage": "empty"}
        try:
            issue = close_issue(repo, number, headers, comment)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            print(f"github: HTTP {exc.code} {detail}", flush=True)
            notify(f"Erro ao encerrar a issue no GitHub: HTTP {exc.code}. Verifique o GITHUB_TOKEN.")
            return {"ok": False, "stage": "github", "status": exc.code}
        except Exception as exc:  # noqa: BLE001
            print(f"github: falha {exc}", flush=True)
            notify("Erro inesperado ao falar com o GitHub.")
            return {"ok": False, "stage": "github"}
        notify(
            f"Issue #{number} encerrada em {repo}.\n{issue.get('html_url', '')}",
            ctx["message_id"],
        )
        return {
            "ok": True,
            "command": command,
            "repo": repo,
            "issue": issue.get("html_url"),
        }

    if command in QUESTION_COMMANDS:
        repo, question = resolve_repo(args)
        if ctx["reply_text"]:
            question = f"{question}\n\nContexto (mensagem respondida):\n{ctx['reply_text']}"
        if not question.strip():
            notify(
                "Envie a pergunta junto com o comando, por exemplo: "
                "/pergunta como funciona o webhook?"
            )
            return {"ok": False, "stage": "empty"}
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        print(f"telegram: pergunta aceita user_id={user_id} repo={repo}", flush=True)
        try:
            issue = create_question_issue(repo, question, headers)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            print(f"github: HTTP {exc.code} {detail}", flush=True)
            notify(f"Erro ao enviar a pergunta ao GitHub: HTTP {exc.code}. Verifique o GITHUB_TOKEN.")
            return {"ok": False, "stage": "github", "status": exc.code}
        except Exception as exc:  # noqa: BLE001
            print(f"github: falha {exc}", flush=True)
            notify("Erro inesperado ao falar com o GitHub.")
            return {"ok": False, "stage": "github"}
        notify(
            f"Pergunta enviada. Issue #{issue['number']}: {issue['html_url']}\n"
            "A resposta do opencode aparecera aqui assim que ficar pronta.",
            ctx["message_id"],
        )
        return {
            "ok": True,
            "command": command,
            "repo": repo,
            "issue": issue["html_url"],
        }

    if command in REPOS:
        repo, task = REPOS[command], args
    elif command in CREATE_COMMANDS:
        repo, task = resolve_repo(args)
    elif not command:
        repo, task = GITHUB_REPO, text
    elif COMMAND_PATTERN.match(command):
        notify(f"Comando desconhecido: /{command}\n\n{HELP_TEXT}")
        return {"ok": True, "unknown": command}
    else:
        repo, task = GITHUB_REPO, text

    if ctx["reply_text"]:
        task = f"{task}\n\nContexto (mensagem respondida):\n{ctx['reply_text']}"

    if not task.strip():
        notify("Envie uma tarefa junto com o comando, por exemplo: /opencode corrigir o README.")
        return {"ok": False, "stage": "empty"}

    headers = github_headers()
    if not headers:
        notify("GITHUB_TOKEN nao configurado.")
        return {"ok": False, "stage": "config"}

    print(f"telegram: tarefa aceita user_id={user_id} repo={repo}", flush=True)
    try:
        issue = create_issue(repo, task, headers)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        print(f"github: HTTP {exc.code} {detail}", flush=True)
        notify(f"Erro ao criar a issue no GitHub: HTTP {exc.code}. Verifique o GITHUB_TOKEN.")
        return {"ok": False, "stage": "github", "status": exc.code}
    except Exception as exc:  # noqa: BLE001
        print(f"github: falha {exc}", flush=True)
        notify("Erro inesperado ao falar com o GitHub.")
        return {"ok": False, "stage": "github"}

    notify(
        f"Tarefa recebida. Issue #{issue['number']}: {issue['html_url']}",
        ctx["message_id"],
    )
    return {"ok": True, "issue": issue["html_url"]}


@app.post("/api/github")
async def github_webhook(request: Request):
    body = await request.body()
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    signature = request.headers.get("x-hub-signature-256", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=401, detail="invalid webhook signature")

    event = request.headers.get("x-github-event", "")
    payload = json.loads(body or b"{}")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_ALLOWED_USER_ID", "")

    if event == "issue_comment" and payload.get("action") == "edited":
        payload = refresh_edited_comment(payload)

    message = github_event_message(event, payload)

    if message and bot_token and chat_id:
        if not should_forward_answer(payload.get("comment") or {}):
            print("github: resposta duplicada ignorada", flush=True)
            return {"ok": True, "duplicate": True}
        try:
            send_message(bot_token, int(chat_id), message)
        except Exception as exc:  # noqa: BLE001
            print(f"telegram: falha ao notificar PR: {exc}", flush=True)

    return {"ok": True}
