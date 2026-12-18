import asyncio
import hashlib
import hmac
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import fastapi  # noqa: F401
except ModuleNotFoundError:  # permite rodar os testes sem as dependencias instaladas
    import types

    stub = types.ModuleType("fastapi")

    class HTTPException(Exception):
        def __init__(self, status_code: int = 500, detail=None):
            self.status_code = status_code
            self.detail = detail

    class FastAPI:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, *args, **kwargs):
            return lambda fn: fn

        def post(self, *args, **kwargs):
            return lambda fn: fn

    def Header(default=None, **kwargs):
        return default

    class Request:
        pass

    stub.FastAPI = FastAPI
    stub.Header = Header
    stub.HTTPException = HTTPException
    stub.Request = Request
    sys.modules["fastapi"] = stub

import api.index as index
from api.index import (
    HELP_TEXT,
    PR_COMMENT_PERMISSIONS,
    PROMOTE_PERMISSIONS,
    PROMOTE_TITLE,
    build_issue_payload,
    build_question_comment,
    build_question_payload,
    claim_update,
    extract_context,
    extract_task,
    find_open_promotion_pr,
    format_issues,
    format_pr_menu,
    format_promotion_error,
    format_pulls,
    format_repo_list,
    format_repo_menu,
    format_status,
    github_event_message,
    is_help_command,
    is_question_issue,
    is_repo_selection,
    is_working_placeholder,
    markdown_to_telegram_html,
    parse_command,
    parse_issue_ref,
    parse_repo_selection,
    rate_limited,
    refresh_edited_comment,
    remember_pr_flow,
    resolve_repo,
    should_forward_answer,
    split_command,
    split_message,
    telegram_payload,
)


class FakeRequest:
    def __init__(self, update):
        self._update = update

    async def json(self):
        return self._update


def build_update(text, update_id=None, message_id=None, reply_text=None):
    message = {"from": {"id": 42}, "chat": {"id": 7}, "text": text}
    if message_id is not None:
        message["message_id"] = message_id
    if reply_text is not None:
        message["reply_to_message"] = {"text": reply_text}
    update = {"message": message}
    if update_id is not None:
        update["update_id"] = update_id
    return update


def run_webhook(update, headers=None):
    request = FakeRequest(update)
    return asyncio.run(index.telegram_webhook(request, headers))


PULLS = [
    {
        "number": 12,
        "title": "Corrigir login",
        "html_url": "https://github.com/rogermyr/opencode/pull/12",
        "head": {"ref": "fix/login"},
    },
    {
        "number": 13,
        "title": "Ajustar o README",
        "html_url": "https://github.com/rogermyr/opencode/pull/13",
        "head": {"ref": "docs/readme"},
    },
]


