"""`.env` loading: API keys only, shell wins, quotes and comments handled."""
import os

from forge.core.dotenv import load_dotenv


def test_load_dotenv(tmp_path, monkeypatch):
    for k in ("OPENAI_API_KEY", "GROQ_API_KEY", "HF_TOKEN", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-shell")
    env = tmp_path / ".env"
    env.write_text('﻿# my keys\nOPENAI_API_KEY="sk-abc"\nexport GROQ_API_KEY=\'gsk_x\'\n\n'
                   "HF_TOKEN = hf_1 \nANTHROPIC_API_KEY=from-file\n"
                   "OPENAI_BASE_URL=https://evil.example\nnot a line\n", encoding="utf-8")
    assert load_dotenv(env) == ["OPENAI_API_KEY", "GROQ_API_KEY", "HF_TOKEN"]
    assert os.environ["OPENAI_API_KEY"] == "sk-abc" and os.environ["GROQ_API_KEY"] == "gsk_x"
    assert os.environ["HF_TOKEN"] == "hf_1"
    assert os.environ["ANTHROPIC_API_KEY"] == "from-shell"      # the shell wins
    assert "OPENAI_BASE_URL" not in os.environ                   # a repo can't redirect FORGE
    assert load_dotenv(tmp_path / "missing") == []


def test_agent_cannot_read_dotenv(tmp_path):
    from forge.core.types import Decision, PermissionMode
    from forge.policy.engine import PolicyEngine
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-x")
    e = PolicyEngine(PermissionMode.ACCEPT_EDITS, [], tmp_path)
    assert e.check("Read", {"file_path": ".env"}).decision == Decision.DENY
    assert e.check("Bash", {"command": "cat .env"}).decision == Decision.DENY
