"""ONE key in the server environment powers every AI feature, for each provider, with no per-workspace setup. Providers are MOCKS (tests.test_ai_providers.Mock):
this proves our selection, model detection, key handling and error behaviour, not any real account."""
import json

import pytest

from app.core.config import get_settings
from app.db.models import AiUsage
from app.services import ai_config, platform_ai
from tests.test_agents import ai  # noqa: F401
from tests.test_ai_keys import put
from tests.test_ai_providers import GEN, U, mock, people  # noqa: F401

KEYS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}
ENV_KEY = "sk-env-PLATFORM-KEY-0001"


@pytest.fixture(autouse=True)
def fresh():
    platform_ai.reset()
    ai_config._admitted.clear()


def chat(client, ws, h):
    return client.post(f"/api/v1/workspaces/{ws}/assistant/chat", headers=h, json={"messages": [{"role": "user", "content": "How does approval work?"}]})


def gen(client, ws, h):
    return client.post(f"/api/v1/workspaces/{ws}/content/generate", headers=h, json={"kind": "blog", "brief": "shoe launch"})


@pytest.mark.parametrize("prov", ["openai", "anthropic", "gemini"])
def test_one_environment_key_powers_the_chatbot_and_content_generation_with_no_workspace_setup(client, owner, mock, monkeypatch, db_session, prov):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", prov)
    monkeypatch.setenv(KEYS[prov], ENV_KEY)
    r1, r2 = chat(client, ws, oh), gen(client, ws, oh)
    assert r1.status_code == 200 and r2.status_code in (200, 201), (r1.text, r2.text)
    assert {c["provider"] for c in mock.calls} == {prov}  # one provider, nothing else was contacted
    gets = [c for c in mock.calls if c["method"] == "GET"]
    posts = [c for c in mock.calls if c["method"] == "POST"]
    assert len(posts) == 2 and len(gets) == (0 if prov == "anthropic" else 1)  # the model list is asked for once, then remembered
    expected = {"openai": "gpt-main", "anthropic": get_settings().llm_model, "gemini": "gemini-main"}[prov]
    sent_models = [json.dumps(c["body"]) + c["path"] for c in posts]
    assert all(expected in s for s in sent_models), sent_models
    assert all(ENV_KEY not in c["url"] for c in mock.calls)  # the key travels in a header, never in a URL
    assert {u.provider for u in db_session.query(AiUsage).all()} == {prov} and db_session.query(AiUsage).count() == 2


def test_the_model_from_the_environment_wins_and_skips_the_model_list(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", "openai"); monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY); monkeypatch.setenv("LLM_MODEL", "gpt-fast")
    assert chat(client, ws, oh).status_code == 200
    assert [c["method"] for c in mock.calls] == ["POST"] and mock.calls[0]["body"]["model"] == "gpt-fast"


def test_with_one_key_and_no_provider_named_that_providers_key_is_used(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("GEMINI_API_KEY", ENV_KEY)
    assert chat(client, ws, oh).status_code == 200 and {c["provider"] for c in mock.calls} == {"gemini"}


def test_with_two_keys_and_no_provider_named_nothing_is_guessed(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY); monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY + "b")
    r = chat(client, ws, oh)
    assert r.status_code == 503 and "not configured" in r.json()["detail"] and mock.calls == []


def test_a_provider_failure_never_silently_switches_to_another_provider(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", "openai"); monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY); monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY + "b")
    mock.fail["openai"] = 500
    r = chat(client, ws, oh)
    assert r.status_code == 502 and {c["provider"] for c in mock.calls} == {"openai"}


def test_a_missing_key_gives_a_clear_error_and_sends_nothing(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    r = chat(client, ws, oh)
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["detail"] and mock.calls == []


def test_a_rejected_key_is_reported_as_rejected_never_as_success(client, owner, mock, monkeypatch, db_session):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", "openai"); monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    mock.fail["openai"] = 401
    r = chat(client, ws, oh)
    assert r.status_code == 502 and "rejected" in r.json()["detail"].lower() and ENV_KEY not in r.text
    assert db_session.query(AiUsage).filter(AiUsage.status == "ok").count() == 0


def test_when_no_model_can_be_chosen_the_real_reason_is_shown(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", "openai"); monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    mock.models["openai"] = []
    r = chat(client, ws, oh)
    assert r.status_code == 502 and "Could not choose a model automatically" in r.json()["detail"] and "LLM_MODEL" in r.json()["detail"]


def test_a_workspace_owners_own_choice_overrides_the_platform_default(client, owner, mock, monkeypatch):
    oh, ws = owner
    assert put(client, ws, oh, key="sk-test-OWN-KEY-1234567890abcd").status_code == 200  # the Owner saves an OpenAI key in the app
    monkeypatch.setenv("LLM_PROVIDER", "anthropic"); monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    mock.calls.clear()
    assert chat(client, ws, oh).status_code == 200 and {c["provider"] for c in mock.calls} == {"openai"}


def test_the_environment_key_never_appears_in_any_response(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("LLM_PROVIDER", "openai"); monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    chat(client, ws, oh)
    for tail in ("providers", "status", "usage"):
        assert ENV_KEY not in client.get(U(ws, tail), headers=oh).text