class PureFunctionTests(unittest.TestCase):
    def test_extract_task(self):
        update = build_update("  corrigir o README  ")
        self.assertEqual(extract_task(update), (42, 7, "corrigir o README"))

    def test_extract_task_empty(self):
        self.assertEqual(extract_task({}), (None, None, ""))

    def test_extract_context_keeps_reply_and_ids(self):
        update = build_update("criar teste", update_id=10, message_id=20, reply_text="erro no login")
        ctx = extract_context(update)
        self.assertEqual(ctx["user_id"], 42)
        self.assertEqual(ctx["chat_id"], 7)
        self.assertEqual(ctx["text"], "criar teste")
        self.assertEqual(ctx["update_id"], 10)
        self.assertEqual(ctx["message_id"], 20)
        self.assertEqual(ctx["reply_text"], "erro no login")

    def test_split_command(self):
        self.assertEqual(split_command("/opencode corrigir"), ("opencode", "corrigir"))
        self.assertEqual(split_command("/Opencode@MeuBot corrigir"), ("opencode", "corrigir"))
        self.assertEqual(split_command("corrigir"), ("", "corrigir"))

    def test_help_text_has_friendly_layout(self):
        self.assertIn("Central de Ajuda", HELP_TEXT)
        self.assertIn("🚀", HELP_TEXT)
        self.assertIn("📁", HELP_TEXT)
        self.assertIn("/status", HELP_TEXT)
        self.assertIn("/pergunta", HELP_TEXT)
        self.assertLessEqual(len(HELP_TEXT), index.MAX_MESSAGE_LENGTH)

    def test_is_help_command(self):
        self.assertTrue(is_help_command("/ajuda"))
        self.assertTrue(is_help_command("  /ajuda  "))
        self.assertTrue(is_help_command("/help"))
        self.assertFalse(is_help_command("/ajuda agora"))
        self.assertFalse(is_help_command("/opencode /ajuda"))

    def test_parse_command(self):
        self.assertEqual(parse_command("/opencode corrigir"), (index.REPOS["opencode"], "corrigir"))
        self.assertEqual(parse_command("/licitaradar corrigir"), (index.REPOS["licitaradar"], "corrigir"))
        self.assertEqual(parse_command("/aijudi corrigir"), (index.REPOS["aijudi"], "corrigir"))
        self.assertEqual(parse_command("tarefa solta"), (index.GITHUB_REPO, "tarefa solta"))

    def test_resolve_repo(self):
        self.assertEqual(resolve_repo("licitaradar corrigir"), (index.REPOS["licitaradar"], "corrigir"))
        self.assertEqual(resolve_repo("aijudi corrigir"), (index.REPOS["aijudi"], "corrigir"))
        self.assertEqual(resolve_repo("outro/repo corrigir"), ("outro/repo", "corrigir"))
        self.assertEqual(resolve_repo("corrigir algo"), (index.GITHUB_REPO, "corrigir algo"))
        self.assertEqual(resolve_repo(""), (index.GITHUB_REPO, ""))

    def test_parse_issue_ref(self):
        repo, number, comment = parse_issue_ref("123")
        self.assertEqual((repo, number, comment), (index.GITHUB_REPO, 123, ""))
        self.assertEqual(parse_issue_ref("#45 corrigido"), (index.GITHUB_REPO, 45, "corrigido"))
        self.assertEqual(
            parse_issue_ref("licitaradar #7 duplicada"),
            (index.REPOS["licitaradar"], 7, "duplicada"),
        )
        self.assertEqual(
            parse_issue_ref("outro/repo 9"),
            ("outro/repo", 9, ""),
        )
        self.assertEqual(parse_issue_ref("sem numero"), (index.GITHUB_REPO, None, "sem numero"))

    def test_build_issue_payload_uses_first_line_as_title(self):
        payload = build_issue_payload("Corrigir login\nPassos para reproduzir\n- abrir app")
        self.assertEqual(payload["title"], "Corrigir login")
        self.assertIn("Passos para reproduzir", payload["body"])

    def test_build_issue_payload_single_line(self):
        payload = build_issue_payload("Corrigir README")
        self.assertEqual(payload["title"], "Corrigir README")
        self.assertIn("Corrigir README", payload["body"])

    def test_build_question_payload_marks_label_and_title(self):
        payload = build_question_payload("Como funciona o webhook?\nQuero detalhes")
        self.assertEqual(payload["title"], "Pergunta: Como funciona o webhook?")
        self.assertEqual(payload["labels"], [index.QUESTION_LABEL])
        self.assertIn("Quero detalhes", payload["body"])

    def test_build_question_comment_asks_without_pr(self):
        comment = build_question_comment("Como funciona o webhook?")
        self.assertTrue(comment["body"].startswith("/opencode "))
        self.assertIn("sem abrir pull request", comment["body"])
        self.assertIn("Como funciona o webhook?", comment["body"])

    def test_github_event_message_for_question_answer(self):
        payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"body": "A resposta e 42."},
        }
        self.assertEqual(
            github_event_message("issue_comment", payload),
            'Resposta do opencode para "Pergunta: Como?":\n\nA resposta e 42.',
        )

    def test_github_event_message_for_edited_question_answer(self):
        payload = {
            "action": "edited",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"body": "A resposta final e 42."},
        }
        self.assertEqual(
            github_event_message("issue_comment", payload),
            'Resposta do opencode para "Pergunta: Como?":\n\nA resposta final e 42.',
        )

    def test_github_event_message_ignores_working_placeholder(self):
        payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"body": "[Working...](https://github.com/r/r/actions/runs/1)"},
        }
        self.assertIsNone(github_event_message("issue_comment", payload))

    def test_working_placeholder_variants(self):
        for body in ["Working...", "Working…", "[Working...](https://x/1)", " working... ", "WORKING"]:
            self.assertTrue(is_working_placeholder(body), body)
        for body in ["A resposta e 42.", "Working with files is fine", ""]:
            if body:
                self.assertFalse(is_working_placeholder(body), body)

    def test_github_event_message_ignores_plain_working_placeholder(self):
        payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"body": "Working..."},
        }
        self.assertIsNone(github_event_message("issue_comment", payload))

    def test_question_issue_detected_by_title_without_label(self):
        self.assertTrue(is_question_issue({"title": "Pergunta: Como?", "labels": []}))
        self.assertFalse(is_question_issue({"title": "Corrigir login", "labels": []}))
        payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": []},
            "comment": {"body": "A resposta e 42."},
        }
        self.assertEqual(
            github_event_message("issue_comment", payload),
            'Resposta do opencode para "Pergunta: Como?":\n\nA resposta e 42.',
        )

    def test_refresh_edited_comment_uses_fresh_body_for_stale_payload(self):
        payload = {
            "action": "edited",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {
                "id": 1,
                "body": "Working...",
                "url": f"{index.GITHUB_API}/repos/r/r/issues/comments/1",
            },
        }
        env = {"GITHUB_TOKEN": "gh"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: {"body": "A resposta final e 42."}
        ):
            refreshed = refresh_edited_comment(payload)
        self.assertEqual(refreshed["comment"]["body"], "A resposta final e 42.")
        self.assertEqual(
            github_event_message("issue_comment", refreshed),
            'Resposta do opencode para "Pergunta: Como?":\n\nA resposta final e 42.',
        )

    def test_refresh_edited_comment_keeps_real_answer_without_fetch(self):
        payload = {
            "action": "edited",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"id": 1, "body": "A resposta e 42.", "url": "https://x/1"},
        }
        with mock.patch.object(index, "_get_json", lambda *a, **k: self.fail("nao deveria buscar")):
            self.assertIs(refresh_edited_comment(payload), payload)

    def test_should_forward_answer_deduplicates_same_body(self):
        index._sent_answers.clear()
        comment = {"id": 10, "body": "A resposta e 42."}
        self.assertTrue(should_forward_answer(comment, now=1000))
        self.assertFalse(should_forward_answer(comment, now=1001))
        changed = {"id": 10, "body": "A resposta final e 42."}
        self.assertTrue(should_forward_answer(changed, now=1002))
        self.assertTrue(should_forward_answer({"body": "sem id"}, now=1003))

    def test_github_event_message_ignores_deleted_comment(self):
        payload = {
            "action": "deleted",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"body": "A resposta e 42."},
        }
        self.assertIsNone(github_event_message("issue_comment", payload))

    def test_github_event_message_ignores_commands_and_other_issues(self):
        command_payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"body": "/opencode responder"},
        }
        self.assertIsNone(github_event_message("issue_comment", command_payload))
        other_payload = {
            "action": "created",
            "issue": {"title": "Issue normal", "labels": []},
            "comment": {"body": "oi"},
        }
        self.assertIsNone(github_event_message("issue_comment", other_payload))

    def test_github_event_message_for_pull_requests(self):
        opened = {"action": "opened", "pull_request": {"title": "PR", "html_url": "https://x/1"}}
        self.assertEqual(github_event_message("pull_request", opened), "PR aberto: PR\nhttps://x/1")
        merged = {
            "action": "closed",
            "pull_request": {"title": "PR", "html_url": "https://x/1", "merged": True},
        }
        self.assertEqual(github_event_message("pull_request", merged), "PR mergeado: PR\nhttps://x/1")

    def test_github_event_message_for_pr_opened_includes_body_summary(self):
        opened = {
            "action": "opened",
            "pull_request": {
                "title": "PR",
                "html_url": "https://x/1",
                "body": "Implementei o login e os testes.",
            },
        }
        message = github_event_message("pull_request", opened)
        self.assertIn("PR aberto: PR", message)
        self.assertIn("https://x/1", message)
        self.assertIn("Implementei o login e os testes.", message)

    def test_github_event_message_for_pr_summary_comment(self):
        payload = {
            "action": "created",
            "issue": {
                "title": "Corrigir login",
                "html_url": "https://x/2",
                "pull_request": {},
            },
            "comment": {"body": "Implementei o login e adicionei testes."},
        }
        message = github_event_message("issue_comment", payload)
        self.assertIn("Resumo do PR", message)
        self.assertIn("Corrigir login", message)
        self.assertIn("Implementei o login e adicionei testes.", message)
        self.assertIn("https://x/2", message)

    def test_github_event_message_for_edited_pr_summary_comment(self):
        payload = {
            "action": "edited",
            "issue": {
                "title": "Corrigir login",
                "html_url": "https://x/2",
                "pull_request": {},
            },
            "comment": {"body": "Resumo final da implementacao."},
        }
        self.assertEqual(
            github_event_message("issue_comment", payload),
            'Resumo do PR "Corrigir login":\n\nResumo final da implementacao.\n\nhttps://x/2',
        )

    def test_github_event_message_ignores_pr_placeholder_and_commands(self):
        base = {
            "action": "created",
            "issue": {"title": "Corrigir login", "html_url": "https://x/2", "pull_request": {}},
        }
        placeholder = {**base, "comment": {"body": "Working..."}}
        self.assertIsNone(github_event_message("issue_comment", placeholder))
        command = {**base, "comment": {"body": "/opencode continuar"}}
        self.assertIsNone(github_event_message("issue_comment", command))

    def test_github_event_message_ignores_vercel_deploy_comment(self):
        payload = {
            "action": "created",
            "issue": {
                "title": "Unified palette; tests, build, lint pass.",
                "html_url": "https://github.com/r/r/pull/31",
                "pull_request": {},
            },
            "comment": {
                "id": 12,
                "user": {"login": "vercel[bot]", "type": "Bot"},
                "body": (
                    "[vc]: #Dz7PHboKbVd8Hg+MLVtboUDHbgViijLSjRWeBT1T0RU=:eyJpc01vbm9yZXBvIjp0\n"
                    "The latest updates on your projects.\n"
                    '<a href="https://vercel.com/r/r"><sup><img src="https://x/a.png" /></sup></a>'
                ),
            },
        }
        self.assertIsNone(github_event_message("issue_comment", payload))

    def test_github_event_message_filters_vercel_marker_even_without_author(self):
        payload = {
            "action": "created",
            "issue": {"title": "PR", "html_url": "https://x/2", "pull_request": {}},
            "comment": {"body": "[vc]: #abc123\nDeploy concluido."},
        }
        self.assertIsNone(github_event_message("issue_comment", payload))

    def test_github_event_message_keeps_opencode_agent_summary(self):
        payload = {
            "action": "created",
            "issue": {"title": "Corrigir login", "html_url": "https://x/2", "pull_request": {}},
            "comment": {
                "id": 13,
                "user": {"login": "opencode-agent[bot]", "type": "Bot"},
                "body": "Implementei o login e adicionei testes.",
            },
        }
        message = github_event_message("issue_comment", payload)
        self.assertIn("Implementei o login e adicionei testes.", message)

    def test_github_event_message_strips_html_from_pr_summary(self):
        payload = {
            "action": "created",
            "issue": {"title": "Corrigir login", "html_url": "https://x/2", "pull_request": {}},
            "comment": {
                "id": 14,
                "user": {"login": "rogermyr", "type": "User"},
                "body": 'Implementei o login.<br><a href="https://x/1">veja aqui</a>',
            },
        }
        message = github_event_message("issue_comment", payload)
        self.assertIn("Implementei o login.", message)
        self.assertIn("veja aqui", message)
        self.assertNotIn("<a href", message)

    def test_github_event_message_for_failed_workflow_run(self):
        payload = {
            "action": "completed",
            "workflow_run": {
                "name": "opencode",
                "conclusion": "failure",
                "display_title": "Corrigir login",
                "html_url": "https://github.com/r/r/actions/runs/1",
            },
        }
        message = github_event_message("workflow_run", payload)
        self.assertIn("falhou", message)
        self.assertIn("Corrigir login", message)
        self.assertIn("actions/runs/1", message)

    def test_github_event_message_ignores_successful_or_foreign_workflow(self):
        base = {
            "name": "opencode",
            "conclusion": "success",
            "html_url": "https://x/1",
        }
        self.assertIsNone(
            github_event_message(
                "workflow_run", {"action": "completed", "workflow_run": base}
            )
        )
        self.assertIsNone(
            github_event_message(
                "workflow_run",
                {
                    "action": "completed",
                    "workflow_run": {
                        "name": "deploy",
                        "conclusion": "failure",
                        "html_url": "https://x/1",
                    },
                },
            )
        )
        self.assertIsNone(
            github_event_message(
                "workflow_run",
                {
                    "action": "requested",
                    "workflow_run": {
                        "name": "opencode",
                        "conclusion": "failure",
                    },
                },
            )
        )

    def test_format_deploy_failure_for_telegram(self):
        payload = {
            "deployment": {"ref": "opencode/issue46-20261212001053", "environment": "Preview"},
            "deployment_status": {
                "state": "error",
                "description": "Deploy error",
                "target_url": "https://vercel.com/deploy/1",
            },
        }
        message = index.format_deploy_failure(payload)
        self.assertIn("falhou", message)
        self.assertIn("opencode/issue46-20261212001053", message)
        self.assertIn("Preview", message)
        self.assertIn("Deploy error", message)
        self.assertIn("https://vercel.com/deploy/1", message)
        self.assertIsNone(
            index.format_deploy_failure(
                {"deployment": {"ref": "main"}, "deployment_status": {"state": "success"}}
            )
        )

    def test_split_message_respects_limit(self):
        chunks = split_message("a" * 5000, limit=4096)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) <= 4096 for chunk in chunks))
        self.assertEqual("".join(chunks), "a" * 5000)

    def test_telegram_payload(self):
        self.assertEqual(telegram_payload(7, "oi"), {"chat_id": 7, "text": "oi"})
        with_url = telegram_payload(7, "veja https://example.com")
        self.assertTrue(with_url["disable_web_page_preview"])
        with_reply = telegram_payload(7, "oi", reply_to=99)
        self.assertEqual(with_reply["reply_to_message_id"], 99)
        with_mode = telegram_payload(7, "oi", parse_mode="HTML")
        self.assertEqual(with_mode["parse_mode"], "HTML")

    def test_markdown_to_telegram_html_renders_headers_and_bold(self):
        html = markdown_to_telegram_html("## Estrutura do projeto\n\nUse **FastAPI** para servir.")
        self.assertIn("<b>Estrutura do projeto</b>", html)
        self.assertIn("<b>FastAPI</b>", html)
        self.assertNotIn("##", html)
        self.assertNotIn("**", html)

    def test_markdown_to_telegram_html_escapes_and_keeps_code(self):
        html = markdown_to_telegram_html("Use `<tag>` e:\n\n```\nif a < b:\n    pass\n```")
        self.assertIn("<code>&lt;tag&gt;</code>", html)
        self.assertIn("<pre>", html)
        self.assertIn("if a &lt; b:", html)
        self.assertNotIn("<tag>", html)

    def test_markdown_to_telegram_html_converts_links_and_bullets(self):
        html = markdown_to_telegram_html("- veja [doc](https://example.com/a)\n- próximo")
        self.assertIn('<a href="https://example.com/a">doc</a>', html)
        self.assertIn("• veja", html)
        self.assertIn("• próximo", html)

    def test_markdown_to_telegram_html_converts_relative_links(self):
        html = markdown_to_telegram_html("[github run](/rogermyr/opencode/actions/runs/1)")
        self.assertIn(
            '<a href="https://github.com/rogermyr/opencode/actions/runs/1">github run</a>',
            html,
        )
        self.assertNotIn("](/rogermyr", html)

    def test_format_repo_list(self):
        text = format_repo_list()
        self.assertIn("opencode", text)
        self.assertIn("licitaradar", text)
        self.assertIn("aijudi", text)
        self.assertIn("1)", text)
        self.assertIn("escolha pelo numero", text)

    def test_format_repo_menu_is_numbered(self):
        text = format_repo_menu()
        choices = list(index.REPOS.values())
        for position, repo in enumerate(choices, 1):
            self.assertIn(f"{position})", text)
            self.assertIn(repo, text)
        self.assertIn("respondendo com o numero", text)
        self.assertIn("aijudi (rogermyr/aijudi)", text)

    def test_parse_repo_selection(self):
        choices = list(index.REPOS.values())
        self.assertEqual(parse_repo_selection(" 1 ", choices), choices[0])
        self.assertEqual(parse_repo_selection(str(len(choices)), choices), choices[-1])
        self.assertIsNone(parse_repo_selection("0", choices))
        self.assertIsNone(parse_repo_selection(str(len(choices) + 1), choices))
        self.assertIsNone(parse_repo_selection("abc", choices))
        self.assertTrue(is_repo_selection("2"))
        self.assertFalse(is_repo_selection("duas"))

    def test_format_pr_menu_is_numbered_with_branch(self):
        text = format_pr_menu("rogermyr/opencode", PULLS)
        self.assertIn("PRs abertos em rogermyr/opencode", text)
        self.assertIn("1) #12 Corrigir login (branch: fix/login)", text)
        self.assertIn("2) #13 Ajustar o README (branch: docs/readme)", text)
        long_title = format_pr_menu(
            "r/r", [{"number": 1, "title": "x" * 100, "head": {"ref": "b"}}]
        )
        self.assertIn("…", long_title)
        self.assertNotIn("x" * 100, long_title)

    def test_find_open_promotion_pr_matches_staging_to_main(self):
        pulls = [
            {"number": 1, "head": {"ref": "fix/login"}, "base": {"ref": "main"}},
            {
                "number": 2,
                "html_url": "https://github.com/r/r/pull/2",
                "head": {"ref": "staging"},
                "base": {"ref": "main"},
            },
        ]
        found = find_open_promotion_pr(pulls)
        self.assertEqual(found["number"], 2)
        self.assertIsNone(
            find_open_promotion_pr(
                [{"number": 3, "head": {"ref": "staging"}, "base": {"ref": "develop"}}]
            )
        )

    def test_format_promotion_error_mentions_permission(self):
        message = format_promotion_error("r/r", 403)
        self.assertIn("permissao negada", message)
        self.assertIn(PROMOTE_PERMISSIONS, message)
        self.assertIn("r/r", format_promotion_error("r/r"))

    def test_pr_flow_expires_after_ttl(self):
        index._pending_repos.clear()
        remember_pr_flow(42, "repo", choices=list(index.REPOS.values()), now=1000)
        self.assertIsNotNone(
            index.get_pending(42, now=1000 + index.PENDING_REPO_TTL)
        )
        self.assertIsNone(
            index.get_pending(42, now=1001 + index.PENDING_REPO_TTL)
        )

    def test_format_status_and_lists(self):
        items = [
            {"number": 1, "title": "Issue", "html_url": "https://x/1"},
            {"number": 2, "title": "PR", "html_url": "https://x/2", "pull_request": {}},
        ]
        status = format_status("r/r", items)
        self.assertIn("Issues abertas: 1", status)
        self.assertIn("PRs abertos: 1", status)
        self.assertIn("#2 PR", status)
        self.assertIn("#1 Issue", format_issues("r/r", items))
        self.assertIn("#2 PR", format_pulls("r/r", items[1:]))
        self.assertEqual(format_issues("r/r", []), "Nenhuma issue aberta em r/r.")

    def test_claim_update_deduplicates(self):
        index._seen_updates.clear()
        self.assertTrue(claim_update(100, now=1000))
        self.assertFalse(claim_update(100, now=1001))
        self.assertTrue(claim_update(101, now=1002))
        self.assertTrue(claim_update(None, now=1003))

    def test_rate_limited(self):
        index._rate_events.clear()
        results = [rate_limited(42, now=1000) for _ in range(index.RATE_LIMIT + 1)]
        self.assertFalse(any(results[:-1]))
        self.assertTrue(results[-1])
        self.assertFalse(rate_limited(None, now=1000))


