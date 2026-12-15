"""The autonomous workforce. The AI provider is a MOCK that answers according to WHICH agent is asking, so every agent's real logic,
the real queue, the real worker engine and the real database are exercised. Nothing here proves a real AI provider or a real WordPress site."""
import json
import re
import socket
from collections import Counter
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.agents import engine, orchestrator
from app.agents.base import Ctx, Permanent
from app.agents.registry import AGENTS
from app.agents.specialists import seo_audit
from app.db.models import (AgentGoal, AgentMemory, AgentMessage, AgentRun, AgentTask, AiUsage, ApprovalRequest, Campaign, ContentDocument, ContentVersion, ExecutionRecord,
                           Notification, utcnow)
from app.services import llm, ssrf
from tests.conftest import mock_client, signup
from tests.test_publish_flow import FakeWP, approved, setup

PLAN = {"objective": "Increase awareness of the new running shoe range", "audience": "Recreational runners aged 25 to 45", "tone": "friendly", "focus_keywords": ["running shoes", "comfort"],
        "channels": ["blog", "linkedin", "instagram"], "blog_posts": 2, "social_posts": 2, "risks": ["Claims need proof"]}
RESEARCH = {"basis": "General knowledge and your brand profile. No live web research.", "market_summary": "A crowded market with price-aware runners.",
            "audience_segments": [{"name": "Recreational runners", "needs": "Comfort and value", "channels": ["instagram"]}], "competitors": [{"name": "Large brands", "angle": "Heavy advertising"}],
            "opportunities": ["Local running clubs"], "risks": ["Crowded market"], "assumptions": ["Runners compare prices"]}
STRATEGY = {"positioning": "Comfortable everyday running shoes", "objectives": [{"metric": "Awareness", "target": "More blog visits"}], "key_messages": ["Comfort for every run"],
            "content_pillars": ["Comfort", "Value"], "keywords": ["running shoes", "comfort"], "phases": [{"phase": "Launch", "focus": "Introduce the range"}]}
CAMPAIGN = {"name": "Running Shoe Launch", "objective": "Introduce the new running shoe range", "audience": "Recreational runners",
            "timeline": [{"week": 1, "activity": "Teaser posts"}, {"week": 3, "activity": "Launch article"}], "kpis": ["Blog visits"]}
SOCIAL = {"posts": [{"platform": "linkedin", "caption": "We built shoes for runners. Read the full story on our blog.", "hashtags": ["running", "shoes"]},
                    {"platform": "instagram", "caption": "Comfort that keeps up with you.", "hashtags": ["run"]}]}
WEAK = {"title": "Comfortable Running Shoes for Everyday Runners", "body": "Short intro about our shoes. They are light.", "meta_title": None, "meta_description": None}


def strong(tag):
    body = f"## Running shoes built for comfort ({tag})\n" + " ".join(f"Sentence {i} about {tag}: the sole is soft, the upper is light and the fit is secure for daily runs." for i in range(30))
    return {"title": f"Why Comfortable Running Shoes Matter Every Day {tag}", "body": body, "meta_title": f"Comfortable running shoes for daily runs {tag}",
            "meta_description": "A practical guide to choosing comfortable running shoes that stay light and supportive on every run."}


class Script:
    """MOCK AI provider. It looks at which agent's system prompt it received and answers for that agent."""
    def __init__(self):
        self.calls, self.inject, self.tokens, self.blogs, self.plan = [], {}, (120, 80), 0, dict(PLAN)

    @staticmethod
    def role(system):
        m = re.search(r"ROLE: (\w+) agent", system)
        return m.group(1) if m else ("editor" if "marketing editor" in system else "writer")

    def __call__(self, req):
        body = json.loads(req.content)
        role = self.role(body["system"])
        self.calls.append(role)
        q = self.inject.get(role)
        text = None
        if q:
            kind, val = q.pop(0)
            if kind == "http":
                return httpx.Response(val, json={})
            text = val
        if text is None:
            if role == "writer":
                self.blogs += 1
                text = json.dumps(WEAK if self.blogs == 1 else strong(self.blogs))
            elif role == "editor":
                text = json.dumps({"body": strong("improved")["body"]})
            else:
                text = json.dumps({"super": self.plan, "research": RESEARCH, "strategy": STRATEGY, "campaign": CAMPAIGN, "social": SOCIAL}[role])
        return httpx.Response(200, json={"content": [{"type": "text", "text": text}], "usage": {"input_tokens": self.tokens[0], "output_tokens": self.tokens[1]}})


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """Replaces ONLY the network lookup (this environment has no DNS). The SSRF checks on the returned address still run for real."""
    monkeypatch.setattr(ssrf, "resolve", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])


@pytest.fixture()
def ai(monkeypatch):
    s = Script()
    monkeypatch.setattr(llm, "http_client", lambda: mock_client(s))
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000000000")
    monkeypatch.setenv("AGENT_BACKOFF_BASE", "20")
    return s


