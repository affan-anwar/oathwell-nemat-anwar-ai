"""Startup safety, readiness, the route guard, secret rotation, the AI burst limit and the goal cap. Providers are MOCKS (tests.test_ai_providers.Mock)."""
import ast
import os
import pathlib
import re
import subprocess
import sys
import threading

import pytest

from app.main import app
from app.services import ai_config
from tests.conftest import signup
from tests.test_agents import A, ai, submit  # noqa: F401  (fixtures and helpers)
from tests.test_ai_keys import SECRET, listing, put
from tests.test_ai_providers import GEN, U, mock, people  # noqa: F401

API_DIR = pathlib.Path(__file__).resolve().parents[1]
ROUTES = API_DIR / "app" / "api" / "v1"


def chat(client, ws, h):
    return client.post(f"/api/v1/workspaces/{ws}/assistant/chat", headers=h, json={"messages": [{"role": "user", "content": "How do approvals work?"}]})


# ----------------------------------------------------------------- startup and readiness
def import_app(secret):
    env = {**os.environ, "APP_SECRET_KEY": secret, "DATABASE_URL": "sqlite:////tmp/startup_check.db", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-c", "import app.main"], cwd=API_DIR, env=env, capture_output=True, text=True, timeout=90)


@pytest.mark.parametrize("secret", ["", "short", "x" * 31])
def test_the_app_refuses_to_start_with_a_missing_or_short_secret(secret):
    r = import_app(secret)
    assert r.returncode != 0 and "APP_SECRET_KEY" in r.stderr and "32" in r.stderr


def test_the_app_starts_with_a_long_enough_secret():
    assert import_app("k" * 32).returncode == 0


def test_readiness_is_503_when_the_database_is_down_and_never_leaks_the_error(client, monkeypatch):
    import app.main as main

    class Down:
        def connect(self):
            raise RuntimeError("password authentication failed for user na at 10.1.2.3")

    monkeypatch.setattr(main, "engine", Down())
    r = client.get("/health/ready")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"} and "password" not in r.text and "10.1.2" not in r.text
    assert client.get("/health").status_code == 200  # liveness does not depend on the database


# ----------------------------------------------------------------- the route guard
def route_functions():
    for f in sorted(ROUTES.glob("*.py")):
        if f.name in ("router.py", "__init__.py"):
            continue
        src = f.read_text()
        tree = ast.parse(src)
        prefix = ""
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", "") == "APIRouter":
                prefix = next((kw.value.value for kw in n.value.keywords if kw.arg == "prefix"), "")
        for fn in tree.body:
            if isinstance(fn, ast.FunctionDef):
                for d in fn.decorator_list:
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ("get", "post", "put", "patch", "delete") and getattr(d.func.value, "id", "") == "router":
                        yield f.name, d.func.attr.upper(), prefix + (d.args[0].value if d.args else ""), fn.name, ast.get_source_segment(src, fn)


def test_every_workspace_route_checks_a_permission_and_every_other_route_needs_a_login():
    routes = list(route_functions())
    assert len(routes) >= 70
    toggle = next(seg for f, m, p, n, seg in routes if n == "_toggle") if any(n == "_toggle" for *_, n, _s in routes) else ""
    helper_ok = 'require_perm(db, user, ws, "automation.pause")' in (API_DIR / "app/api/v1/agents.py").read_text()  # pause/resume delegate to a helper
    missing = []
    for f, method, path, name, seg in routes:
        if "{ws}" in path:
            if "require_perm(" not in seg and not (helper_ok and "_toggle(" in seg):
                missing.append((method, path))
        elif "current_user" not in seg and (f, name) not in {("auth.py", "register"), ("auth.py", "login")}:
            missing.append((method, path))
    assert missing == [], f"routes with no permission or login check: {missing}"


def concrete(path):
    return re.sub(r"\{[^}]+\}", "x", path)


def test_no_route_answers_without_a_login_except_register_and_login(client):
    spec = app.openapi()["paths"]
    public = {"/api/v1/auth/register", "/api/v1/auth/login"}
    checked = 0
    for path, methods in spec.items():
        if not path.startswith("/api/v1") or path in public:
            continue
        for method in methods:
            r = client.request(method.upper(), concrete(path), json={} if method in ("post", "put", "patch") else None)
            assert r.status_code == 401, (method, path, r.status_code)
            checked += 1
    assert checked >= 60


def test_a_stranger_cannot_read_any_workspace_collection_that_the_owner_can(client, owner):
    oh, ws = owner
    stranger = signup(client, "stranger-matrix@example.com")
    covered = 0
    for path, methods in app.openapi()["paths"].items():
        if "/workspaces/{ws}" not in path or "get" not in methods or re.search(r"\{(?!ws\})", path):
            continue
        url = path.replace("{ws}", ws)
        if client.get(url, headers=oh).status_code != 200:
            continue  # needs query parameters or is empty: nothing to compare
        assert client.get(url, headers=stranger).status_code == 404, url
        covered += 1
    assert covered >= 12


# ----------------------------------------------------------------- secret rotation and saved keys
def test_a_saved_key_is_reported_unreadable_after_the_server_secret_changes_and_recovers_when_pasted_again(client, mock, monkeypatch):
    h = signup(client, "rotate@example.com")
    ws = client.post("/api/v1/workspaces", headers=h, json={"name": "Rotation Co"}).json()["id"]
    assert put(client, ws, h).status_code == 200 and listing(client, ws, h)["connected"] is True
    monkeypatch.setenv("APP_SECRET_KEY", "z" * 40)  # the operator changed the server secret
    h = {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"email": "rotate@example.com", "password": "correct-horse-1"}).json()["access_token"]}
    p = listing(client, ws, h)
    assert p["key_source"] == "unreadable" and p["key_configured"] is False and p["connected"] is False and p["key_hint"] is None and "Paste the key again" in p["problem"]
    st = client.get(U(ws, "status"), headers=h).json()
    assert st["key_source"] is None and st["ready_to_try"] is False
    before = len(mock.calls)
    assert gen(client, ws, h).status_code == 503 and len(mock.calls) == before  # nothing is sent: there is no key to send
    assert put(client, ws, h).status_code == 200 and listing(client, ws, h)["key_source"] == "saved" and gen(client, ws, h).status_code in (200, 201)