class WebhookTests(unittest.TestCase):
    def setUp(self):
        index._seen_updates.clear()
        index._rate_events.clear()
        index._pending_repos.clear()

    def test_help_command_replies_without_creating_issue(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            return {}

        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_BOT_TOKEN": "token"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            result = run_webhook(build_update("/ajuda"))

        self.assertEqual(result, {"ok": True, "help": True})
        self.assertEqual(len(calls), 1)
        url, payload, _ = calls[0]
        self.assertIn("sendMessage", url)
        self.assertEqual(payload, {"chat_id": 7, "text": HELP_TEXT})
        self.assertTrue(all("github.com" not in url for url, _, _ in calls))

    def test_unauthorized_user_is_ignored(self):
        calls = []
        env = {"TELEGRAM_ALLOWED_USER_ID": "99", "TELEGRAM_BOT_TOKEN": "token"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda *a, **k: calls.append(a) or {}
        ):
            result = run_webhook(build_update("/opencode corrigir"))
        self.assertEqual(result, {"ok": True})
        self.assertEqual(calls, [])

    def test_invalid_webhook_secret_rejected(self):
        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_WEBHOOK_SECRET": "segredo"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(index.HTTPException) as ctx:
                run_webhook(build_update("/ajuda"), headers="errado")
        self.assertEqual(ctx.exception.status_code, 401)

    def test_plain_task_asks_for_repo_then_creates_issue(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 5, "html_url": "https://github.com/r/r/issues/5"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            first = run_webhook(
                build_update("Corrigir login\nDetalhes do bug", update_id=1, message_id=10)
            )
            menu_calls = [c for c in calls if "sendMessage" in c[0]]
            self.assertEqual(first, {"ok": True, "stage": "choose_repo"})
            self.assertEqual(len(menu_calls), 1)
            self.assertIn("1)", menu_calls[0][1]["text"])
            self.assertIn("2)", menu_calls[0][1]["text"])
            self.assertFalse(any(c[0].endswith("/issues") for c in calls))

            second = run_webhook(build_update("2", update_id=2, message_id=11))

        chosen = list(index.REPOS.values())[1]
        self.assertEqual(second, {"ok": True, "issue": "https://github.com/r/r/issues/5"})
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        comment_calls = [c for c in calls if c[0].endswith("/comments")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn(chosen, issue_calls[0][0])
        self.assertEqual(issue_calls[0][1]["title"], "Corrigir login")
        self.assertIn("Detalhes do bug", issue_calls[0][1]["body"])
        self.assertEqual(len(comment_calls), 1)
        self.assertTrue(comment_calls[0][1]["body"].startswith("/opencode "))
        send_calls = [c for c in calls if "sendMessage" in c[0]]
        self.assertEqual(send_calls[-1][1]["reply_to_message_id"], 10)

    def test_reply_context_is_added_to_task_after_repo_choice(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 6, "html_url": "https://github.com/r/r/issues/6"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            run_webhook(build_update("investigar", update_id=1, reply_text="erro no login"))
            run_webhook(build_update("1", update_id=2))

        issue_call = [c for c in calls if c[0].endswith("/issues")][0]
        self.assertIn("erro no login", issue_call[1]["body"])

    def test_question_without_repo_asks_then_uses_choice(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 9, "html_url": "https://github.com/r/r/issues/9"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            first = run_webhook(build_update("/pergunta como funciona?", update_id=1))
            self.assertEqual(first, {"ok": True, "stage": "choose_repo"})
            self.assertFalse(any(c[0].endswith("/issues") for c in calls))

            second = run_webhook(build_update("2", update_id=2))

        chosen = list(index.REPOS.values())[1]
        self.assertEqual(
            second,
            {"ok": True, "command": "pergunta", "repo": chosen, "issue": "https://github.com/r/r/issues/9"},
        )
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn(chosen, issue_calls[0][0])
        self.assertIn("como funciona?", issue_calls[0][1]["body"])

    def test_invalid_repo_selection_reshows_menu_and_keeps_pending(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 5, "html_url": "https://github.com/r/r/issues/5"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            run_webhook(build_update("Corrigir login", update_id=1))
            invalid = run_webhook(build_update("99", update_id=2))
            self.assertEqual(invalid, {"ok": True, "stage": "choose_repo"})
            self.assertFalse(any(c[0].endswith("/issues") for c in calls))

            result = run_webhook(build_update("1", update_id=3))

        self.assertEqual(result, {"ok": True, "issue": "https://github.com/r/r/issues/5"})
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn(list(index.REPOS.values())[0], issue_calls[0][0])
        menus = [c for c in calls if "sendMessage" in c[0] and "respondendo com o numero" in c[1]["text"]]
        self.assertEqual(len(menus), 2)

    def test_new_message_discards_pending_selection(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 5, "html_url": "https://github.com/r/r/issues/5"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            run_webhook(build_update("Corrigir login", update_id=1))
            result = run_webhook(build_update("/opencode outra tarefa", update_id=2))

        self.assertEqual(result, {"ok": True, "issue": "https://github.com/r/r/issues/5"})
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn(index.REPOS["opencode"], issue_calls[0][0])
        self.assertEqual(index.get_pending(42), None)

    def test_aijudi_alias_creates_issue_in_aijudi_repo(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 8, "html_url": "https://github.com/rogermyr/aijudi/issues/8"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            result = run_webhook(build_update("/aijudi corrigir o bot", update_id=1, message_id=21))

        repo = "rogermyr/aijudi"
        self.assertEqual(index.REPOS["aijudi"], repo)
        self.assertEqual(result, {"ok": True, "issue": "https://github.com/rogermyr/aijudi/issues/8"})
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn(repo, issue_calls[0][0])
        self.assertEqual(issue_calls[0][1]["title"], "corrigir o bot")
        send_calls = [c for c in calls if "sendMessage" in c[0]]
        self.assertEqual(send_calls[-1][1]["reply_to_message_id"], 21)

    def test_numbered_selection_can_choose_aijudi(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 8, "html_url": "https://github.com/rogermyr/aijudi/issues/8"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        choices = list(index.REPOS.values())
        aijudi_index = str(choices.index("rogermyr/aijudi") + 1)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            first = run_webhook(build_update("Corrigir o bot", update_id=1))
            self.assertEqual(first, {"ok": True, "stage": "choose_repo"})
            self.assertIn(f"{aijudi_index}) aijudi (rogermyr/aijudi)", calls[0][1]["text"])
            second = run_webhook(build_update(aijudi_index, update_id=2))

        self.assertEqual(second, {"ok": True, "issue": "https://github.com/rogermyr/aijudi/issues/8"})
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn("rogermyr/aijudi", issue_calls[0][0])

    def test_status_without_repo_asks_for_selection(self):
        posted = []
        items = [{"number": 1, "title": "Issue", "html_url": "https://x/1"}]

        def fake_post_json(url, payload, headers=None):
            posted.append((url, payload))
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: items
        ), mock.patch.object(index, "_post_json", fake_post_json):
            first = run_webhook(build_update("/status", update_id=1))
            self.assertEqual(first, {"ok": True, "stage": "choose_repo"})
            self.assertFalse(any("github.com" in url for url, _ in posted))

            second = run_webhook(build_update("1", update_id=2))

        self.assertEqual(
            second,
            {"ok": True, "command": "status", "repo": list(index.REPOS.values())[0]},
        )
        self.assertIn("Status de", posted[-1][1]["text"])

    def test_question_command_creates_labeled_issue_without_pr(self):
        calls = []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload, headers))
            if url.endswith("/issues"):
                return {"number": 9, "html_url": "https://github.com/r/r/issues/9"}
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            result = run_webhook(build_update("/pergunta licitaradar como funciona?", message_id=55))

        repo = index.REPOS["licitaradar"]
        self.assertEqual(
            result,
            {"ok": True, "command": "pergunta", "repo": repo, "issue": "https://github.com/r/r/issues/9"},
        )
        issue_calls = [c for c in calls if c[0].endswith("/issues")]
        comment_calls = [c for c in calls if c[0].endswith("/comments")]
        self.assertEqual(len(issue_calls), 1)
        self.assertEqual(issue_calls[0][1]["labels"], [index.QUESTION_LABEL])
        self.assertIn("como funciona?", issue_calls[0][1]["body"])
        self.assertEqual(len(comment_calls), 1)
        self.assertTrue(comment_calls[0][1]["body"].startswith("/opencode "))
        self.assertIn("sem abrir pull request", comment_calls[0][1]["body"])
        send_calls = [c for c in calls if "sendMessage" in c[0]]
        self.assertEqual(len(send_calls), 1)
        self.assertEqual(send_calls[0][1]["reply_to_message_id"], 55)

    def test_question_command_without_text_does_not_call_github(self):
        posted = []
        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_BOT_TOKEN": "token", "GITHUB_TOKEN": "gh"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append(url) or {}
        ):
            result = run_webhook(build_update("/pergunta"))
        self.assertEqual(result, {"ok": False, "stage": "empty"})
        self.assertTrue(all("github.com" not in url for url in posted))

    def test_status_command_reads_github(self):
        posted = []
        items = [
            {"number": 1, "title": "Issue", "html_url": "https://x/1"},
            {"number": 2, "title": "PR", "html_url": "https://x/2", "pull_request": {}},
        ]

        def fake_post_json(url, payload, headers=None):
            posted.append((url, payload))
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: items
        ), mock.patch.object(index, "_post_json", fake_post_json):
            result = run_webhook(build_update("/status licitaradar"))

        self.assertEqual(result, {"ok": True, "command": "status", "repo": index.REPOS["licitaradar"]})
        self.assertEqual(len(posted), 1)
        self.assertIn("Status de", posted[0][1]["text"])

    def test_close_command_closes_issue(self):
        comments = []
        patches = []

        def fake_post_json(url, payload, headers=None):
            comments.append((url, payload))
            return {}

        def fake_patch_json(url, payload, headers=None):
            patches.append((url, payload))
            return {"number": 12, "html_url": "https://github.com/r/r/issues/12", "state": "closed"}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", fake_post_json
        ), mock.patch.object(index, "_patch_json", fake_patch_json):
            result = run_webhook(build_update("/fechar licitaradar #12 resolvida", message_id=30))

        repo = index.REPOS["licitaradar"]
        self.assertEqual(
            result,
            {"ok": True, "command": "fechar", "repo": repo, "issue": "https://github.com/r/r/issues/12"},
        )
        self.assertEqual(patches, [(f"{index.GITHUB_API}/repos/{repo}/issues/12", {"state": "closed"})])
        comment_calls = [c for c in comments if c[0].endswith("/comments")]
        self.assertEqual(len(comment_calls), 1)
        self.assertEqual(comment_calls[0][1], {"body": "resolvida"})

    def test_close_command_without_number_does_not_call_github(self):
        posted = []
        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_BOT_TOKEN": "token", "GITHUB_TOKEN": "gh"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append(url) or {}
        ), mock.patch.object(index, "_patch_json", lambda *a, **k: self.fail("nao deveria encerrar")):
            result = run_webhook(build_update("/fechar sem numero"))
        self.assertEqual(result, {"ok": False, "stage": "empty"})
        self.assertTrue(all("github.com" not in url for url in posted))

    def test_pr_asks_for_numbered_repo(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ), mock.patch.object(index, "_get_json", lambda *a, **k: self.fail("nao deveria listar PRs")):
            result = run_webhook(build_update("/pr", update_id=1))

        self.assertEqual(result, {"ok": True, "stage": "choose_repo", "command": "pr"})
        send_calls = [c for c in calls if "sendMessage" in c[0]]
        self.assertEqual(len(send_calls), 1)
        self.assertIn("Escolha o repositorio", send_calls[0][1]["text"])
        self.assertIn("1)", send_calls[0][1]["text"])
        self.assertEqual(index.get_pending(42)["stage"], "repo")

    def test_pr_repo_choice_lists_open_prs_numbered(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            first = run_webhook(build_update("/pr", update_id=1))
            second = run_webhook(build_update("1", update_id=2))

        chosen = list(index.REPOS.values())[0]
        self.assertEqual(first, {"ok": True, "stage": "choose_repo", "command": "pr"})
        self.assertEqual(second, {"ok": True, "stage": "choose_pr", "repo": chosen})
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn(f"PRs abertos em {chosen}", text)
        self.assertIn("1) #12 Corrigir login (branch: fix/login)", text)
        self.assertIn("2) #13 Ajustar o README (branch: docs/readme)", text)
        self.assertEqual(index.get_pending(42)["stage"], "pr")

    def test_pr_repo_without_open_prs_ends_flow(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: []
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            run_webhook(build_update("/pr", update_id=1))
            result = run_webhook(build_update("1", update_id=2))

        chosen = list(index.REPOS.values())[0]
        self.assertEqual(result, {"ok": True, "stage": "no_prs", "repo": chosen})
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn(f"Nenhum PR aberto em {chosen}", text)
        self.assertIsNone(index.get_pending(42))

    def test_pr_choice_asks_for_instruction(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            run_webhook(build_update("/pr", update_id=1))
            run_webhook(build_update("1", update_id=2))
            result = run_webhook(build_update("2", update_id=3))

        chosen = list(index.REPOS.values())[0]
        self.assertEqual(
            result,
            {
                "ok": True,
                "stage": "choose_instruction",
                "repo": chosen,
                "pr": PULLS[1]["html_url"],
            },
        )
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("Envie a instrucao", text)
        pending = index.get_pending(42)
        self.assertEqual(pending["stage"], "instruction")
        self.assertEqual(pending["number"], 13)

    def test_pr_instruction_comments_on_selected_pr(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            run_webhook(build_update("/pr", update_id=1))
            run_webhook(build_update("1", update_id=2))
            run_webhook(build_update("1", update_id=3))
            result = run_webhook(build_update("corrigir o login", update_id=4, message_id=9))

        chosen = list(index.REPOS.values())[0]
        comment_calls = [
            c
            for c in calls
            if c[0].startswith(index.GITHUB_API) and c[0].endswith("/comments")
        ]
        self.assertEqual(len(comment_calls), 1)
        self.assertEqual(
            comment_calls[0][0],
            f"{index.GITHUB_API}/repos/{chosen}/issues/12/comments",
        )
        self.assertEqual(comment_calls[0][1], {"body": "/opencode corrigir o login"})
        self.assertEqual(
            result,
            {
                "ok": True,
                "command": "pr",
                "repo": chosen,
                "pr": PULLS[0]["html_url"],
            },
        )
        send_calls = [c for c in calls if "sendMessage" in c[0]]
        self.assertIn(PULLS[0]["html_url"], send_calls[-1][1]["text"])
        self.assertEqual(send_calls[-1][1]["reply_to_message_id"], 9)
        self.assertIsNone(index.get_pending(42))

    def test_pr_repo_shortcut_lists_open_prs(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            result = run_webhook(build_update("/pr licitaradar", update_id=1))

        repo = index.REPOS["licitaradar"]
        self.assertEqual(result, {"ok": True, "stage": "choose_pr", "repo": repo})
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn(f"PRs abertos em {repo}", text)
        self.assertEqual(index.get_pending(42)["stage"], "pr")

    def test_pr_repo_number_instruction_shortcut_comments_directly(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index,
            "_post_json",
            lambda url, payload, headers=None: calls.append((url, payload)) or {},
        ), mock.patch.object(index, "_get_json", lambda *a, **k: self.fail("nao deveria listar PRs")):
            result = run_webhook(
                build_update("/pr licitaradar 12 corrigir o bot", update_id=1)
            )

        repo = index.REPOS["licitaradar"]
        url = f"https://github.com/{repo}/pull/12"
        self.assertEqual(
            result, {"ok": True, "command": "pr", "repo": repo, "pr": url}
        )
        comment_calls = [
            c for c in calls if c[0].startswith(index.GITHUB_API) and c[0].endswith("/comments")
        ]
        self.assertEqual(len(comment_calls), 1)
        self.assertEqual(
            comment_calls[0][0], f"{index.GITHUB_API}/repos/{repo}/issues/12/comments"
        )
        self.assertEqual(comment_calls[0][1], {"body": "/opencode corrigir o bot"})
        self.assertIn(url, [c for c in calls if "sendMessage" in c[0]][-1][1]["text"])

    def test_pr_invalid_repo_choice_cancels_without_comment(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ), mock.patch.object(index, "_get_json", lambda *a, **k: PULLS):
            run_webhook(build_update("/pr", update_id=1))
            result = run_webhook(build_update("abc", update_id=2))

        self.assertEqual(result, {"ok": False, "stage": "cancelled"})
        self.assertFalse(any(c[0].startswith(index.GITHUB_API) for c in calls))
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("cancelado", text)
        self.assertIsNone(index.get_pending(42))

    def test_pr_invalid_pr_choice_cancels_without_comment(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            run_webhook(build_update("/pr", update_id=1))
            run_webhook(build_update("1", update_id=2))
            result = run_webhook(build_update("99", update_id=3))

        self.assertEqual(result, {"ok": False, "stage": "cancelled"})
        self.assertFalse(any(c[0].startswith(index.GITHUB_API) for c in calls))
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("cancelado", text)
        self.assertIsNone(index.get_pending(42))

    def test_cancel_during_pr_flow_does_not_comment(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            run_webhook(build_update("/pr", update_id=1))
            run_webhook(build_update("1", update_id=2))
            run_webhook(build_update("1", update_id=3))
            result = run_webhook(build_update("/cancelar", update_id=4))

        self.assertEqual(result, {"ok": True, "stage": "cancelled"})
        self.assertFalse(any(c[0].startswith(index.GITHUB_API) for c in calls))
        self.assertIn(
            "cancelado", [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        )
        self.assertIsNone(index.get_pending(42))

    def test_pr_duplicate_update_does_not_comment_twice(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        instruction = build_update("corrigir o login", update_id=4)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            run_webhook(build_update("/pr", update_id=1))
            run_webhook(build_update("1", update_id=2))
            run_webhook(build_update("1", update_id=3))
            first = run_webhook(instruction)
            second = run_webhook(instruction)

        self.assertEqual(first["ok"], True)
        self.assertEqual(second, {"ok": True, "duplicate": True})
        comment_calls = [
            c for c in calls if c[0].startswith(index.GITHUB_API) and c[0].endswith("/comments")
        ]
        self.assertEqual(len(comment_calls), 1)

    def test_pr_comment_failure_warns_without_retry(self):
        calls = []
        attempts = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        error = urllib.error.HTTPError(
            index.GITHUB_API, 403, "Forbidden", {}, io.BytesIO(b"denied")
        )

        def fake_post_json(url, payload, headers=None):
            if url.startswith(index.GITHUB_API):
                attempts.append(url)
                raise error
            calls.append((url, payload))
            return {}

        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: PULLS
        ), mock.patch.object(index, "_post_json", fake_post_json):
            run_webhook(build_update("/pr", update_id=1))
            run_webhook(build_update("1", update_id=2))
            run_webhook(build_update("1", update_id=3))
            result = run_webhook(build_update("corrigir o login", update_id=4))

        error.close()
        self.assertEqual(result, {"ok": False, "stage": "github", "status": 403})
        self.assertEqual(len(attempts), 1)
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("permissao negada", text)
        self.assertIn(PULLS[0]["html_url"], text)
        self.assertIn(PR_COMMENT_PERMISSIONS, text)
        self.assertIsNone(index.get_pending(42))

    def test_promote_opens_staging_to_main_pr(self):
        calls = []
        compare = {"status": "ahead", "ahead_by": 2}

        def fake_get_json(url, headers=None):
            if "/compare/" in url:
                return compare
            return []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload))
            if url.endswith("/pulls"):
                return {
                    "number": 21,
                    "html_url": "https://github.com/rogermyr/licitaradar/pull/21",
                }
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", fake_get_json
        ), mock.patch.object(index, "_post_json", fake_post_json):
            result = run_webhook(
                build_update("/promover licitaradar", update_id=1, message_id=77)
            )

        repo = index.REPOS["licitaradar"]
        self.assertEqual(
            result,
            {
                "ok": True,
                "command": "promover",
                "repo": repo,
                "pr": "https://github.com/rogermyr/licitaradar/pull/21",
            },
        )
        pr_calls = [c for c in calls if c[0] == f"{index.GITHUB_API}/repos/{repo}/pulls"]
        self.assertEqual(len(pr_calls), 1)
        self.assertEqual(pr_calls[0][1]["title"], PROMOTE_TITLE)
        self.assertEqual(pr_calls[0][1]["head"], "staging")
        self.assertEqual(pr_calls[0][1]["base"], "main")
        send_calls = [c for c in calls if "sendMessage" in c[0]]
        self.assertIn("pull/21", send_calls[-1][1]["text"])
        self.assertEqual(send_calls[-1][1]["reply_to_message_id"], 77)

    def test_promote_reuses_existing_open_pr_without_duplicating(self):
        calls = []
        existing = [
            {
                "number": 30,
                "title": PROMOTE_TITLE,
                "html_url": "https://github.com/rogermyr/aijudi/pull/30",
                "head": {"ref": "staging"},
                "base": {"ref": "main"},
            }
        ]

        def fake_get_json(url, headers=None):
            if "/compare/" in url:
                self.fail("nao deveria comparar branches com PR existente")
            return existing

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", fake_get_json
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            result = run_webhook(build_update("/promover aijudi", update_id=1))

        repo = index.REPOS["aijudi"]
        self.assertEqual(
            result,
            {
                "ok": True,
                "command": "promover",
                "repo": repo,
                "pr": "https://github.com/rogermyr/aijudi/pull/30",
                "existing": True,
            },
        )
        self.assertFalse(
            any(c[0] == f"{index.GITHUB_API}/repos/{repo}/pulls" for c in calls)
        )
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("Ja existe um PR aberto", text)
        self.assertIn("pull/30", text)

    def test_promote_reports_nothing_when_branches_are_equal(self):
        calls = []

        def fake_get_json(url, headers=None):
            if "/compare/" in url:
                return {"status": "identical", "ahead_by": 0}
            return []

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", fake_get_json
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ):
            result = run_webhook(build_update("/promover licitaradar", update_id=1))

        repo = index.REPOS["licitaradar"]
        self.assertEqual(
            result,
            {"ok": True, "command": "promover", "repo": repo, "stage": "no_changes"},
        )
        self.assertFalse(
            any(c[0] == f"{index.GITHUB_API}/repos/{repo}/pulls" for c in calls)
        )
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("nao ha nada para promover", text)

    def test_promote_without_repo_asks_for_selection(self):
        calls = []
        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: calls.append((url, payload)) or {}
        ), mock.patch.object(index, "_get_json", lambda *a, **k: self.fail("nao deveria consultar")):
            result = run_webhook(build_update("/promover", update_id=1))

        self.assertEqual(result, {"ok": True, "stage": "choose_repo"})
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("Escolha o repositorio", text)
        self.assertIn("1)", text)
        self.assertFalse(any(c[0].startswith(index.GITHUB_API) for c in calls))

    def test_promote_after_repo_selection_uses_chosen_repo(self):
        calls = []

        def fake_get_json(url, headers=None):
            if "/compare/" in url:
                return {"status": "ahead", "ahead_by": 1}
            return []

        def fake_post_json(url, payload, headers=None):
            calls.append((url, payload))
            if url.endswith("/pulls"):
                return {
                    "number": 40,
                    "html_url": "https://github.com/rogermyr/opencode/pull/40",
                }
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", fake_get_json
        ), mock.patch.object(index, "_post_json", fake_post_json):
            first = run_webhook(build_update("/promover", update_id=1))
            second = run_webhook(build_update("1", update_id=2))

        repo = list(index.REPOS.values())[0]
        self.assertEqual(first, {"ok": True, "stage": "choose_repo"})
        self.assertEqual(
            second,
            {
                "ok": True,
                "command": "promover",
                "repo": repo,
                "pr": "https://github.com/rogermyr/opencode/pull/40",
            },
        )
        pr_calls = [c for c in calls if c[0] == f"{index.GITHUB_API}/repos/{repo}/pulls"]
        self.assertEqual(len(pr_calls), 1)

    def test_promote_permission_error_mentions_minimal_permission(self):
        calls = []
        error = urllib.error.HTTPError(
            index.GITHUB_API, 403, "Forbidden", {}, io.BytesIO(b"denied")
        )

        def fake_get_json(url, headers=None):
            if "/compare/" in url:
                return {"status": "ahead", "ahead_by": 1}
            return []

        def fake_post_json(url, payload, headers=None):
            if url.startswith(index.GITHUB_API):
                raise error
            calls.append((url, payload))
            return {}

        env = {
            "TELEGRAM_ALLOWED_USER_ID": "42",
            "TELEGRAM_BOT_TOKEN": "token",
            "GITHUB_TOKEN": "gh",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", fake_get_json
        ), mock.patch.object(index, "_post_json", fake_post_json):
            result = run_webhook(build_update("/promover aijudi", update_id=1))

        error.close()
        self.assertEqual(result, {"ok": False, "stage": "github", "status": 403})
        text = [c for c in calls if "sendMessage" in c[0]][-1][1]["text"]
        self.assertIn("permissao negada", text)
        self.assertIn(PROMOTE_PERMISSIONS, text)

    def test_unknown_command_does_not_create_issue(self):
        posted = []
        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_BOT_TOKEN": "token", "GITHUB_TOKEN": "gh"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append(url) or {}
        ):
            result = run_webhook(build_update("/desconhecido algo"))
        self.assertEqual(result, {"ok": True, "unknown": "desconhecido"})
        self.assertTrue(all("github.com" not in url for url in posted))

    def test_duplicate_update_is_ignored(self):
        posted = []

        def fake_post_json(url, payload, headers=None):
            posted.append(url)
            if url.endswith("/issues"):
                return {"number": 7, "html_url": "https://github.com/r/r/issues/7"}
            return {}

        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_BOT_TOKEN": "token", "GITHUB_TOKEN": "gh"}
        update = build_update("/opencode Corrigir algo", update_id=555)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(index, "_post_json", fake_post_json):
            first = run_webhook(update)
            second = run_webhook(update)

        self.assertEqual(first["ok"], True)
        self.assertEqual(second, {"ok": True, "duplicate": True})
        self.assertEqual(len([u for u in posted if u.endswith("/issues")]), 1)

    def test_missing_github_token_is_reported(self):
        posted = []
        env = {"TELEGRAM_ALLOWED_USER_ID": "42", "TELEGRAM_BOT_TOKEN": "token"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append(payload) or {}
        ):
            result = run_webhook(build_update("corrigir algo"))
        self.assertEqual(result, {"ok": False, "stage": "config"})
        self.assertIn("GITHUB_TOKEN", posted[0]["text"])


class FakeGithubRequest:
    def __init__(self, raw_body, headers):
        self._body = raw_body
        self.headers = headers

    async def body(self):
        return self._body


class GithubWebhookTests(unittest.TestCase):
    def setUp(self):
        index._sent_answers.clear()

    def _delivery(self, payload, event="issue_comment"):
        raw = json.dumps(payload).encode()
        secret = "s3cr3t"
        signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        headers = {"x-hub-signature-256": signature, "x-github-event": event}
        return raw, headers, secret

    def test_edited_stale_placeholder_sends_fresh_answer(self):
        payload = {
            "action": "edited",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {
                "id": 1,
                "body": "Working...",
                "url": f"{index.GITHUB_API}/repos/r/r/issues/comments/1",
            },
        }
        raw, headers, secret = self._delivery(payload)
        sent = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: {"body": "A resposta final e 42."}
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: sent.append(payload) or {}
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(sent), 1)
        self.assertIn("A resposta final e 42.", sent[0]["text"])
        self.assertNotIn("Working", sent[0]["text"])

    def test_forwarded_answer_uses_telegram_html_formatting(self):
        payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"id": 8, "body": "## Resumo\n\nUse **FastAPI** e `urllib`."},
        }
        raw, headers, secret = self._delivery(payload)
        sent = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: sent.append(payload) or {}
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(sent[0]["parse_mode"], "HTML")
        self.assertIn("<b>Resumo</b>", sent[0]["text"])
        self.assertIn("<b>FastAPI</b>", sent[0]["text"])
        self.assertIn("<code>urllib</code>", sent[0]["text"])
        self.assertNotIn("**", sent[0]["text"])

    def test_question_answer_closes_issue(self):
        payload = {
            "action": "created",
            "repository": {"full_name": "rogermyr/opencode"},
            "issue": {
                "title": "Pergunta: Como?",
                "labels": [{"name": "pergunta"}],
                "number": 46,
            },
            "comment": {"id": 9, "body": "A resposta e 42."},
        }
        raw, headers, secret = self._delivery(payload)
        sent = []
        patches = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: sent.append(payload) or {}
        ), mock.patch.object(
            index,
            "_patch_json",
            lambda url, payload, headers=None: patches.append((url, payload)) or {},
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(sent), 1)
        self.assertEqual(
            patches,
            [(f"{index.GITHUB_API}/repos/rogermyr/opencode/issues/46", {"state": "closed"})],
        )

    def test_question_answer_closes_issue_using_html_url(self):
        payload = {
            "action": "created",
            "issue": {
                "title": "Pergunta: Como?",
                "labels": [],
                "html_url": "https://github.com/rogermyr/opencode/issues/46",
            },
            "comment": {"id": 2, "body": "A resposta e 42."},
        }
        raw, headers, secret = self._delivery(payload)
        patches = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: {}
        ), mock.patch.object(
            index,
            "_patch_json",
            lambda url, payload, headers=None: patches.append((url, payload)) or {},
        ):
            asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(
            patches,
            [(f"{index.GITHUB_API}/repos/rogermyr/opencode/issues/46", {"state": "closed"})],
        )

    def test_normal_issue_comment_does_not_close_issue(self):
        payload = {
            "action": "created",
            "repository": {"full_name": "rogermyr/opencode"},
            "issue": {
                "title": "Corrigir login",
                "labels": [],
                "number": 12,
                "html_url": "https://github.com/rogermyr/opencode/issues/12",
            },
            "comment": {"id": 3, "body": "Comentario qualquer."},
        }
        raw, headers, secret = self._delivery(payload)
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: {}
        ), mock.patch.object(
            index, "_patch_json", lambda *a, **k: self.fail("nao deveria encerrar")
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})

    def test_duplicate_answer_delivery_is_sent_once(self):
        payload = {
            "action": "created",
            "issue": {"title": "Pergunta: Como?", "labels": [{"name": "pergunta"}]},
            "comment": {"id": 7, "body": "A resposta e 42."},
        }
        raw, headers, secret = self._delivery(payload)
        sent = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: sent.append(payload) or {}
        ):
            first = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))
            second = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(first, {"ok": True})
        self.assertEqual(second, {"ok": True, "duplicate": True})
        self.assertEqual(len(sent), 1)

    def test_pr_summary_comment_notifies_telegram(self):
        payload = {
            "action": "created",
            "issue": {
                "title": "Corrigir login",
                "html_url": "https://github.com/r/r/pull/3",
                "pull_request": {},
            },
            "comment": {"id": 11, "body": "Implementei o login e os testes."},
        }
        raw, headers, secret = self._delivery(payload)
        sent = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: sent.append(payload) or {}
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(sent), 1)
        self.assertIn("Resumo do PR", sent[0]["text"])
        self.assertIn("Implementei o login e os testes.", sent[0]["text"])
        self.assertIn("pull/3", sent[0]["text"])

    def test_failed_opencode_workflow_notifies_telegram(self):
        payload = {
            "action": "completed",
            "workflow_run": {
                "name": "opencode",
                "conclusion": "failure",
                "display_title": "Corrigir login",
                "html_url": "https://github.com/r/r/actions/runs/1",
            },
        }
        raw, headers, secret = self._delivery(payload, event="workflow_run")
        sent = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: sent.append(payload) or {}
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(sent), 1)
        self.assertIn("falhou", sent[0]["text"])
        self.assertIn("Corrigir login", sent[0]["text"])
        self.assertIn("actions/runs/1", sent[0]["text"])

    def _deploy_payload(self, state="failure", ref="opencode/issue46-20261212001053"):
        return {
            "action": "created",
            "deployment": {"id": 9001, "ref": ref, "environment": "Preview"},
            "deployment_status": {
                "id": 55,
                "state": state,
                "description": "Build failed",
                "target_url": "https://vercel.com/deploy/1",
            },
            "repository": {"full_name": "rogermyr/opencode"},
        }

    def test_failed_deploy_notifies_telegram_only(self):
        payload = self._deploy_payload()
        raw, headers, secret = self._delivery(payload, event="deployment_status")
        posted = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda *a, **k: self.fail("nao deveria consultar o GitHub")
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append((url, payload)) or {}
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertFalse(any(c[0].endswith("/issues/46/comments") for c in posted))
        send_calls = [c for c in posted if "sendMessage" in c[0]]
        self.assertEqual(len(send_calls), 1)
        self.assertIn("Build failed", send_calls[0][1]["text"])

    def test_successful_deploy_is_ignored(self):
        payload = self._deploy_payload(state="success")
        raw, headers, secret = self._delivery(payload, event="deployment_status")
        posted = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda *a, **k: self.fail("nao deveria consultar o GitHub")
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append((url, payload)) or {}
        ):
            result = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(result, {"ok": True})
        self.assertEqual(posted, [])

    def test_duplicate_deploy_delivery_is_ignored(self):
        payload = self._deploy_payload()
        raw, headers, secret = self._delivery(payload, event="deployment_status")
        posted = []
        env = {
            "GITHUB_WEBHOOK_SECRET": secret,
            "GITHUB_TOKEN": "gh",
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "42",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            index, "_get_json", lambda url, headers=None: []
        ), mock.patch.object(
            index, "_post_json", lambda url, payload, headers=None: posted.append((url, payload)) or {}
        ):
            first = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))
            second = asyncio.run(index.github_webhook(FakeGithubRequest(raw, headers)))

        self.assertEqual(first, {"ok": True})
        self.assertEqual(second, {"ok": True, "duplicate": True})
        self.assertFalse(any(c[0].endswith("/issues/46/comments") for c in posted))
        self.assertEqual(len([c for c in posted if "sendMessage" in c[0]]), 1)