@pytest.fixture()
def Sess(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


GOAL = "Launch our new running shoe range and build awareness among local runners"


def A(ws, tail=""):
    return f"/api/v1/workspaces/{ws}/agents{tail}"


def submit(client, h, ws, **kw):
    return client.post(A(ws, "/goals"), headers=h, json={"goal": GOAL, **kw})


def drain(Sess, worker="w1", now=None, rounds=8):
    out = []
    for _ in range(rounds):
        with Sess() as db:
            done = engine.process_pending(db, worker, now=now)
        if not done:
            break
        out += done
    return out


def detail(client, h, ws, gid):
    return client.get(A(ws, f"/goals/{gid}"), headers=h).json()


def member(client, oh, ws, email, role):
    h = signup(client, email)
    assert client.post(f"/api/v1/workspaces/{ws}/members", headers=oh, json={"email": email, "role": role}).status_code == 201
    return h


def task(Sess, gid, step):
    with Sess() as db:
        return db.scalar(select(AgentTask).where(AgentTask.goal_id == gid, AgentTask.step == step))


def run_clock(Sess, t0, steps=14, minutes=3, start=0, worker="w1"):
    """Advances a fixed test clock in steps so backoff delays elapse. The goal timeout is 60 minutes, so callers stay under it."""
    out = []
    for i in range(steps):
        out += drain(Sess, worker, now=t0 + timedelta(minutes=start + i * minutes), rounds=3)
    return out


def until_content_done(Sess, limit=25):
    """Runs the worker one task at a time until the Content task has succeeded. Bounded: it fails loudly instead of hanging."""
    for _ in range(limit):
        with Sess() as db:
            engine.process_pending(db, "w0", max_tasks=1)
            if db.scalar(select(AgentTask.status).where(AgentTask.step == "content")) == "SUCCEEDED":
                return
    pytest.fail("The Content task did not succeed within the allowed number of worker passes")


def ctx_for(db, gid, step):
    t = db.scalar(select(AgentTask).where(AgentTask.goal_id == gid, AgentTask.step == step))
    g = db.get(AgentGoal, gid)
    return Ctx(db, AGENTS[t.agent], t, g, utcnow() + timedelta(minutes=5)), t


# =========================================================== submission and permissions
def test_goal_submission_is_permissioned_and_never_runs_inside_the_request(client, owner, ai, Sess):
    oh, ws = owner
    editor = member(client, oh, ws, "ed@example.com", "editor")
    for role in ("viewer", "content_agent", "super_agent", "publishing_agent"):
        assert submit(client, member(client, oh, ws, f"{role}@example.com", role), ws).status_code == 403, role
    r = submit(client, editor, ws)
    assert r.status_code == 201 and r.json()["status"] == "PLANNING"
    assert ai.calls == []  # planning happens in the worker, not in the API request
    with Sess() as db:
        ts = db.scalars(select(AgentTask)).all()
        assert [(t.agent, t.status) for t in ts] == [("super", "PENDING")]
        assert db.scalar(select(AgentMessage.kind).where(AgentMessage.goal_id == r.json()["id"])) == "goal"
    for bad in ({"goal": "too short"}, {"goal": GOAL, "blog_posts": 9}, {"goal": GOAL, "token_budget": 100}):
        assert client.post(A(ws, "/goals"), headers=editor, json=bad).status_code == 422
    assert client.post(A(ws, "/goals"), json={"goal": GOAL}).status_code == 401


def test_token_budget_request_is_clamped(client, owner, ai, Sess):
    oh, ws = owner
    assert submit(client, oh, ws, token_budget=400000).json()["token_budget"] == 240000  # at most 4x the default


# =========================================================== the complete workflow
def test_complete_autonomous_workflow_ends_in_human_review_and_publishes_nothing(client, owner, ai, Sess, monkeypatch):
    fake = FakeWP()
    oh, b, iid, d0 = setup(client, owner, monkeypatch, fake)  # a (mock) WordPress site is connected and ready to receive posts
    ws = b.split("/")[-1]
    gid = submit(client, oh, ws).json()["id"]
    done = drain(Sess)
    assert {o for _, o in done} == {"SUCCEEDED"} and len(done) == 11
    g = detail(client, oh, ws, gid)
    assert g["status"] == "AWAITING_REVIEW" and g["error"] is None
    # every agent got a task, in dependency order, and each result is persisted
    by = {t["step"]: t for t in g["task_list"]}
    assert set(by) == {"plan", "research", "strategy", "campaign", "content", "seo", "social", "analytics", "optimization", "followup:revise:1", "followup:seo"}
    assert all(t["status"] == "SUCCEEDED" and t["result"] for t in by.values()) and all(t["attempts"] == 1 for t in by.values())
    for t in g["task_list"]:
        for dep in t["depends_on"]:
            assert by[dep]["finished_at"] <= t["started_at"], f"{t['step']} started before {dep} finished"
    assert Counter(ai.calls) == {"super": 1, "research": 1, "strategy": 1, "campaign": 1, "writer": 2, "social": 1, "editor": 1}  # real calls, 8 in total
    assert "No live web" in by["research"]["result"]["basis"]
    # real records were created
    with Sess() as db:
        camp = db.scalar(select(Campaign).where(Campaign.name == "Running Shoe Launch"))
        assert camp and camp.status == "DRAFT" and by["campaign"]["result"]["campaign_id"] == camp.id and camp.channels == ["blog", "linkedin", "instagram"]
        docs = db.scalars(select(ContentDocument).where(ContentDocument.campaign_id == camp.id)).all()
        assert sorted(d.kind for d in docs) == ["blog", "blog", "social_post", "social_post"] and {d.status for d in docs} == {"review"}  # the human gate
        revised = db.scalars(select(ContentVersion).where(ContentVersion.meta["agent"].as_string() == "content", ContentVersion.number == 2)).all()
        assert len(revised) == 1 and revised[0].meta["revision_of"] == 1 and revised[0].source == "ai"
        # nothing was approved, scheduled or published
        assert db.scalar(select(func.count()).select_from(ApprovalRequest)) == 0 and db.scalar(select(func.count()).select_from(ExecutionRecord)) == 0
        # shared context store, messages, cost tracking and notification
        keys = set(db.scalars(select(AgentMemory.key).where(AgentMemory.goal_id == gid, AgentMemory.kind == "artifact")))
        assert keys == set(by)
        assert db.scalar(select(AgentMemory.value).where(AgentMemory.goal_id == gid, AgentMemory.kind == "insight"))["drafts"] == 4
        kinds = {m.kind for m in db.scalars(select(AgentMessage).where(AgentMessage.goal_id == gid))}
        assert kinds == {"goal", "instruction", "result", "decision"}
        usage = db.scalars(select(AiUsage).where(AiUsage.action.like("agent:%"))).all()
        assert len(usage) == 8 and sum(u.input_tokens + u.output_tokens for u in usage) == 8 * 200 == db.get(AgentGoal, gid).tokens_used
        assert db.scalar(select(Notification.title).where(Notification.kind == "agent_goal")) == "Agent drafts are ready for review"
    assert fake.calls == 0  # the connected WordPress site was never contacted
    # SEO: the weak first draft was found, revised by the Content Agent, and the improvement was measured
    s = g["summary"]
    assert s["seo_average_initial"] < 80 <= s["seo_average_final"] and max(s["followup_delta"].values()) > 0
    assert any(r["id"].startswith("revise:") for r in by["optimization"]["result"]["recommendations"])
    assert by["analytics"]["result"]["external"]["status"] == "BLOCKED" and by["analytics"]["result"]["goal_metrics"]["blog_drafts"] == 2


def test_publishing_still_needs_an_explicit_human_approval_of_the_exact_version(client, owner, ai, Sess, monkeypatch):
    fake = FakeWP()
    oh, b, iid, d0 = setup(client, owner, monkeypatch, fake)
    ws = b.split("/")[-1]
    gid = submit(client, oh, ws).json()["id"]
    drain(Sess)
    blog = [d for d in detail(client, oh, ws, gid)["documents"] if d["kind"] == "blog"][0]
    d = client.get(f"{b}/content/{blog['id']}", headers=oh).json()
    ap = client.post(f"{b}/approvals", headers=oh, json={"version_id": d["versions"][-1]["id"], "integration_id": iid, "action": "publish_blog"}).json()["id"]
    assert client.post(f"{b}/approvals/{ap}/execute", headers=oh).status_code == 409 and fake.calls == 0  # requested but not approved: refused
    assert client.post(f"{b}/approvals/{ap}/decision", headers=oh, json={"decision": "approve"}).status_code == 200
    assert client.post(f"{b}/content/{blog['id']}/versions", headers=oh, json={"body": "A person edited this after approval."}).status_code == 201
    assert client.get(f"{b}/approvals/{ap}", headers=oh).json()["status"] == "INVALIDATED"  # any edit cancels the approval
    assert client.post(f"{b}/approvals/{ap}/execute", headers=oh).status_code == 409 and fake.calls == 0
    d = client.get(f"{b}/content/{blog['id']}", headers=oh).json()
    latest = d["versions"][-1]
    assert latest["number"] >= 2 and latest["source"] == "human"  # the person's own edit is the version being approved
    ap2 = client.post(f"{b}/approvals", headers=oh, json={"version_id": latest["id"], "integration_id": iid, "action": "publish_blog"}).json()["id"]
    assert client.post(f"{b}/approvals/{ap2}/decision", headers=oh, json={"decision": "approve"}).status_code == 200
    assert client.post(f"{b}/approvals/{ap2}/execute", headers=oh).status_code == 200 and fake.calls == 1  # only now


def test_a_second_goal_uses_evidence_stored_by_the_first(client, owner, ai, Sess):
    oh, ws = owner
    first = submit(client, oh, ws).json()["id"]
    drain(Sess)
    second = submit(client, oh, ws).json()["id"]
    drain(Sess)
    g = detail(client, oh, ws, second)
    hist = {t["step"]: t for t in g["task_list"]}["optimization"]["result"]["historical_comparison"]
    assert hist["earlier_goals"] == 1 and hist["evidence_memory_ids"]
    with Sess() as db:
        assert db.scalar(select(func.count()).select_from(AgentMemory).where(AgentMemory.kind == "insight")) == 2
    assert first != second and client.get(A(ws, "/memory?kind=insight"), headers=oh).json()[0]["key"] == "goal_summary"


# =========================================================== each agent
def test_all_nine_agents_exist_with_a_responsibility_and_a_tool_allowlist():
    assert set(AGENTS) == {"super", "research", "strategy", "campaign", "content", "seo", "social", "analytics", "optimization"}
    assert all(a.responsibility and a.label for a in AGENTS.values())
    assert AGENTS["research"].tools == [] and AGENTS["content"].tools == ["create_draft", "revise_draft"] and AGENTS["campaign"].tools == ["create_campaign"]
    assert "publish" not in " ".join(t for a in AGENTS.values() for t in a.tools)  # no agent has a publishing tool


def test_an_agent_cannot_use_a_tool_it_was_not_given(client, owner, ai, Sess):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    with Sess() as db:
        ctx, _ = ctx_for(db, gid, "plan")
        ctx.agent = AGENTS["research"]
        for tool in ("create_draft", "create_campaign", "publish"):
            with pytest.raises(Permanent):
                ctx.tool(tool)


def test_super_agent_plan_is_clamped_to_the_limits_and_task_creation_is_idempotent(client, owner, ai, Sess):
    oh, ws = owner
    ai.plan = {**PLAN, "blog_posts": 3, "social_posts": 3}
    gid = submit(client, oh, ws, blog_posts=1, social_posts=1).json()["id"]
    with Sess() as db:
        ctx, _ = ctx_for(db, gid, "plan")
        first = AGENTS["super"].run(ctx)
        db.commit()
        again = AGENTS["super"].run(ctx)
        db.commit()
        assert first["plan"]["blog_posts"] == 1 and first["plan"]["social_posts"] == 1
        assert db.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.goal_id == gid)) == 9  # not duplicated by the second run
        assert again["tasks_created"] == first["tasks_created"]


