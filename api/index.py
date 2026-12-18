import hashlib
import hmac
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request

from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI(title="opencode")

GITHUB_API = "https://api.github.com"
GITHUB_WEB = "https://github.com"
TELEGRAM_API = "https://api.telegram.org"
GITHUB_REPO = os.environ.get("GITHUB_REPO", "rogermyr/opencode")

REPOS = {
    "opencode": "rogermyr/opencode",
    "licitaradar": "rogermyr/licitaradar",
    "aijudi": "rogermyr/aijudi",
}
ALIAS_BY_REPO = {repo: alias for alias, repo in REPOS.items()}

HELP_COMMANDS = {"ajuda", "help", "start", "comandos"}
CREATE_COMMANDS = {"issue", "nova", "new", "criar", "task", "tarefa"}
CLOSE_COMMANDS = {"fechar", "encerrar", "close", "fecha"}
QUESTION_COMMANDS = {"pergunta", "perguntar", "question", "ask", "duvida"}
PR_COMMANDS = {"pr"}
PROMOTE_COMMANDS = {"promover", "promote"}
CANCEL_COMMANDS = {"cancelar", "cancel", "cancela"}
QUESTION_LABEL = "pergunta"
QUESTION_INSTRUCTION = (
    "Responda apenas com a resposta, em portugues, sem alterar arquivos "
    "e sem abrir pull request. Pergunta: "
)
REPO_PATTERN = re.compile(r"^[\w.-]+/[\w.-]+$")
COMMAND_PATTERN = re.compile(r"^[a-z0-9_-]+$")
ISSUE_REF_PATTERN = re.compile(r"^#?(\d+)$")
SELECTION_PATTERN = re.compile(r"^\s*(\d{1,3})\s*$")

READ_COMMANDS = {
    "status": "issues",
    "st": "issues",
    "resumo": "issues",
    "issues": "issues",
    "listar": "issues",
    "prs": "pulls",
    "pulls": "pulls",
}

PR_COMMENT_PERMISSIONS = (
    "O token do GitHub precisa de Pull requests: read (para listar PRs) e "
    "Issues: write (para comentar no PR), ou do escopo classico 'repo'."
)

PROMOTE_HEAD = "staging"
PROMOTE_BASE = "main"
PROMOTE_TITLE = "Produção: staging → main"
PROMOTE_PERMISSIONS = (
    "O token do GitHub precisa de Pull requests: write para abrir o PR "
    "staging → main."
)

HELP_TEXT = (
    "🤖 opencode • Central de Ajuda\n"
    "\n"
    "Transforme mensagens em tarefas no GitHub sem sair do Telegram. 🚀\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "🚀 COMEÇO RÁPIDO\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• Envie uma mensagem para criar uma issue; o bot pergunta o repositório.\n"
    "• Responda a uma mensagem para anexar o contexto à tarefa.\n"
    "• Exemplo: /opencode corrigir o botão de login\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "📁 REPOSITÓRIOS\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• /opencode <tarefa> — repositório opencode\n"
    "• /licitaradar <tarefa>\n"
    "• /aijudi <tarefa>\n"
    "• /repos — lista os repositórios disponíveis (numerados)\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "📌 TAREFAS E ISSUES\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• /issue [repo] <tarefa> — cria uma issue escolhendo o repositório\n"
    "• /fechar [repo] <número> [comentário] — encerra uma issue\n"
    "• /status [repo] — resumo de issues e PRs abertos\n"
    "• /issues [repo] — lista as issues abertas\n"
    "• /prs [repo] — lista os PRs abertos\n"
    "• /pr [repo] [número] [instrução] — comenta em um PR aberto\n"
    "• /pergunta [repo] <pergunta> — o opencode responde sem abrir PR\n"
    "• /promover [repo] — abre PR staging → main (sem merge automático)\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "⚙️ UTILITÁRIOS\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• /cancelar — cancela o fluxo /pr em andamento\n"
    "• /ping — verifica se o bot está no ar\n"
    "• /ajuda, /help ou /start — mostra esta mensagem\n"
    "\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "💡 DICAS\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "• A primeira linha vira o título da issue; o restante vira o corpo.\n"
    "• O [repo] é opcional: sem ele, o bot pergunta qual usar.\n"
    "• Sem repositório, responda só com o número da lista (ex.: 1).\n"
    "• No /pr, escolha o repositório, depois o PR e por fim envie a instrução.\n"
    "• Comandos desconhecidos não criam issues por engano.\n"
    "\n"
    "É só mandar sua tarefa. ✨"
)

MAX_MESSAGE_LENGTH = 4096
SEEN_UPDATES_MAX = 1000
SEEN_UPDATES_TTL = 24 * 60 * 60
RATE_LIMIT = 20
RATE_WINDOW = 60

PENDING_REPO_TTL = 10 * 60

_seen_updates: dict[int, float] = {}
_rate_events: dict[int, list[float]] = {}
_pending_repos: dict[int, dict] = {}
_state_lock = threading.Lock()


