import json
import os
import urllib.error
import urllib.request

from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI(title="opencode")

GITHUB_REPO = os.environ.get("GITHUB_REPO", "rogermyr/opencode")

REPOS = {
    "opencode": "rogermyr/opencode",
    "licitaradar-frontend": "rogermyr/licita-frontend-vercel",
    "licitaradar-backend": "rogermyr/licita_backend_vercel",
    "licitaradar-worker": "rogermyr/vercel_saas",
}

HELP_TEXT = (
    "Como usar o bot:\n"
    "- Envie uma tarefa para criar uma issue no repositorio padrao.\n"
    "- Use /opencode <tarefa> para o repositorio opencode.\n"
    "- Use /licitaradar-frontend <tarefa>, /licitaradar-backend <tarefa> "
    "ou /licitaradar-worker <tarefa> para os outros repositorios.\n"
    "- Envie /ajuda para ver esta mensagem."
)


def is_help_command(text: str) -> bool:
    return text.strip() == "/ajuda"


def parse_command(text: str) -> tuple[str, str]:
    """Retorna (repo, tarefa). Sem prefixo conhecido, usa o repo padrao."""
    first, _, rest = text.partition(" ")
    alias = first.removeprefix("/").lower()
    if alias in REPOS and rest.strip():
        return REPOS[alias], rest.strip()
    return GITHUB_REPO, text


def _post_json(url: str, payload: dict, headers: dict | None = None) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read() or b"{}")


def extract_task(update: dict) -> tuple[int | None, int | None, str]:
    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    return sender.get("id"), chat.get("id"), (message.get("text") or "").strip()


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
    if webhook_secret and x_telegram_bot_api_secret_token != webhook_secret:
        print("telegram: segredo do webhook invalido", flush=True)
        raise HTTPException(status_code=401, detail="invalid webhook secret")

    update = await request.json()
    user_id, chat_id, text = extract_task(update)

    allowed = os.environ.get("TELEGRAM_ALLOWED_USER_ID", "")
    if not allowed or str(user_id) != allowed or not text:
        print(f"telegram: ignorado user_id={user_id} texto={bool(text)}", flush=True)
        return {"ok": True}

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")

    def notify(text: str) -> None:
        if bot_token and chat_id:
            try:
                _post_json(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    {"chat_id": chat_id, "text": text},
                )
            except Exception as exc:  # noqa: BLE001
                print(f"telegram: falha ao responder: {exc}", flush=True)

    if is_help_command(text):
        print(f"telegram: ajuda solicitada user_id={user_id}", flush=True)
        notify(HELP_TEXT)
        return {"ok": True, "help": True}

    print(f"telegram: tarefa aceita user_id={user_id}", flush=True)
    repo, task = parse_command(text.removeprefix("/opencode").strip() or text)
    github_token = os.environ["GITHUB_TOKEN"]
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
    }

    try:
        issue = _post_json(
            f"https://api.github.com/repos/{repo}/issues",
            {"title": task[:120], "body": f"Tarefa enviada pelo Telegram:\n\n{task}"},
            headers,
        )
        _post_json(
            f"https://api.github.com/repos/{repo}/issues/{issue['number']}/comments",
            {"body": f"/opencode {task}"},
            headers,
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        print(f"github: HTTP {exc.code} {detail}", flush=True)
        notify(f"Erro ao criar a issue no GitHub: HTTP {exc.code}. Verifique o GITHUB_TOKEN.")
        return {"ok": False, "stage": "github", "status": exc.code}
    except Exception as exc:  # noqa: BLE001
        print(f"github: falha {exc}", flush=True)
        notify("Erro inesperado ao falar com o GitHub.")
        return {"ok": False, "stage": "github"}

    notify(f"Tarefa recebida. Issue: {issue['html_url']}")
    return {"ok": True, "issue": issue["html_url"]}


@app.post("/api/github")
async def github_webhook(request: Request):
    import hashlib
    import hmac

    body = await request.body()
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    signature = request.headers.get("x-hub-signature-256", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=401, detail="invalid webhook signature")

    event = request.headers.get("x-github-event", "")
    payload = json.loads(body or b"{}")
    if event == "pull_request" and payload.get("action") == "opened":
        pr = payload.get("pull_request") or {}
        bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.environ.get("TELEGRAM_ALLOWED_USER_ID", "")
        if bot_token and chat_id:
            _post_json(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                {
                    "chat_id": chat_id,
                    "text": f"PR aberto: {pr.get('title', '')}\n{pr.get('html_url', '')}",
                },
            )
    return {"ok": True}