def test_super_agent_rejects_an_invalid_plan_and_a_workflow_that_does_not_fit_the_task_limit(client, owner, ai, Sess, monkeypatch):
    oh, ws = owner
    ai.inject["super"] = [("text", json.dumps({**PLAN, "blog_posts": 9}))] * 3  # outside the allowed range every time
    gid = submit(client, oh, ws).json()["id"]
    drain(Sess, now=utcnow() + timedelta(minutes=0))
    t0 = utcnow()
    for i in range(1, 4):
        drain(Sess, now=t0 + timedelta(minutes=5 * i))
    g = detail(client, oh, ws, gid)
    assert g["status"] == "FAILED" and "super agent failed" in g["error"] and g["task_list"][0]["attempts"] == 3
    monkeypatch.setenv("AGENT_MAX_TASKS", "4")
    gid2 = submit(client, oh, ws).json()["id"]
    drain(Sess, now=utcnow() + timedelta(minutes=30))
    g2 = detail(client, oh, ws, gid2)
    assert g2["status"] == "FAILED" and "task limit of 4" in g2["error"] and len(g2["task_list"]) == 1  # nothing half-built was kept


def test_campaign_agent_creates_one_campaign_even_when_the_task_runs_twice(client, owner, ai, Sess):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    with Sess() as db:
        assert len(engine.process_pending(db, "w1", max_tasks=3)) == 3  # plan, research, strategy. The campaign task is next and still waiting
    with Sess() as db:
        ctx, t = ctx_for(db, gid, "campaign")
        assert t.status == "PENDING" and db.scalar(select(func.count()).select_from(Campaign)) == 0
        first = AGENTS["campaign"].run(ctx)
        db.commit()
        second = AGENTS["campaign"].run(ctx)  # the same task runs again, as after a crash
        db.commit()
        assert first["reused"] is False and second["reused"] is True and first["campaign_id"] == second["campaign_id"]
        assert db.scalar(select(func.count()).select_from(Campaign).where(Campaign.name == "Running Shoe Launch")) == 1