def gen(client, ws, h):
    return client.post(f"/api/v1/workspaces/{ws}/content/generate", headers=h, json={"kind": "blog", "brief": "shoe launch"})


# ----------------------------------------------------------------- the AI burst limit
def test_the_burst_limit_admits_exactly_the_limit_even_when_many_requests_arrive_at_once(engine, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setenv("AI_RATE_PER_MINUTE", "5")
    ai_config._admitted.clear()
    Session = sessionmaker(bind=engine)
    results, barrier = [], threading.Barrier(30)

    def one():
        with Session() as db:
            barrier.wait()
            results.append(ai_config.admit(db, "ws-burst"))

    threads = [threading.Thread(target=one) for _ in range(30)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(None) == 5 and results.count(5) == 25  # five admitted, twenty-five told to wait


def test_the_burst_limit_is_per_workspace_and_refuses_with_retry_after(client, owner, mock, monkeypatch):
    oh, ws = owner
    put(client, ws, oh)
    ai_config._admitted.clear()
    monkeypatch.setenv("AI_RATE_PER_MINUTE", "2")
    codes = [chat(client, ws, oh).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = chat(client, ws, oh)
    assert r.headers["retry-after"] == "60" and "coming too fast" in r.json()["detail"]
    other = signup(client, "other-burst@example.com")
    ws2 = client.post("/api/v1/workspaces", headers=other, json={"name": "Other Co"}).json()["id"]
    put(client, ws2, other)
    assert chat(client, ws2, other).status_code == 200  # another workspace has its own allowance


# ----------------------------------------------------------------- the goal cap
def test_only_the_configured_number_of_goals_can_run_at_once_and_cancelling_makes_room(client, owner, ai, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("AGENT_MAX_ACTIVE_GOALS", "2")
    a, b = submit(client, oh, ws), submit(client, oh, ws)
    assert a.status_code == 201 and b.status_code == 201
    c = submit(client, oh, ws)
    assert c.status_code == 409 and "limit is 2" in c.json()["detail"]
    assert client.post(A(ws, f"/goals/{a.json()['id']}/cancel"), headers=oh).status_code == 200
    assert submit(client, oh, ws).status_code == 201
    other = signup(client, "other-goals@example.com")
    ws2 = client.post("/api/v1/workspaces", headers=other, json={"name": "Other Co"}).json()["id"]
    assert submit(client, other, ws2).status_code == 201  # another workspace is not affected by this one's goals


# ----------------------------------------------------------------- what Owner Settings shows
def test_ai_status_is_owner_only_and_describes_the_real_configuration_without_secrets(client, owner, people, mock, monkeypatch):
    oh, ws = owner
    for who in ("admin", "viewer", "super_agent"):
        assert client.get(U(ws, "status"), headers=people[who]).status_code == 403
    s = client.get(U(ws, "status"), headers=oh).json()
    assert s["provider"] is None and s["ready_to_try"] is False and "LLM_PROVIDER" in s["problem"]
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    s = client.get(U(ws, "status"), headers=oh).json()
    assert s["provider"] == "openai" and s["ready_to_try"] is False and "No API key" in s["problem"]
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    s = client.get(U(ws, "status"), headers=oh)
    assert s.json()["key_source"] == "server environment" and s.json()["model_source"] == "auto-detected on first use" and s.json()["ready_to_try"] is True and SECRET not in s.text
    monkeypatch.setenv("LLM_MODEL", "my-model")
    assert client.get(U(ws, "status"), headers=oh).json()["model"] == "my-model"
    monkeypatch.delenv("LLM_MODEL")
    assert put(client, ws, oh, key=SECRET).status_code == 200
    s = client.get(U(ws, "status"), headers=oh).json()
    assert s["model_source"] == "workspace choice" and s["key_source"] == "saved in the app" and s["model"] == "gpt-main"