class SendMessageRetryTests(unittest.TestCase):
    def _logs(self, print_mock):
        return " ".join(
            str(arg) for call in print_mock.call_args_list for arg in call.args
        )

    def test_success_on_first_attempt(self):
        with mock.patch.object(index, "_post_json") as post, mock.patch.object(
            index.time, "sleep"
        ) as sleep, mock.patch("builtins.print") as log:
            index.send_message("token", 7, "oi")

        post.assert_called_once()
        sleep.assert_not_called()
        self.assertIn("mensagem enviada na tentativa 1", self._logs(log))

    def test_success_after_transient_failure(self):
        post = mock.Mock(side_effect=[ConnectionResetError("reset"), {}])
        with mock.patch.object(index, "_post_json", post), mock.patch.object(
            index.time, "sleep"
        ) as sleep, mock.patch("builtins.print") as log:
            index.send_message("token", 7, "oi")

        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(0.5)
        logs = self._logs(log)
        self.assertIn("tentativa 1/3", logs)
        self.assertIn("mensagem enviada na tentativa 2", logs)
        self.assertNotIn("token", logs)

    def test_gives_up_after_three_transient_failures(self):
        post = mock.Mock(
            side_effect=[
                ConnectionResetError("reset"),
                urllib.error.URLError("network"),
                TimeoutError("timed out"),
            ]
        )
        with mock.patch.object(index, "_post_json", post), mock.patch.object(
            index.time, "sleep"
        ) as sleep, mock.patch("builtins.print") as log:
            with self.assertRaises(TimeoutError):
                index.send_message("token", 7, "oi")

        self.assertEqual(post.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 1.5])
        logs = self._logs(log)
        self.assertIn("desistiu apos 3 tentativas", logs)
        self.assertNotIn("token", logs)

    def test_http_400_is_not_retried(self):
        error = urllib.error.HTTPError(
            index.TELEGRAM_API, 400, "Bad Request", {}, None
        )
        post = mock.Mock(side_effect=error)
        with mock.patch.object(index, "_post_json", post), mock.patch.object(
            index.time, "sleep"
        ) as sleep, mock.patch("builtins.print") as log:
            with self.assertRaises(urllib.error.HTTPError):
                index.send_message("token", 7, "oi")

        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("erro definitivo", self._logs(log))
        error.close()


if __name__ == "__main__":
    unittest.main()