def test_content_agent_never_duplicates_drafts_and_a_revision_cancels_old_approvals(client, owner, ai, Sess, monkeypatch):
    fake = FakeWP()
    oh, b, iid, d0 = setup(client, owner, monkeypatch, fake)
    ws = b.split("/")[-1]
    gid = submit(client, oh, ws).json()["id"]
    drain(Sess)
    with Sess() as db:
        ctx, t = ctx_for(db, gid, "content")
        calls_before = len(ai.calls)
        again = AGENTS["content"].run(ctx)  # the finished task runs again, as after a crash
        assert [x["reused"] for x in again["drafts"]] == [True, True] and len(ai.calls) == calls_before  # nothing was regenerated
        assert db.scalar(select(func.count()).select_from(ContentDocument).where(ContentDocument.kind == "blog", ContentDocument.title.like("%Running Shoes%"))) == 2
    blog = [d for d in detail(client, oh, ws, gid)["documents"] if d["kind"] == "blog"][0]
    d = client.get(f"{b}/content/{blog['id']}", headers=oh).json()
    expected = d["versions"][-1]["number"] + 1
    ap = client.post(f"{b}/approvals", headers=oh, json={"version_id": d["versions"][-1]["id"], "integration_id": iid, "action": "publish_blog"}).json()["id"]
    assert client.post(f"{b}/approvals/{ap}/decision", headers=oh, json={"decision": "approve"}).status_code == 200
    with Sess() as db:  # a real revise task, created the way the Super Agent creates follow-ups
        g = db.get(AgentGoal, gid)
        orchestrator.create_task(db, g, "manual:revise", "content", "Revise a draft", [], False, 10, {"mode": "revise", "doc_id": blog["id"], "issues": ["Add detail"]})
        db.commit()
        ctx, _ = ctx_for(db, gid, "manual:revise")
        out = AGENTS["content"].run(ctx)
        db.commit()
        assert out["reused"] is False and out["new_version"] == expected
    assert client.get(f"{b}/approvals/{ap}", headers=oh).json()["status"] == "INVALIDATED"  # an agent's edit invalidates a human approval
    assert client.post(f"{b}/approvals/{ap}/execute", headers=oh).status_code == 409 and fake.calls == 0


def test_seo_agent_is_deterministic_and_finds_real_problems(client, owner, ai, Sess):
    oh, ws = owner
    b = f"/api/v1/workspaces/{ws}"
    client.put(f"{b}/profile", headers=oh, json={"prohibited_claims": "guaranteed results"})
    good = strong("g")
    weak = client.post(f"{b}/content", headers=oh, json={"kind": "blog", "title": "Hi", "body": "Short text. Guaranteed results!"}).json()
    ok = client.post(f"{b}/content", headers=oh, json={"kind": "blog", "title": good["title"], "body": good["body"]}).json()
    with Sess() as db:
        prof = {"prohibited_claims": "guaranteed results"}
        res = {}
        for name, doc in (("weak", weak), ("ok", ok)):
            d = db.get(ContentDocument, doc["id"])
            v = db.scalars(select(ContentVersion).where(ContentVersion.document_id == d.id)).first()
            v.meta = {"meta_title": good["meta_title"], "meta_description": good["meta_description"]} if name == "ok" else {}
            r1, r2 = seo_audit(db, ws, d, v, ["running shoes"], prof), seo_audit(db, ws, d, v, ["running shoes"], prof)
            assert r1 == r2  # same input, same score
            res[name] = r1
        codes = {i["code"] for i in res["weak"]["issues"]}
        assert {"title_length", "missing_meta_description", "short_content", "no_headings", "keyword_missing"} <= codes
        assert any(f["code"] == "prohibited_phrase" for f in res["weak"]["quality_flags"]) and res["weak"]["score"] <= 25
        assert res["ok"]["score"] >= 90 and res["ok"]["issues"] == []