def remember_pending(
    user_id: int | None,
    text: str,
    reply_text: str,
    message_id: int | None,
    now: float | None = None,
) -> list[str]:
    """Guarda a tarefa original aguardando a escolha numerica do repositorio."""
    choices = list(REPOS.values())
    if user_id is None:
        return choices
    now = now or time.time()
    with _state_lock:
        _pending_repos[user_id] = {
            "flow": "task",
            "text": text,
            "reply_text": reply_text or "",
            "message_id": message_id,
            "choices": choices,
            "ts": now,
        }
    return choices


def remember_pr_flow(
    user_id: int | None,
    stage: str,
    choices: list | None = None,
    repo: str | None = None,
    pulls: list[dict] | None = None,
    number: int | None = None,
    url: str | None = None,
    now: float | None = None,
) -> None:
    """Guarda o estado do fluxo guiado do /pr (repo -> PR -> instrucao)."""
    if user_id is None:
        return
    now = now or time.time()
    with _state_lock:
        _pending_repos[user_id] = {
            "flow": "pr",
            "stage": stage,
            "choices": list(choices or []),
            "repo": repo,
            "pulls": list(pulls or []),
            "number": number,
            "url": url,
            "ts": now,
        }


def get_pending(user_id: int | None, now: float | None = None) -> dict | None:
    if user_id is None:
        return None
    now = now or time.time()
    with _state_lock:
        pending = _pending_repos.get(user_id)
        if not pending:
            return None
        if now - pending["ts"] > PENDING_REPO_TTL:
            _pending_repos.pop(user_id, None)
            return None
        return pending


def clear_pending(user_id: int | None) -> None:
    if user_id is None:
        return
    with _state_lock:
        _pending_repos.pop(user_id, None)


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


def parse_repo_prefix(args: str) -> tuple[str | None, str]:
    """Retorna (repo, resto) quando os args comecam com alias ou owner/repo.

    Quando nao ha repositorio explicito, retorna (None, args_original).
    """
    text = (args or "").strip()
    if not text:
        return None, ""
    first, _, rest = text.partition(" ")
    key = first.lower()
    if key in REPOS:
        return REPOS[key], rest.strip()
    if REPO_PATTERN.match(first):
        return first, rest.strip()
    return None, text


def resolve_repo(args: str, default: str | None = None) -> tuple[str, str]:
    """Resolve o repo a partir de um alias ou de owner/repo no inicio dos args."""
    default = default or GITHUB_REPO
    repo, rest = parse_repo_prefix(args)
    if repo is None:
        return default, (args or "").strip()
    return repo, rest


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
    lines = ["Repositorios disponiveis:", ""]
    for index, (alias, repo) in enumerate(REPOS.items(), 1):
        lines.append(f"{index}) {alias} -> {repo}")
    lines.append("")
    lines.append("Quando o repositorio nao for informado, escolha pelo numero.")
    return "\n".join(lines)


def format_repo_menu(choices: list[str] | None = None) -> str:
    """Monta a lista numerada usada na selecao do repositorio."""
    choices = list(choices or REPOS.values())
    lines = ["Escolha o repositorio respondendo com o numero:", ""]
    for index, repo in enumerate(choices, 1):
        alias = ALIAS_BY_REPO.get(repo)
        label = f"{alias} ({repo})" if alias else repo
        lines.append(f"{index}) {label}")
    return "\n".join(lines)


def is_repo_selection(text: str) -> bool:
    return bool(SELECTION_PATTERN.match(text or ""))


def parse_selection(text: str, choices: list):
    """Converte a resposta numerica no item correspondente da lista."""
    match = SELECTION_PATTERN.match(text or "")
    if not match:
        return None
    index = int(match.group(1))
    if 1 <= index <= len(choices):
        return choices[index - 1]
    return None


def parse_repo_selection(text: str, choices: list[str]) -> str | None:
    """Converte a resposta numerica no repositorio correspondente."""
    return parse_selection(text, choices)


