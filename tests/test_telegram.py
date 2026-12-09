import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.index import extract_task


def test_extract_task():
    update = {"message": {"from": {"id": 42}, "chat": {"id": 7}, "text": "  corrigir o README  "}}
    assert extract_task(update) == (42, 7, "corrigir o README")


def test_extract_task_empty():
    assert extract_task({}) == (None, None, "")