def test_social_agent_writes_drafts_only_and_does_nothing_when_no_social_platform_was_asked(client, owner, ai, Sess):
    oh, ws = owner
    ai.plan = {**PLAN, "channels": ["blog"], "social_posts": 0}
    gid = submit(client, oh, ws).json()["id"]
    drain(Sess)
    g = detail(client, oh, ws, gid)
    assert "social" not in {t["step"] for t in g["task_list"]} and "social" not in ai.calls and g["status"] == "AWAITING_REVIEW"
    ai.plan = dict(PLAN)
    gid2 = submit(client, oh, ws).json()["id"]
    drain(Sess)
    soc = {t["step"]: t for t in detail(client, oh, ws, gid2)["task_list"]}["social"]["result"]
    assert [p["platform"] for p in soc["posts"]] == ["linkedin", "instagram"] and soc["publishing"]["status"] == "not_published"
    assert "No social account is connected" in soc["publishing"]["reason"]


def test_analytics_and_optimization_use_the_apps_own_records_and_say_what_is_blocked(client, owner, ai, Sess):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    drain(Sess)
    by = {t["step"]: t["result"] for t in detail(client, oh, ws, gid)["task_list"]}
    an, op = by["analytics"], by["optimization"]
    assert an["workspace_metrics"]["publish_success_rate"] is None and an["external"]["status"] == "BLOCKED" and an["goal_metrics"]["seo_average"] is not None
    ids = {r["id"] for r in op["recommendations"]}
    assert "approve-drafts" in ids and all(r["evidence"] for r in op["recommendations"]) and op["historical_comparison"] is None  # no earlier goal yet


# =========================================================== reliability
def test_retries_use_exponential_backoff_and_every_attempt_is_recorded(client, owner, ai, Sess):
    oh, ws = owner
    ai.inject["super"] = [("http", 500), ("http", 500)]
    gid = submit(client, oh, ws).json()["id"]
    t0 = utcnow()
    with Sess() as db:
        assert [o for _, o in engine.process_pending(db, "w1", now=t0)] == ["RETRY"]
    t = task(Sess, gid, "plan")
    assert t.status == "PENDING" and t.attempts == 1 and abs((t.run_after - (t0 + timedelta(seconds=20))).total_seconds()) < 1
    assert drain(Sess, now=t0 + timedelta(seconds=10)) == []  # not due yet
    with Sess() as db:
        assert [o for _, o in engine.process_pending(db, "w1", now=t0 + timedelta(seconds=21))] == ["RETRY"]
    assert abs((task(Sess, gid, "plan").run_after - (t0 + timedelta(seconds=61))).total_seconds()) < 1  # the delay doubled to 40s
    assert drain(Sess, now=t0 + timedelta(seconds=30)) == []
    assert {o for _, o in drain(Sess, now=t0 + timedelta(seconds=62))} == {"SUCCEEDED"}
    g = detail(client, oh, ws, gid)
    runs = {t["step"]: t for t in g["task_list"]}["plan"]["runs"]
    assert [r["status"] for r in runs] == ["FAILED", "FAILED", "SUCCEEDED"] and "HTTP 500" in runs[0]["error"]
    delays = [m["content"]["in_seconds"] for m in g["messages"] if m["content"].get("decision") == "retry"]
    assert delays == [20, 40]


def test_a_critical_task_that_keeps_failing_fails_the_goal_and_stops_the_rest(client, owner, ai, Sess):
    oh, ws = owner
    ai.inject["research"] = [("http", 500)] * 3
    gid = submit(client, oh, ws).json()["id"]
    t0 = utcnow()
    run_clock(Sess, t0)
    g = detail(client, oh, ws, gid)
    by = {t["step"]: t for t in g["task_list"]}
    assert g["status"] == "FAILED" and "research agent failed" in g["error"] and by["research"]["status"] == "FAILED" and by["research"]["attempts"] == 3
    assert [r["status"] for r in by["research"]["runs"]] == ["FAILED", "FAILED", "FAILED"]
    assert all(by[s]["status"] == "CANCELLED" and by[s]["error"] == "upstream failure" for s in ("strategy", "campaign", "content", "seo", "analytics"))
    assert drain(Sess, now=t0 + timedelta(minutes=50)) == []  # nothing else is claimed


def test_a_non_critical_failure_does_not_stop_the_workflow(client, owner, ai, Sess):
    oh, ws = owner
    ai.inject["social"] = [("text", "not json")] * 3
    gid = submit(client, oh, ws).json()["id"]
    run_clock(Sess, utcnow())
    g = detail(client, oh, ws, gid)
    by = {t["step"]: t for t in g["task_list"]}
    assert g["status"] == "AWAITING_REVIEW" and by["social"]["status"] == "FAILED" and by["social"]["attempts"] == 3 and by["analytics"]["status"] == "SUCCEEDED"
    assert g["summary"]["tasks"]["FAILED"] == 1 and any(m["content"].get("decision") == "continue without it" for m in g["messages"])


def test_a_permanent_failure_is_not_retried(client, owner, monkeypatch, Sess):
    oh, ws = owner
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    gid = submit(client, oh, ws).json()["id"]
    assert [o for _, o in drain(Sess)] == ["FAILED"]
    g = detail(client, oh, ws, gid)
    assert g["status"] == "FAILED" and g["task_list"][0]["attempts"] == 1 and "not configured" in g["error"]
    with Sess() as db:
        assert db.scalar(select(func.count()).select_from(AiUsage)) == 0


