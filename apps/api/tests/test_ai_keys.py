"""Pasting an API key in the app. The provider is a MOCK (tests.test_ai_providers.Mock): this proves our storage, checks and request logic, not any real account."""
import json

import pytest

from app.core.security import decrypt
from app.db.models import AiProviderConfig, AiProviderKey
from app.services import providers
from tests.conftest import signup
from tests.test_ai_providers import U, gen, mock, people  # noqa: F401  (fixtures and helpers)

SECRET = "sk-test-SECRET-KEY-1234567890abcd"
SECRET2 = "sk-test-OTHER-KEY-0987654321wxyz"


def put(client, ws, h, provider="openai", key=SECRET):
    return client.put(U(ws, f"providers/{provider}/key"), headers=h, json={"api_key": key})


def listing(client, ws, h, provider="openai"):
    return [p for p in client.get(U(ws, "providers"), headers=h).json()["providers"] if p["provider"] == provider][0]


def test_only_the_owner_can_paste_or_remove_a_key(client, owner, people, mock):
    _, ws = owner
    for who in ("admin", "viewer", "super_agent"):
        assert put(client, ws, people[who]).status_code == 403, who
        assert client.delete(U(ws, "providers/openai/key"), headers=people[who]).status_code == 403
    assert mock.calls == []  # a refused request never reaches the provider


def test_a_pasted_key_is_checked_stored_encrypted_connected_and_used(client, owner, mock, db_session):
    oh, ws = owner
    r = put(client, ws, oh)
    j = r.json()
    assert r.status_code == 200 and j["saved"] is True and j["test"]["ok"] is True and j["auto_config"] == {"provider": "openai", "model": "gpt-main"}
    assert SECRET not in r.text  # the key is never sent back
    p = listing(client, ws, oh)
    assert p["key_source"] == "saved" and p["key_hint"] == "…abcd" and p["connected"] is True and SECRET not in json.dumps(client.get(U(ws, "providers"), headers=oh).json())
    row = db_session.query(AiProviderKey).one()
    assert SECRET not in row.ciphertext and decrypt(row.ciphertext) == SECRET and row.last4 == "abcd"  # encrypted at rest
    assert db_session.query(AiProviderConfig).one().model == "gpt-main"
    audit = client.get(f"/api/v1/workspaces/{ws}/audit?limit=50", headers=oh).text
    assert "ai.key_saved" in audit and SECRET not in audit
    mock.calls.clear()
    assert gen(client, ws, oh).status_code == 201  # no environment variable anywhere: the saved key is used
    assert mock.calls[0]["headers"]["authorization"] == f"Bearer {SECRET}"


def test_a_key_the_provider_rejects_is_not_saved(client, owner, mock, db_session):
    oh, ws = owner
    mock.fail["openai"] = 401
    r = put(client, ws, oh)
    assert r.status_code == 200 and r.json()["saved"] is False and "rejected the API key" in r.json()["test"]["error"] and r.json()["auto_config"] is None
    assert db_session.query(AiProviderKey).count() == 0 and db_session.query(AiProviderConfig).count() == 0
    p = listing(client, ws, oh)
    assert p["key_source"] is None and p["connected"] is False and "rejected" in p["last_error"]


def test_keys_and_health_belong_to_one_workspace_only(client, owner, mock):
    oh, ws = owner
    put(client, ws, oh)
    other = signup(client, "other-owner@example.com")
    ws2 = client.post("/api/v1/workspaces", headers=other, json={"name": "Other Co"}).json()["id"]
    p2 = listing(client, ws2, other)
    assert p2["key_source"] is None and p2["connected"] is False and p2["models"] == []  # nothing leaked across
    r = gen(client, ws2, other)
    assert r.status_code == 503 and "Owner Console" in r.json()["detail"]
    assert put(client, ws, other).status_code == 404 and client.delete(U(ws, "providers/openai/key"), headers=other).status_code == 404


def test_a_key_can_be_replaced_and_removed(client, owner, mock):
    oh, ws = owner
    put(client, ws, oh)
    assert put(client, ws, oh, key=SECRET2).json()["saved"] is True and listing(client, ws, oh)["key_hint"] == "…wxyz"
    mock.calls.clear()
    gen(client, ws, oh)
    assert mock.calls[0]["headers"]["authorization"] == f"Bearer {SECRET2}"
    assert client.delete(U(ws, "providers/openai/key"), headers=oh).json() == {"removed": True}
    p = listing(client, ws, oh)
    assert p["key_source"] is None and p["connected"] is False and p["models"] == []
    r = gen(client, ws, oh)
    assert r.status_code == 503 and "Owner Console" in r.json()["detail"]
    assert client.delete(U(ws, "providers/openai/key"), headers=oh).json() == {"removed": False}


def test_a_saved_key_beats_the_server_variable_and_the_variable_still_works_alone(client, owner, mock, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-ENVIRONMENT-KEY-000000000")
    assert listing(client, ws, oh)["key_source"] == "server"
    assert client.post(U(ws, "providers/openai/test"), headers=oh).json()["ok"] is True
    assert mock.calls[-1]["headers"]["authorization"] == "Bearer sk-env-ENVIRONMENT-KEY-000000000"
    put(client, ws, oh)
    assert listing(client, ws, oh)["key_source"] == "saved"
    client.post(U(ws, "providers/openai/test"), headers=oh)
    assert mock.calls[-1]["headers"]["authorization"] == f"Bearer {SECRET}"


def test_pasting_a_second_providers_key_does_not_change_the_chosen_provider(client, owner, mock, db_session):
    oh, ws = owner
    put(client, ws, oh, "anthropic", "sk-ant-test-AAAAAAAAAAAAAAAAAAAA")
    r = put(client, ws, oh, "openai")
    assert r.json()["saved"] is True and r.json()["auto_config"] is None  # a choice already exists
    assert db_session.query(AiProviderConfig).one().provider == "anthropic" and db_session.query(AiProviderKey).count() == 2


@pytest.mark.parametrize("bad", ["short", "has a space in it 12345678901234567890", "line\nbreak-12345678901234567890", "x" * 401])
def test_key_format_is_validated(client, owner, mock, bad):
    oh, ws = owner
    assert put(client, ws, oh, key=bad).status_code == 422 and mock.calls == []


def test_models_are_suggested_from_the_providers_own_list_without_hardcoded_names():
    s = providers.suggest_model
    assert s("openai", ["text-embedding-3-large", "gpt-4o", "gpt-4o-mini", "gpt-5", "gpt-5-mini", "gpt-5-2025-08-07", "whisper-1", "dall-e-3", "gpt-4o-realtime-preview"]) == "gpt-5"
    assert s("openai", ["gpt-4o-mini", "gpt-4o"]) == "gpt-4o" and s("openai", ["whisper-1", "tts-1"]) is None
    assert s("anthropic", ["claude-newest", "claude-older"]) == "claude-newest" and s("anthropic", ["something-else"]) == "something-else"
    assert s("gemini", ["gemini-1.5-pro", "gemini-2.0-flash", "gemini-2.0-flash-lite", "gemini-embedding-001", "gemini-2.5-pro-preview"]) == "gemini-2.0-flash"  # stable before preview
    assert s("gemini", []) is None