def short_title(title: str, limit: int = 60) -> str:
    text = " ".join((title or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def format_pr_menu(repo: str, pulls: list[dict]) -> str:
    """Monta a lista numerada de PRs abertos para a escolha do usuario."""
    lines = [f"PRs abertos em {repo}. Escolha respondendo com o numero:", ""]
    for index, pr in enumerate(pulls, 1):
        number = pr.get("number")
        title = short_title(pr.get("title"))
        branch = (pr.get("head") or {}).get("ref") or "?"
        lines.append(f"{index}) #{number} {title} (branch: {branch})")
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


def _http_error_detail(exc: urllib.error.HTTPError, limit: int = 300) -> str:
    """Le o corpo do erro HTTP sem falhar quando a resposta nao foi anexada."""
    try:
        return exc.read().decode(errors="replace")[:limit]
    except Exception:  # noqa: BLE001
        return ""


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


def comment_on_pr(repo: str, number: int, instruction: str, headers: dict) -> dict:
    """Comenta no PR com o comando que faz o opencode continuar a tarefa."""
    return _post_json(
        f"{GITHUB_API}/repos/{repo}/issues/{number}/comments",
        {"body": f"/opencode {instruction}"},
        headers,
    )


def format_pr_comment_error(
    repo: str, number: int, url: str, status: int | None = None
) -> str:
    """Aviso claro quando o comentario no PR falha, com o motivo e o link."""
    if status == 403:
        reason = "permissao negada pelo GitHub (HTTP 403)."
    elif status == 404:
        reason = "PR nao encontrado ou fechado (HTTP 404)."
    elif status:
        reason = f"falha do GitHub (HTTP {status})."
    else:
        reason = "erro inesperado ao falar com o GitHub."
    lines = [f"Nao foi possivel comentar no PR #{number} de {repo}: {reason}"]
    if url:
        lines.append(url)
    lines.append(PR_COMMENT_PERMISSIONS)
    return "\n".join(lines)


def find_open_promotion_pr(pulls: list[dict]) -> dict | None:
    """Retorna o PR aberto de staging para main, se ja existir."""
    for pr in pulls:
        head = str((pr.get("head") or {}).get("ref") or "")
        base = str((pr.get("base") or {}).get("ref") or "")
        if head == PROMOTE_HEAD and base == PROMOTE_BASE:
            return pr
    return None


def staging_has_changes(repo: str, headers: dict) -> bool:
    """Indica se staging tem commits que ainda nao estao em main."""
    data = _get_json(
        f"{GITHUB_API}/repos/{repo}/compare/{PROMOTE_BASE}...{PROMOTE_HEAD}",
        headers,
    )
    if not isinstance(data, dict):
        return True
    if str(data.get("status") or "") == "identical":
        return False
    ahead_by = data.get("ahead_by")
    if ahead_by is None:
        return True
    return ahead_by > 0


def create_promotion_pr(repo: str, headers: dict) -> dict:
    """Abre o PR de producao sem fazer merge automatico."""
    return _post_json(
        f"{GITHUB_API}/repos/{repo}/pulls",
        {
            "title": PROMOTE_TITLE,
            "head": PROMOTE_HEAD,
            "base": PROMOTE_BASE,
            "body": (
                "Promocao de staging para main criada pelo bot do Telegram.\n\n"
                "Sem merge automatico: a revisao e o merge sao manuais."
            ),
        },
        headers,
    )


def promote_staging_to_main(repo: str, headers: dict) -> dict:
    """Abre (ou reaproveita) o PR staging -> main no repositorio informado."""
    pulls = fetch_repo_items(repo, "pulls", headers)
    existing = find_open_promotion_pr(pulls)
    if existing is not None:
        number = existing.get("number")
        url = existing.get("html_url") or f"{GITHUB_WEB}/{repo}/pull/{number}"
        return {"status": "existing", "number": number, "pr": url}
    if not staging_has_changes(repo, headers):
        return {"status": "no_changes"}
    pr = create_promotion_pr(repo, headers)
    number = pr.get("number")
    url = pr.get("html_url") or f"{GITHUB_WEB}/{repo}/pull/{number}"
    return {"status": "created", "number": number, "pr": url}


def format_promotion_error(repo: str, status: int | None = None) -> str:
    """Aviso claro quando nao e possivel abrir o PR de producao."""
    if status == 403:
        reason = "permissao negada pelo GitHub (HTTP 403)."
    elif status == 404:
        reason = "repositorio ou branch nao encontrado (HTTP 404)."
    elif status == 422:
        reason = (
            "o GitHub recusou o PR (HTTP 422); verifique se staging e main "
            "existem e se ha diferencas."
        )
    elif status:
        reason = f"falha do GitHub (HTTP {status})."
    else:
        reason = "erro inesperado ao falar com o GitHub."
    return (
        f"Nao foi possivel promover {repo}: {reason}\n"
        f"{PROMOTE_PERMISSIONS}"
    )


_HTML_ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}
_CODE_BLOCK = re.compile(r"```[^\n]*\n?(.*?)```", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_HEADER = re.compile(r"^#{1,6}\s*(.+?)\s*$", re.M)
_BOLD = re.compile(r"(\*\*|__)(.+?)\1", re.S)
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", re.S)
_STRIKE = re.compile(r"~~(.+?)~~", re.S)
_LINK = re.compile(r"\[([^\]]+)\]\(((?:https?://|/)[^)\s]+)\)")
_BULLET = re.compile(r"^[\t ]*[-*+]\s+", re.M)


def escape_html(text: str) -> str:
    """Escapa os caracteres que o parse_mode HTML do Telegram interpreta."""
    text = text or ""
    for char, entity in _HTML_ESCAPES.items():
        text = text.replace(char, entity)
    return text


def markdown_to_telegram_html(text: str) -> str:
    """Converte Markdown do GitHub na sintaxe HTML aceita pelo Telegram.

    O Telegram nao entende o Markdown do GitHub (## titulos, **negrito**, etc.),
    por isso a resposta do /pergunta era entregue com os marcadores literais.
    """
    text = text or ""
    tokens: list[str] = []

    def stash(html: str) -> str:
        tokens.append(html)
        return f"\x00{len(tokens) - 1}\x00"

    def code_block(match: re.Match) -> str:
        code = match.group(1).rstrip("\n")
        return stash(f"<pre>{escape_html(code)}</pre>")

    def link(match: re.Match) -> str:
        label, url = match.group(1), match.group(2)
        # O rodape do opencode usa links relativos ("/dono/repo/actions/runs/...").
        # O Telegram so aceita URLs absolutas, entao completamos com o site do GitHub.
        if url.startswith("/"):
            url = f"{GITHUB_WEB}{url}"
        return f'<a href="{url}">{label}</a>'

    text = _CODE_BLOCK.sub(code_block, text)
    text = _INLINE_CODE.sub(lambda m: stash(f"<code>{escape_html(m.group(1))}</code>"), text)
    text = escape_html(text)

    text = _HEADER.sub(r"<b>\1</b>", text)
    text = _BOLD.sub(r"<b>\2</b>", text)
    text = _STRIKE.sub(r"<s>\1</s>", text)
    text = _ITALIC.sub(r"<i>\1</i>", text)
    text = _LINK.sub(link, text)
    text = _BULLET.sub("• ", text)

    for index, html in enumerate(tokens):
        text = text.replace(f"\x00{index}\x00", html)
    return text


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


def telegram_payload(
    chat_id: int, text: str, reply_to: int | None = None, parse_mode: str | None = None
) -> dict:
    payload: dict = {"chat_id": chat_id, "text": text}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if "https://" in text or "http://" in text:
        payload["disable_web_page_preview"] = True
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    return payload


TELEGRAM_SEND_ATTEMPTS = 3
TELEGRAM_RETRY_DELAYS = (0.5, 1.5)


def is_transient_telegram_error(exc: BaseException) -> bool:
    """Indica se o erro de envio pode ser resolvido com uma nova tentativa."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, (ConnectionResetError, TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError):
        return True
    return False


def _send_telegram_chunk(url: str, payload: dict) -> None:
    for attempt in range(1, TELEGRAM_SEND_ATTEMPTS + 1):
        try:
            _post_json(url, payload)
        except Exception as exc:  # noqa: BLE001
            if not is_transient_telegram_error(exc):
                print(f"telegram: erro definitivo ao enviar mensagem: {exc}", flush=True)
                raise
            if attempt >= TELEGRAM_SEND_ATTEMPTS:
                print(
                    f"telegram: desistiu apos {TELEGRAM_SEND_ATTEMPTS} tentativas: {exc}",
                    flush=True,
                )
                raise
            delay = TELEGRAM_RETRY_DELAYS[attempt - 1]
            print(
                f"telegram: falha ao enviar mensagem "
                f"(tentativa {attempt}/{TELEGRAM_SEND_ATTEMPTS}), retry em {delay}s: {exc}",
                flush=True,
            )
            time.sleep(delay)
        else:
            print(f"telegram: mensagem enviada na tentativa {attempt}", flush=True)
            return


def send_message(
    bot_token: str,
    chat_id: int,
    text: str,
    reply_to: int | None = None,
    parse_mode: str | None = None,
) -> None:
    for chunk in split_message(text):
        body = markdown_to_telegram_html(chunk) if parse_mode == "HTML" else chunk
        _send_telegram_chunk(
            f"{TELEGRAM_API}/bot{bot_token}/sendMessage",
            telegram_payload(chat_id, body, reply_to, parse_mode),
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
    "pulls": format_pulls,
}


def _github_error_message(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"Erro ao consultar o GitHub: HTTP {exc.code}. Verifique o GITHUB_TOKEN."
    return "Erro inesperado ao consultar o GitHub."


_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_WORKING_TEXT = {"working", "working on it", "processando", "em andamento"}
FAILED_RUN_CONCLUSIONS = {"failure", "timed_out", "action_required"}
FAILED_DEPLOY_STATES = {"failure", "error"}
_VC_MARKER = re.compile(r"\[vc\]:\s*#\S+")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HTML_BREAK = re.compile(r"<br\s*/?>", re.I)
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_EXTRA_BLANK_LINES = re.compile(r"\n{3,}")

# Bots de deploy/CI comentam no PR e nao devem ser confundidos com o resumo
# do opencode. O comentario do Vercel, por exemplo, traz um marcador oculto
# ([vc]: #...) e HTML cru, que apareciam como caracteres estranhos.
NOISE_BOT_LOGINS = {
    "vercel",
    "vercel[bot]",
    "dependabot",
    "dependabot[bot]",
    "renovate",
    "renovate[bot]",
}
OPENCODE_BOT_LOGINS = {"opencode-agent[bot]", "opencode[bot]", "github-actions[bot]"}


def strip_markdown_links(text: str) -> str:
    """Troca [texto](url) por texto, para comparar o conteudo real da mensagem."""
    return _MARKDOWN_LINK.sub(r"\1", text or "").strip()


def comment_author_login(comment: dict) -> str:
    """Login de quem publicou o comentario, em minusculas."""
    user = comment.get("user") or {}
    return str(user.get("login") or "").strip().lower()


def is_noise_comment(comment: dict) -> bool:
    """Detecta comentarios automaticos (deploy, CI) que nao sao o resumo."""
    body = str(comment.get("body") or "")
    if _VC_MARKER.search(body) or "vercel.com/api/www/avatar" in body:
        return True
    login = comment_author_login(comment)
    if login in NOISE_BOT_LOGINS:
        return True
    is_bot = str((comment.get("user") or {}).get("type") or "").strip().lower() == "bot"
    return is_bot and login not in OPENCODE_BOT_LOGINS


def clean_summary_body(body: str) -> str:
    """Remove metadados e HTML que o Telegram nao renderiza bem."""
    text = body or ""
    text = _VC_MARKER.sub("", text)
    text = _HTML_COMMENT.sub("", text)
    text = _HTML_BREAK.sub("\n", text)
    text = _HTML_TAG.sub("", text)
    text = _EXTRA_BLANK_LINES.sub("\n\n", text)
    return text.strip()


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


_ISSUE_HTML_URL = re.compile(
    r"^https?://github\.com/([^/]+/[^/]+)/(?:issues|pull)/(\d+)"
)


def question_issue_ref(payload: dict) -> tuple[str, int] | None:
    """Descobre repo e numero da issue de pergunta a partir do payload do webhook."""
    issue = payload.get("issue") or {}
    if not is_question_issue(issue):
        return None
    repo = (payload.get("repository") or {}).get("full_name")
    number = issue.get("number")
    if not repo or not isinstance(number, int):
        match = _ISSUE_HTML_URL.match(str(issue.get("html_url") or ""))
        if match:
            repo = repo or match.group(1)
            if not isinstance(number, int):
                number = int(match.group(2))
    if not repo or not isinstance(number, int):
        return None
    return str(repo), number


def close_question_issue(payload: dict) -> bool:
    """Encerra a issue de /pergunta depois que a resposta foi entregue."""
    ref = question_issue_ref(payload)
    if ref is None:
        return False
    headers = github_headers()
    if not headers:
        return False
    repo, number = ref
    try:
        _patch_json(
            f"{GITHUB_API}/repos/{repo}/issues/{number}",
            {"state": "closed"},
            headers,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"github: falha ao encerrar issue de pergunta: {exc}", flush=True)
        return False
    print(f"github: issue de pergunta encerrada {repo}#{number}", flush=True)
    return True


def is_opencode_workflow(run: dict) -> bool:
    """Garante que so avisamos falhas do fluxo do opencode."""
    name = str(run.get("name") or "").strip().lower()
    return "opencode" in name


def format_workflow_failure(run: dict) -> str:
    """Monta o aviso enviado ao Telegram quando o fluxo do opencode falha."""
    name = str(run.get("name") or "opencode").strip()
    title = str(run.get("display_title") or "").strip()
    url = str(run.get("html_url") or "").strip()
    lines = [f'⚠️ O fluxo "{name}" falhou.']
    if title:
        lines.append(title)
    if url:
        lines.append(url)
    return "\n".join(lines)


def format_deploy_failure(payload: dict) -> str | None:
    """Aviso enviado ao Telegram quando um deploy falha."""
    status = payload.get("deployment_status") or {}
    state = str(status.get("state") or "").strip().lower()
    if state not in FAILED_DEPLOY_STATES:
        return None
    deployment = payload.get("deployment") or {}
    ref = str(deployment.get("ref") or "").strip() or "desconhecida"
    environment = str(deployment.get("environment") or "").strip()
    description = str(status.get("description") or "").strip()
    url = str(
        status.get("target_url")
        or status.get("environment_url")
        or status.get("log_url")
        or ""
    ).strip()
    lines = [f'⚠️ O deploy da ref "{ref}" falhou.']
    if environment:
        lines.append(f"Ambiente: {environment}")
    if description:
        lines.append(description)
    if url:
        lines.append(url)
    return "\n".join(lines)


def event_dedupe_comment(event: str, payload: dict) -> dict:
    """Chave usada para nao reenviar o mesmo aviso de deploy."""
    if event == "deployment_status":
        deployment = payload.get("deployment") or {}
        status = payload.get("deployment_status") or {}
        return {
            "id": deployment.get("id"),
            "body": f"{status.get('id')}:{status.get('state')}",
        }
    return payload.get("comment") or {}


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


def format_pr_opened(pr: dict) -> str:
    """Mensagem de PR aberto, incluindo o resumo quando vier no corpo do PR."""
    lines = [f"PR aberto: {pr.get('title', '')}", str(pr.get("html_url", ""))]
    summary = clean_summary_body(pr.get("body") or "")
    if summary:
        lines += ["", "Resumo do que foi feito:", summary]
    return "\n".join(lines)


def format_pr_summary(issue: dict, body: str) -> str:
    """Mensagem com o resumo que o opencode comentou no PR."""
    title = issue.get("title", "")
    url = issue.get("html_url", "")
    message = f'Resumo do PR "{title}":\n\n{clean_summary_body(body)}'
    if url:
        message += f"\n\n{url}"
    return message


def github_event_message(event: str, payload: dict) -> str | None:
    """Monta a mensagem para o Telegram a partir de um evento do GitHub."""
    if event == "pull_request":
        pr = payload.get("pull_request") or {}
        action = payload.get("action")
        if action == "opened":
            return format_pr_opened(pr)
        if action == "closed" and pr.get("merged"):
            return f"PR mergeado: {pr.get('title', '')}\n{pr.get('html_url', '')}"
        return None

    if event == "issue_comment":
        # O opencode publica "Working..." e depois edita o mesmo comentario
        # com a resposta final; por isso os eventos "edited" tambem importam.
        if payload.get("action") not in {"created", "edited"}:
            return None
        issue = payload.get("issue") or {}
        comment = payload.get("comment") or {}
        body = (comment.get("body") or "").strip()
        if not body or body.startswith("/opencode") or body.startswith("/oc"):
            return None
        if is_working_placeholder(body):
            return None
        if is_question_issue(issue):
            title = issue.get("title", "")
            return f"Resposta do opencode para \"{title}\":\n\n{body}"
        # O resumo da implementacao e publicado como comentario no PR aberto.
        # Comentarios de bots de deploy/CI (ex.: Vercel) nao sao esse resumo.
        if "pull_request" in issue:
            if is_noise_comment(comment):
                return None
            return format_pr_summary(issue, body)
        return None

    if event == "workflow_run":
        # Avisa o usuario quando o fluxo do opencode falha, em vez de deixar
        # a tarefa terminar em silencio sem PR nem resposta.
        if payload.get("action") != "completed":
            return None
        run = payload.get("workflow_run") or {}
        if not is_opencode_workflow(run):
            return None
        if str(run.get("conclusion") or "") not in FAILED_RUN_CONCLUSIONS:
            return None
        return format_workflow_failure(run)

    if event == "deployment_status":
        return format_deploy_failure(payload)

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

    def request_repo_selection() -> dict:
        choices = remember_pending(user_id, text, ctx["reply_text"], ctx["message_id"])
        notify(format_repo_menu(choices), ctx["message_id"])
        return {"ok": True, "stage": "choose_repo"}

    def request_pr_repo_selection() -> dict:
        clear_pending(user_id)
        choices = list(REPOS.values())
        remember_pr_flow(user_id, "repo", choices=choices)
        notify(format_repo_menu(choices), ctx["message_id"])
        return {"ok": True, "stage": "choose_repo", "command": "pr"}

    def fetch_open_prs(repo: str) -> list[dict] | None:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return None
        try:
            return fetch_repo_items(repo, "pulls", headers)
        except Exception as exc:  # noqa: BLE001
            print(f"github: falha ao listar PRs {exc}", flush=True)
            notify(_github_error_message(exc))
            return None

    def show_pr_menu(repo: str, pulls: list[dict]) -> dict:
        remember_pr_flow(user_id, "pr", repo=repo, pulls=pulls)
        notify(format_pr_menu(repo, pulls), ctx["message_id"])
        return {"ok": True, "stage": "choose_pr", "repo": repo}

    def ask_pr_instruction(repo: str, pr: dict) -> dict:
        number = pr.get("number")
        url = pr.get("html_url") or f"{GITHUB_WEB}/{repo}/pull/{number}"
        remember_pr_flow(user_id, "instruction", repo=repo, number=number, url=url)
        notify(
            f"PR #{number} escolhido em {repo}.\n"
            "Envie a instrucao na proxima mensagem. Use /cancelar para desistir.",
            ctx["message_id"],
        )
        return {
            "ok": True,
            "stage": "choose_instruction",
            "repo": repo,
            "pr": url,
        }

    def submit_pr_comment(repo: str, number: int, instruction: str, url: str) -> dict:
        clear_pending(user_id)
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        try:
            comment_on_pr(repo, number, instruction, headers)
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
            print(f"github: HTTP {exc.code} {detail}", flush=True)
            notify(format_pr_comment_error(repo, number, url, exc.code))
            return {"ok": False, "stage": "github", "status": exc.code}
        except Exception as exc:  # noqa: BLE001
            print(f"github: falha ao comentar no PR {exc}", flush=True)
            notify(format_pr_comment_error(repo, number, url))
            return {"ok": False, "stage": "github"}
        notify(
            f"Comentario enviado no PR #{number} de {repo}.\n{url}",
            ctx["message_id"],
        )
        return {"ok": True, "command": "pr", "repo": repo, "pr": url}

    def list_prs_for(repo: str) -> dict:
        pulls = fetch_open_prs(repo)
        if pulls is None:
            return {"ok": False, "stage": "github"}
        if not pulls:
            clear_pending(user_id)
            notify(f"Nenhum PR aberto em {repo}. Fluxo encerrado; nada foi comentado.")
            return {"ok": True, "stage": "no_prs", "repo": repo}
        return show_pr_menu(repo, pulls)

    def handle_pr_flow(pending: dict) -> dict:
        stage = pending.get("stage")
        if stage == "repo":
            chosen = parse_selection(
                text, pending.get("choices") or list(REPOS.values())
            )
            if chosen is None:
                clear_pending(user_id)
                notify("Numero invalido. Fluxo /pr cancelado; nada foi comentado.")
                return {"ok": False, "stage": "cancelled"}
            return list_prs_for(chosen)
        if stage == "pr":
            pr = parse_selection(text, pending.get("pulls") or [])
            if pr is None:
                clear_pending(user_id)
                notify("Numero invalido. Fluxo /pr cancelado; nada foi comentado.")
                return {"ok": False, "stage": "cancelled"}
            return ask_pr_instruction(pending.get("repo"), pr)
        if stage == "instruction":
            repo = pending.get("repo")
            number = pending.get("number")
            url = pending.get("url") or f"{GITHUB_WEB}/{repo}/pull/{number}"
            return submit_pr_comment(repo, number, text, url)
        clear_pending(user_id)
        notify("Fluxo /pr cancelado; nada foi comentado.")
        return {"ok": False, "stage": "cancelled"}

    if not claim_update(ctx["update_id"]):
        print(f"telegram: update duplicado update_id={ctx['update_id']}", flush=True)
        return {"ok": True, "duplicate": True}

    if rate_limited(user_id):
        print(f"telegram: limite de mensagens user_id={user_id}", flush=True)
        notify("Muitas mensagens em pouco tempo. Aguarde um minuto.")
        return {"ok": False, "stage": "rate_limit"}

    command, args = split_command(text)

    forced_repo = None
    pending = get_pending(user_id)
    if pending and pending.get("flow") == "pr":
        if command in CANCEL_COMMANDS:
            clear_pending(user_id)
            notify("Fluxo /pr cancelado; nada foi comentado.")
            return {"ok": True, "stage": "cancelled"}
        if command:
            clear_pending(user_id)
            pending = None
        else:
            return handle_pr_flow(pending)

    if pending:
        if is_repo_selection(text):
            chosen = parse_repo_selection(text, pending["choices"])
            if chosen is None:
                notify(
                    "Numero invalido.\n\n" + format_repo_menu(pending["choices"]),
                    ctx["message_id"],
                )
                return {"ok": True, "stage": "choose_repo"}
            clear_pending(user_id)
            forced_repo = chosen
            text = pending["text"]
            ctx["text"] = text
            ctx["reply_text"] = pending.get("reply_text", "")
            ctx["message_id"] = pending.get("message_id")
            command, args = split_command(text)
        else:
            clear_pending(user_id)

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

    if command in PR_COMMANDS:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        prefix_repo, rest = parse_repo_prefix(args)
        if prefix_repo is None:
            return request_pr_repo_selection()
        first, _, remainder = rest.partition(" ")
        match = ISSUE_REF_PATTERN.match(first)
        if match:
            number = int(match.group(1))
            instruction = remainder.strip()
            if instruction:
                url = f"{GITHUB_WEB}/{prefix_repo}/pull/{number}"
                return submit_pr_comment(prefix_repo, number, instruction, url)
            pulls = fetch_open_prs(prefix_repo)
            if pulls is None:
                return {"ok": False, "stage": "github"}
            pr = next((p for p in pulls if p.get("number") == number), None)
            if pr is None:
                clear_pending(user_id)
                notify(
                    f"PR #{number} nao esta entre os PRs abertos de {prefix_repo}. "
                    "Fluxo cancelado; nada foi comentado."
                )
                return {"ok": False, "stage": "cancelled"}
            return ask_pr_instruction(prefix_repo, pr)
        if rest:
            clear_pending(user_id)
            notify(
                "Numero do PR invalido. Use /pr <repo> <numero> <instrucao> "
                "ou /pr <repo> para listar os PRs abertos."
            )
            return {"ok": False, "stage": "invalid"}
        return list_prs_for(prefix_repo)

    if command in PROMOTE_COMMANDS:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        if forced_repo is not None:
            repo = forced_repo
        else:
            prefix_repo, _ = parse_repo_prefix(args)
            if prefix_repo is None:
                return request_repo_selection()
            repo = prefix_repo
        print(f"telegram: promocao aceita user_id={user_id} repo={repo}", flush=True)
        try:
            promotion = promote_staging_to_main(repo, headers)
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
            print(f"github: HTTP {exc.code} {detail}", flush=True)
            notify(format_promotion_error(repo, exc.code), ctx["message_id"])
            return {"ok": False, "stage": "github", "status": exc.code}
        except Exception as exc:  # noqa: BLE001
            print(f"github: falha {exc}", flush=True)
            notify(format_promotion_error(repo), ctx["message_id"])
            return {"ok": False, "stage": "github"}
        if promotion["status"] == "existing":
            notify(
                f"Ja existe um PR aberto de staging → main em {repo}:\n"
                f"{promotion['pr']}",
                ctx["message_id"],
            )
            return {
                "ok": True,
                "command": "promover",
                "repo": repo,
                "pr": promotion["pr"],
                "existing": True,
            }
        if promotion["status"] == "no_changes":
            notify(
                f"As branches staging e main de {repo} estao iguais; "
                "nao ha nada para promover.",
                ctx["message_id"],
            )
            return {
                "ok": True,
                "command": "promover",
                "repo": repo,
                "stage": "no_changes",
            }
        notify(
            f"PR de producao aberto em {repo}: {promotion['pr']}",
            ctx["message_id"],
        )
        return {
            "ok": True,
            "command": "promover",
            "repo": repo,
            "pr": promotion["pr"],
        }

    if command in READ_COMMANDS:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        prefix_repo, _ = parse_repo_prefix(args)
        if forced_repo is not None:
            repo = forced_repo
        elif prefix_repo is not None:
            repo = prefix_repo
        else:
            return request_repo_selection()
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
        repo, number, comment = parse_issue_ref(args, default=forced_repo or GITHUB_REPO)
        if number is None:
            notify(
                "Informe o numero da issue, por exemplo: "
                "/fechar 123 ou /fechar licitaradar 123."
            )
            return {"ok": False, "stage": "empty"}
        if forced_repo is not None:
            repo = forced_repo
        else:
            prefix_repo, _ = parse_repo_prefix(args)
            if prefix_repo is None:
                return request_repo_selection()
            repo = prefix_repo
        try:
            issue = close_issue(repo, number, headers, comment)
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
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
        prefix_repo, prefix_rest = parse_repo_prefix(args)
        if forced_repo is not None:
            repo, question = forced_repo, args
        elif prefix_repo is not None:
            repo, question = prefix_repo, prefix_rest
        else:
            repo, question = None, args
        if not question.strip():
            notify(
                "Envie a pergunta junto com o comando, por exemplo: "
                "/pergunta como funciona o webhook?"
            )
            return {"ok": False, "stage": "empty"}
        if repo is None:
            headers = github_headers()
            if not headers:
                notify("GITHUB_TOKEN nao configurado.")
                return {"ok": False, "stage": "config"}
            return request_repo_selection()
        if ctx["reply_text"]:
            question = f"{question}\n\nContexto (mensagem respondida):\n{ctx['reply_text']}"
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        print(f"telegram: pergunta aceita user_id={user_id} repo={repo}", flush=True)
        try:
            issue = create_question_issue(repo, question, headers)
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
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
        prefix_repo, prefix_rest = parse_repo_prefix(args)
        if prefix_repo is not None:
            repo, task = prefix_repo, prefix_rest
        elif forced_repo is not None:
            repo, task = forced_repo, args
        else:
            repo, task = None, args
    elif not command:
        repo, task = forced_repo, args
    elif COMMAND_PATTERN.match(command):
        notify(f"Comando desconhecido: /{command}\n\n{HELP_TEXT}")
        return {"ok": True, "unknown": command}
    else:
        repo, task = forced_repo, args

    if not task.strip():
        notify("Envie uma tarefa junto com o comando, por exemplo: /opencode corrigir o README.")
        return {"ok": False, "stage": "empty"}

    if repo is None:
        headers = github_headers()
        if not headers:
            notify("GITHUB_TOKEN nao configurado.")
            return {"ok": False, "stage": "config"}
        return request_repo_selection()

    if ctx["reply_text"]:
        task = f"{task}\n\nContexto (mensagem respondida):\n{ctx['reply_text']}"

    headers = github_headers()
    if not headers:
        notify("GITHUB_TOKEN nao configurado.")
        return {"ok": False, "stage": "config"}

    print(f"telegram: tarefa aceita user_id={user_id} repo={repo}", flush=True)
    try:
        issue = create_issue(repo, task, headers)
    except urllib.error.HTTPError as exc:
        detail = _http_error_detail(exc)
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
    if message and not should_forward_answer(event_dedupe_comment(event, payload)):
        print("github: resposta duplicada ignorada", flush=True)
        return {"ok": True, "duplicate": True}

    if message and bot_token and chat_id:
        try:
            send_message(bot_token, int(chat_id), message, parse_mode="HTML")
        except Exception as exc:  # noqa: BLE001
            print(f"telegram: falha ao notificar PR: {exc}", flush=True)

    if message and event == "issue_comment":
        close_question_issue(payload)

    return {"ok": True}