def test_a_person_can_retry_a_failed_task_and_the_goal_recovers(client, owner, ai, Sess):
    oh, ws = owner
    editor = member(client, oh, ws, "ed@example.com", "editor")
    admin = member(client, oh, ws, "ad@example.com", "admin")
    ai.inject["research"] = [("http", 500)] * 3
    gid = submit(client, editor, ws).json()["id"]
    t0 = utcnow()
    run_clock(Sess, t0, steps=12)
    tid = task(Sess, gid, "research").id
    assert detail(client, oh, ws, gid)["status"] == "FAILED"
    assert client.post(A(ws, f"/tasks/{tid}/retry"), headers=editor).status_code == 403  # retrying needs agents.control
    assert client.post(A(ws, f"/tasks/{task(Sess, gid, 'plan').id}/retry"), headers=admin).status_code == 409  # only failed tasks can be retried
    assert client.post(A(ws, f"/tasks/{tid}/retry"), headers=admin).status_code == 200
    g = detail(client, oh, ws, gid)
    assert g["status"] == "RUNNING" and {t["step"]: t["status"] for t in g["task_list"]}["strategy"] == "BLOCKED"  # the cancelled dependents were re-opened
    run_clock(Sess, t0, steps=8, start=40, minutes=2)  # the provider works again (nothing is injected any more)
    assert detail(client, oh, ws, gid)["status"] == "AWAITING_REVIEW"


def test_a_crashed_worker_loses_nothing(client, owner, ai, Sess):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    t0 = utcnow()
    with Sess() as db:
        t = engine.claim_next(db, "dead-worker", t0)  # claimed, then the worker dies
        db.add(AgentRun(task_id=t.id, workspace_id=ws, attempt=1, worker_id="dead-worker"))
        db.commit()
        assert engine.recover_stale(db, t0 + timedelta(seconds=100)) == 0  # the lease has not expired yet
    assert {o for _, o in drain(Sess, "w2", now=t0 + timedelta(seconds=400))} == {"SUCCEEDED"}
    g = detail(client, oh, ws, gid)
    runs = {t["step"]: t for t in g["task_list"]}["plan"]["runs"]
    assert runs[0]["status"] == "FAILED" and "worker lost" in runs[0]["error"] and runs[1]["status"] == "SUCCEEDED" and g["status"] == "AWAITING_REVIEW"
    # the worker that died on its last attempt: the task fails instead of looping forever
    gid2 = submit(client, oh, ws).json()["id"]
    with Sess() as db:
        t = engine.claim_next(db, "dead-2", t0 + timedelta(seconds=500))
        t.attempts, t.max_attempts = 3, 3
        db.commit()
        engine.recover_stale(db, t0 + timedelta(seconds=900))
    assert detail(client, oh, ws, gid2)["status"] == "FAILED"


def test_workers_restart_without_duplicating_work(client, owner, ai, Sess):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    with Sess() as db:
        engine.process_pending(db, "first-process", max_tasks=4)  # plan, research, strategy, campaign, then the process "stops"
    assert detail(client, oh, ws, gid)["status"] == "RUNNING"
    drain(Sess, "second-process")  # a new process continues from the database
    assert detail(client, oh, ws, gid)["status"] == "AWAITING_REVIEW"
    with Sess() as db:
        assert db.scalar(select(func.count()).select_from(Campaign)) == 1 and db.scalar(select(func.count()).select_from(ContentDocument).where(ContentDocument.kind == "blog")) == 2
        assert {a for (a,) in db.execute(select(AgentTask.attempts))} == {1}  # every task ran exactly once


def test_two_workers_never_run_the_same_task(client, owner, ai, Sess):
    oh, ws = owner
    submit(client, oh, ws)
    until_content_done(Sess)
    s1, s2, now = Sess(), Sess(), utcnow()
    a, b = engine.claim_next(s1, "A", now), engine.claim_next(s2, "B", now)
    assert a and b and a.id != b.id and engine.claim_next(s1, "A", now) is None
    calls = len(ai.calls)
    assert engine.run_task(s1, b.id, "A", now) == "LOST" and len(ai.calls) == calls  # A does not own B's task and never executes it
    assert engine.run_task(s2, b.id, "B", now) == "SUCCEEDED"
    s1.close(), s2.close()


def test_a_worker_that_lost_its_lease_cannot_finish_the_task(client, owner, ai, Sess, monkeypatch):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    until_content_done(Sess)
    sA, sB = Sess(), Sess()
    a = engine.claim_next(sA, "A", utcnow())
    assert a.step == "seo" and a.attempts == 1
    original = AGENTS["seo"].run
    stolen = {}

    def slow_run(ctx):
        out = original(ctx)  # worker A finishes its work...
        t = sB.get(AgentTask, ctx.task.id)  # ...but its lease expired and worker B took the task over while A was running
        t.status, t.locked_by = "PENDING", None
        sB.commit()
        stolen["b"] = engine.claim_next(sB, "B", utcnow() + timedelta(minutes=10))
        return out

    monkeypatch.setattr(AGENTS["seo"], "run", slow_run)
    assert engine.run_task(sA, a.id, "A") == "LOST"  # A may not complete a task it no longer owns
    with Sess() as db:
        t = db.get(AgentTask, a.id)
        assert t.status == "RUNNING" and t.locked_by == "B" and t.result is None and t.attempts == 2  # B owns it; A wrote nothing
        assert db.scalar(select(AgentMemory).where(AgentMemory.goal_id == gid, AgentMemory.key == "seo")) is None
        run_a = db.scalars(select(AgentRun).where(AgentRun.task_id == a.id, AgentRun.worker_id == "A")).one()
        assert run_a.status == "FAILED" and "taken over" in run_a.error
    monkeypatch.setattr(AGENTS["seo"], "run", original)
    assert engine.run_task(sB, a.id, "B") == "SUCCEEDED"
    with Sess() as db:
        assert db.scalar(select(func.count()).select_from(AgentMemory).where(AgentMemory.goal_id == gid, AgentMemory.key == "seo")) == 1
        assert [r.status for r in db.scalars(select(AgentRun).where(AgentRun.task_id == a.id).order_by(AgentRun.started_at))] == ["FAILED", "SUCCEEDED"]
    sA.close(), sB.close()


