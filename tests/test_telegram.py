import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.index as index
from api.index import HELP_TEXT, extract_task, is_help_command


def test_extract_task():
    update = {"message": {"from": {"id": 42}, "chat": {"id": 7}, "text": "  corrigir o README  "}}
    assert extract_task(update) == (42, 7, "corrigir o README")


def test_extract_task_empty():
    assert extract_task({}) == (None, None, "")


def test_is_help_command():
    assert is_help_command("/ajuda")
    assert is_help_command("  /ajuda  ")
    assert not is_help_command("/ajuda agora")
    assert not is_help_command("/opencode /ajuda")


def test_help_command_replies_without_creating_issue(monkeypatch):
    calls = []

    def fake_post_json(url, payload, headers=None):
        calls.append((url, payload, headers))
        return {}

    class FakeRequest:
        async def json(self):
            return {"message": {"from": {"id": 42}, "chat": {"id": 7}, "text": "/ajuda"}}

    monkeypatch.setattr(index, "_post_json", fake_post_json)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    result = asyncio.run(index.telegram_webhook(FakeRequest()))

    assert result == {"ok": True, "help": True}
    assert len(calls) == 1
    url, payload, _ = calls[0]
    assert "sendMessage" in url
    assert payload == {"chat_id": 7, "text": HELP_TEXT}
    assert all("github.com" not in url for url, _, _ in calls)