def test_cancelling_a_goal_stops_pending_work_and_ignores_a_task_still_running(client, owner, ai, Sess, monkeypatch):
    oh, ws = owner
    editor = member(client, oh, ws, "ed@example.com", "editor")
    other = member(client, oh, ws, "ed2@example.com", "editor")
    gid = submit(client, editor, ws).json()["id"]
    assert client.post(A(ws, f"/goals/{gid}/cancel"), headers=other).status_code == 403  # not yours, and no agents.control
    with Sess() as db:
        assert len(engine.process_pending(db, "w1", max_tasks=1)) == 1  # the plan ran; research is next
    original = AGENTS["research"].run

    def cancel_midway(ctx):
        out = original(ctx)  # the work is done...
        with Sess() as s:  # ...but a person cancels the goal before the worker records it
            orchestrator.cancel_goal(s, s.get(AgentGoal, ctx.goal.id), ctx.user)
            s.commit()
        return out

    monkeypatch.setattr(AGENTS["research"], "run", cancel_midway)
    assert [o for _, o in drain(Sess)] == ["CANCELLED"]
    g = detail(client, oh, ws, gid)
    by = {t["step"]: t for t in g["task_list"]}
    assert g["status"] == "CANCELLED" and by["research"]["status"] == "CANCELLED" and by["research"]["result"] is None  # the late result was discarded
    assert all(by[s]["status"] == "CANCELLED" for s in ("strategy", "campaign", "content")) and drain(Sess) == []
    gid2 = submit(client, editor, ws).json()["id"]
    assert client.post(A(ws, f"/goals/{gid2}/cancel"), headers=editor).status_code == 200  # the submitter may cancel
    assert client.post(A(ws, f"/goals/{gid2}/cancel"), headers=editor).status_code == 409
    gid3 = submit(client, other, ws).json()["id"]
    assert client.post(A(ws, f"/goals/{gid3}/cancel"), headers=oh).status_code == 200  # the Owner may cancel anyone's


def test_pausing_an_agent_or_the_workspace_stops_claims_and_resume_continues(client, owner, ai, Sess):
    oh, ws = owner
    editor = member(client, oh, ws, "ed@example.com", "editor")
    admin = member(client, oh, ws, "ad@example.com", "admin")
    gid = submit(client, editor, ws).json()["id"]
    assert client.post(A(ws, "/research/pause"), headers=editor).status_code == 403
    assert client.post(A(ws, "/research/pause"), headers=admin).status_code == 200
    assert [o for _, o in drain(Sess)] == ["SUCCEEDED"]  # only the plan ran; research is paused
    ov = client.get(A(ws, "/overview"), headers=oh).json()
    assert {a["name"]: a["enabled"] for a in ov["agents"]}["research"] is False and ov["queue"]["pending"] == 1
    assert client.post(A(ws, "/nobody/pause"), headers=admin).status_code == 404
    client.post(A(ws, "/research/resume"), headers=admin)
    client.post(f"/api/v1/workspaces/{ws}/pause", headers=oh, json={"paused": True})
    assert drain(Sess) == []  # a paused workspace runs nothing
    client.post(f"/api/v1/workspaces/{ws}/pause", headers=oh, json={"paused": False})
    drain(Sess)
    assert detail(client, oh, ws, gid)["status"] == "AWAITING_REVIEW"
    gid2 = submit(client, oh, ws).json()["id"]
    assert client.post(f"/api/v1/workspaces/{ws}/emergency-shutdown", headers=oh).status_code == 200
    assert drain(Sess) == [] and detail(client, oh, ws, gid2)["status"] == "PLANNING"  # the Owner's shutdown stops the workforce; nothing is deleted


def test_the_token_budget_stops_an_overspending_goal(client, owner, ai, Sess):
    oh, ws = owner
    ai.tokens = (1200, 1200)
    gid = submit(client, oh, ws, token_budget=2000).json()["id"]
    drain(Sess)
    g = detail(client, oh, ws, gid)
    r = {t["step"]: t for t in g["task_list"]}["research"]
    assert g["status"] == "FAILED" and "token budget" in g["error"] and r["attempts"] == 1 and g["tokens_used"] == 2400  # permanent, not retried
    assert Counter(ai.calls) == {"super": 1}  # no further AI call was made after the budget was gone


def test_a_task_that_runs_out_of_time_is_retried(client, owner, ai, Sess):
    oh, ws = owner
    gid = submit(client, oh, ws).json()["id"]
    with Sess() as db:
        db.execute(AgentTask.__table__.update().where(AgentTask.step == "plan").values(timeout_seconds=-1))  # a deadline already in the past
        db.commit()
    with Sess() as db:
        assert [o for _, o in engine.process_pending(db, "w1")] == ["RETRY"]
    assert "ran out of time" in task(Sess, gid, "plan").error and ai.calls == []  # it stopped before spending anything


def test_permission_is_rechecked_before_every_task(client, owner, ai, Sess):
    oh, ws = owner
    editor = member(client, oh, ws, "ed@example.com", "editor")
    uid = client.get("/api/v1/auth/me", headers=editor).json()["id"]
    gid = submit(client, editor, ws).json()["id"]
    assert client.patch(f"/api/v1/workspaces/{ws}/members/{uid}", headers=oh, json={"suspended": True}).status_code == 200
    assert [o for _, o in drain(Sess)] == ["FAILED"]
    g = detail(client, oh, ws, gid)
    assert g["status"] == "FAILED" and "no longer has permission" in g["error"] and ai.calls == []
    client.patch(f"/api/v1/workspaces/{ws}/members/{uid}", headers=oh, json={"suspended": False, "role": "viewer"})
    gid2 = submit(client, oh, ws).json()["id"]  # a demoted person's earlier goals also stop
    with Sess() as db:
        db.execute(AgentGoal.__table__.update().where(AgentGoal.id == gid2).values(created_by=uid))
        db.commit()
    drain(Sess)
    assert detail(client, oh, ws, gid2)["status"] == "FAILED"


def test_the_monthly_ai_limit_applies_to_agents(client, owner, ai, Sess, monkeypatch):
    oh, ws = owner
    monkeypatch.setenv("AI_MONTHLY_LIMIT", "1")
    gid = submit(client, oh, ws).json()["id"]
    drain(Sess)
    assert detail(client, oh, ws, gid)["status"] == "FAILED" and "Monthly AI limit" in detail(client, oh, ws, gid)["error"] and Counter(ai.calls) == {"super": 1}


# =========================================================== isolation and visibility
def test_workspaces_cannot_see_or_touch_each_others_goals(client, owner, ai, Sess):
    oh, ws = owner
    other = signup(client, "other@example.com")
    ws2 = client.post("/api/v1/workspaces", json={"name": "Other Co"}, headers=other).json()["id"]
    g1, g2 = submit(client, oh, ws).json()["id"], submit(client, other, ws2).json()["id"]
    drain(Sess)
    with Sess() as db:
        for gid, w in ((g1, ws), (g2, ws2)):
            assert {t.workspace_id for t in db.scalars(select(AgentTask).where(AgentTask.goal_id == gid))} == {w}
            assert db.scalar(select(func.count()).select_from(Campaign).where(Campaign.workspace_id == w)) == 1
            docs = db.scalars(select(ContentDocument).where(ContentDocument.workspace_id == w)).all()
            assert len(docs) == 4 and all(db.get(Campaign, d.campaign_id).workspace_id == w for d in docs)  # nothing crossed over
    assert client.get(A(ws, f"/goals/{g2}"), headers=oh).status_code == 404
    assert client.post(A(ws, f"/goals/{g2}/cancel"), headers=oh).status_code == 404
    assert client.post(A(ws2, f"/goals/{g1}/cancel"), headers=other).status_code == 404
    assert client.post(A(ws, f"/tasks/{task(Sess, g2, 'research').id}/retry"), headers=oh).status_code == 404
    assert client.get(A(ws, "/overview"), headers=signup(client, "stranger@example.com")).status_code == 404
    assert {m["goal_id"] for m in client.get(A(ws, "/memory"), headers=oh).json()} == {g1}


def test_overview_reports_real_state_from_the_database(client, owner, ai, Sess):
    oh, ws = owner
    viewer = member(client, oh, ws, "v@example.com", "viewer")
    empty = client.get(A(ws, "/overview"), headers=viewer).json()
    assert empty["worker"]["alive"] is False and empty["queue"] == {"pending": 0, "blocked": 0, "running": 0, "failed": 0} and len(empty["agents"]) == 9
    submit(client, oh, ws)
    drain(Sess)
    ov = client.get(A(ws, "/overview"), headers=viewer).json()
    ag = {a["name"]: a for a in ov["agents"]}
    assert ov["worker"]["alive"] is True and ov["goals"] == {"AWAITING_REVIEW": 1} and ov["queue"]["pending"] == 0
    assert ag["content"]["counts"] == {"SUCCEEDED": 2} and ag["research"]["tokens"] == 200 and ag["seo"]["tokens"] == 0 and all(a["enabled"] for a in ag.values())
    assert client.get(A(ws, "/goals"), headers=viewer).json()[0]["progress"] == {"done": 11, "total": 11}
    assert all(m["kind"] != "work" for m in client.get(A(ws, "/memory"), headers=viewer).json())


# =========================================================== the DNS lookup is replaced in tests, the SSRF protection is not
def test_ssrf_protection_is_still_enforced_when_only_the_dns_lookup_is_replaced(client, owner, monkeypatch):
    oh, ws = owner
    body = {"label": "Blog", "site_url": "https://blog.example.com", "username": "bot", "app_password": "abcd efgh ijkl"}
    url = f"/api/v1/workspaces/{ws}/integrations/wordpress"
    ok = client.post(url, headers=oh, json=body)
    assert ok.status_code == 201 and ok.json()["id"]  # a public address is accepted and the integration gets an id
    for ip in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.9"):
        monkeypatch.setattr(ssrf, "resolve", lambda *a, _ip=ip, **k: [(2, 1, 6, "", (_ip, 443))])
        r = client.post(url, headers=oh, json=body)
        assert r.status_code == 422 and "private or internal" in r.json()["detail"], ip

    def no_dns(*a, **k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(ssrf, "resolve", no_dns)
    r = client.post(url, headers=oh, json=body)
    assert r.status_code == 422 and r.json()["detail"] == "Host does not resolve"  # an unresolvable host is refused, never trusted
